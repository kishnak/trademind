"""Seeded checks on independently calculated budgets and simulated adverse events.

Run 'python -m tests.test_risk_properties' to see counts and the gap example.
No market access, real trades or return forecasts.
"""
from collections import Counter
from dataclasses import replace
from datetime import timedelta
import json
from random import Random
import unittest

from intraday.book import Book, Unsafe
from intraday.engine import Engine, Paper
from intraday.limits import size
from intraday.market import Instrument, Quote
from intraday.research import ReplayLog
from tests.test_engine import A, B, CAP, NOW, STOCKS, idea, quotes


def cost(value):
    """Independent ceiling at 16 bps per executed side, in paise."""
    return -(-16 * value // 10000)


def require(ok, index, reason):
    if not ok:
        raise AssertionError(f"Trial {index} failed: {reason}")


def sizing_trials(trials=10000, seed=423):
    rng = Random(seed)
    results = Counter()
    for n in range(trials):
        tick = rng.choice([1, 5, 10, 50, 100, 500])
        st = replace(STOCKS[A], tick=tick)
        price = rng.randint(1000, 25000)*tick
        capital = rng.choice([CAP, 1000, price*rng.randint(2, 500), 5000000, 100000000])
        cash = rng.choice([0, price-1, capital, capital, rng.randrange(capital+1)])
        depth = rng.randint(1, 100)
        age = rng.choice([0, 0, 0, 10, -1, 11])
        spread = rng.choice([1, 1, 3, 50])*tick
        quote = Quote(NOW - timedelta(seconds=age), price-spread, price, depth)
        distance = rng.randint(30, 210)*price//10000
        signal = replace(idea(), distance=distance, reference=price)
        b = Book.create("paper", "paper", capital)
        b.advance(str(NOW.date()))
        b.peak += rng.choice([0, 0, capital*63//1000, capital*64//1000])
        plan, _ = size(b, signal, st, quote, NOW, cash)
        permitted = (0 <= age <= 10 and spread*10000 <= 15*quote.bid and cash >= price
                     and (b.peak-capital)*10000 < b.peak*600)
        if not plan:
            results["skipped"] += 1
            continue
        results["accepted"] += 1
        require(permitted, n, "forbidden entry")
        qty, limit, trigger = plan.qty, plan.limit, plan.stop
        require(type(qty) is int and 0 < qty <= depth, n, "depth")
        require(trigger < quote.bid <= price <= limit < plan.target, n, "ordering")
        require(all(p % tick == 0 for p in (limit, trigger, plan.target)), n, "tick")
        require(plan.target-limit == 2*(limit-trigger), n, "target")
        debit = limit*qty + cost(limit*qty)
        stop_floor = (trigger*9980//(10000*tick))*tick
        proceeds = stop_floor*qty - cost(stop_floor*qty)
        loss = debit - proceeds
        require(0 < debit <= min(cash, capital*40//100), n, "cash or stock weight")
        require(0 < loss <= capital*50//10000, n, "planned trade risk")
        require(loss <= capital*150//10000, n, "session risk")
        require(b.peak-capital+loss <= b.peak*600//10000, n, "drawdown headroom")
    return dict(results)


def session_trials(trials=1000, seed=109):
    rng = Random(seed)
    results = Counter()
    stocks = {**STOCKS}
    for i in range(4, 7):
        key = f"NSE_EQ|INE000A0111{i}"
        stocks[key] = Instrument(key, "SECTOR"+str(i), 5)
    for n in range(trials):
        log = ReplayLog(CAP)
        b = log.book
        engine = Engine(log, Paper(b))
        event = rng.choice(["gap", "emergency", "target", "stale", "cutoff", "stop"])
        results[event] += 1
        now = NOW
        each = lambda at, bid: {k: Quote(at, bid, bid+5, 100) for k in stocks}
        engine.cycle(now, each(now, 9995))
        names = list(stocks)
        rng.shuffle(names)
        q = each(now, 9995)
        engine.enter(now, stocks, q, [idea(k) for k in [names[0], *names]], now)
        require(len(b.positions) == 2, n, "duplicate or position budget")
        held = [t for t in b.trades if t.qty]
        require(len({t.sector for t in held}) == len(held), n, "sector")
        stressed = b.cash
        for t in held:
            stop, = t.working
            require(stop.kind == "stop" and stop.qty == t.qty, n, "protection")
            stressed += stop.price*stop.qty-cost(stop.price*stop.qty)
        require(CAP-stressed <= CAP*150//10000, n, "combined risk")
        now += timedelta(minutes=5)
        if event == "stale":
            partial = each(now, 9995)
            del partial[names[0]]
            try:
                engine.cycle(now, partial)
            except Unsafe:
                require(b.halt and len(b.positions) == 1, n, "stale halt")
            else:
                raise AssertionError("A stale holding must raise an alert")
            engine.cycle(now, each(now, 9995))
        else:
            if event == "cutoff":
                now = now.replace(hour=15, minute=0)
            bid = {"gap": 5*rng.randrange(900, 1880), "stop": held[0].stop,
                   "target": 5*rng.randrange(2042, 2100)}.get(event, 9995)
            engine.cycle(now, each(now, bid), emergency=event == "emergency")
        require(not b.positions, n, "residual exposure in liquid simulation")
        if event in {"emergency", "stale", "gap"}:
            require(bool(b.halt), n, "halt expected")
        if CAP-b.cash >= 18000:
            require(b.drawdown_lock, n, "persistent drawdown lock")
        before = len(b.trades)
        for _ in range(2):
            now += timedelta(minutes=5)
            engine.enter(now, stocks, each(now, 9995), [idea(k) for k in names], now)
            if b.halt or event == "cutoff":
                require(len(b.trades) == before, n, "entry after stop")
            require(len(b.trades) <= 4 and len(b.positions) <= 2, n, "daily cap")
            engine.cycle(now, each(now, 10400))
        require(len({t.key for t in b.trades}) == len(b.trades), n, "duplicate symbol")
        require(not b.positions and not any(t.working for t in b.trades), n, "not flat")
        cash = CAP
        for t in b.trades:
            units = 0
            for order in t.orders:
                buy = order.kind == "entry"
                units += order.filled if buy else -order.filled
                require(units >= 0, n, "oversold")
                cash += (-order.amount if buy else order.amount) - cost(order.amount)
            require(units == 0, n, "quantity conservation")
        require(cash == b.cash and cash >= 0, n, "cash conservation")
    return dict(results)


def gap_example():
    log = ReplayLog(CAP)
    engine = Engine(log, Paper(log.book))
    engine.cycle(NOW, quotes())
    engine.enter(NOW, STOCKS, quotes(), [idea(A)], NOW)
    t, = log.book.trades
    entry, stop = t.orders
    now = NOW + timedelta(seconds=5)
    engine.cycle(now, quotes(now, bid=9300))
    later = NOW + timedelta(minutes=5)
    engine.enter(later, STOCKS, quotes(later), [idea(B)], later)
    return dict(shares=entry.filled, entry=entry.price/100, stop=stop.trigger/100,
                stop_limit=stop.price/100, next_bid=93, exit=t.orders[-1].price/100,
                modeled_loss=(CAP-log.book.cash)/100, halt=log.book.halt,
                entries=len(log.book.trades), open=log.book.positions)


class Properties(unittest.TestCase):
    def test_10000_sizing_trials(self):
        results = sizing_trials()
        self.assertEqual(sum(results.values()), 10000)
        self.assertGreater(results["accepted"], 500)
        self.assertGreater(results["skipped"], 500)

    def test_1000_sessions(self):
        results = session_trials()
        self.assertEqual(sum(results.values()), 1000)
        self.assertEqual(len(results), 6)

    def test_gap_can_exceed_daily_trigger_but_blocks_next_buy(self):
        result = gap_example()
        self.assertGreater(result["modeled_loss"], 45)
        self.assertIn("daily loss", result["halt"])
        self.assertEqual(result["entries"], 1)
        self.assertEqual(result["open"], {})


if __name__ == "__main__":
    print(json.dumps({"sizing": sizing_trials(), "sessions": session_trials(),
                      "gap": gap_example()}, indent=2))
