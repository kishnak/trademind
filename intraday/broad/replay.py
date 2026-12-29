"""Historical data only. Execute simulated fills through TradeMind's existing risk engine."""
from collections import Counter, defaultdict
from datetime import timedelta
from typing import NamedTuple

from ..book import Unsafe, fee
from ..engine import Engine, Paper
from ..market import Quote
from ..research import ReplayLog, _intrabar, report
from .signals import decision


class Candle(NamedTuple):
    open: int
    high: int
    low: int
    close: int
    volume: int
    minutes: int
    starts: int


class Tape:
    def __init__(self, day, symbols, bars, stocks):
        self.day = day
        self.pos = {s: j for j, s in enumerate(symbols)}
        self.stocks, self.bars = stocks, bars
        self.stamps = [decision(day, k) for k in range(70)]
        self.cache = {}

    def candle(self, t, name):
        slot = (t, name)
        if slot not in self.cache:
            self.cache[slot] = Candle(*map(int, self.bars[t, self.pos[name]]))
        return self.cache[slot]


def replay(log, tape, candidates, label=False, counters=None):
    """Only the opening quote is used for a new entry. Incomplete held bars are counted."""
    if log.book.mode != "replay":
        raise Unsafe("Offline replay only")
    engine = Engine(log, Paper(log.book))
    counters = Counter() if counters is None else counters
    orders = defaultdict(list)
    for pick in candidates:
        orders[pick.bar].append(pick.idea)
    start = candidates[0].bar if label else 0
    for t in range(start, 70):
        now = tape.stamps[t]
        held = set(log.book.positions)
        if not held and not orders.get(t) and t != start:
            if label:
                break
            continue
        quotes, row = {}, {}
        for name in sorted(held | {a.key for a in orders[t]}):
            b = tape.candle(t, name)
            if name in held:
                if not b.minutes:
                    raise Unsafe(f"Missing held candle {name} {now}")
                if b.minutes != 5:
                    counters["partial_held_bars"] += 1
                if not b.starts:
                    counters["delayed_exit_quotes"] += 1
            elif not b.starts:
                counters["missing_open"] += 1
                continue
            tick = tape.stocks[name].tick
            quotes[name] = Quote(now, b.open - tick, b.open + tick, 10**8)
            row[name] = b
        engine.cycle(now, quotes)
        ideas = [i for i in orders[t] if i.key in quotes]
        # A delayed held quote can only settle an exit later in this bucket.
        # Do not reuse that cash or free slot for a decision at the bucket open.
        if ideas and any(not row[name].starts for name in held):
            counters["deferred_entry_candidates"] += len(ideas)
            ideas = []
        if ideas:
            engine.enter(now, tape.stocks, quotes, ideas, now)
        if log.book.positions:
            for name in set(log.book.positions) - held:
                if row[name].minutes != 5:
                    counters["partial_held_bars"] += 1
            _intrabar(engine, row, now + timedelta(seconds=1), quotes)
    if log.book.positions or any(t.working for t in log.book.trades):
        raise Unsafe("Open exposure at session end")
    return [t for t in log.book.trades if t.orders[0].filled]


def label_bps(tape, pick, capital):
    """One independent example, never posted to the session or live ledger."""
    log = ReplayLog(capital)
    try:
        result = replay(log, tape, [pick], label=True)
    except Unsafe as exc:
        if str(exc).startswith("Missing held candle"):
            return None
        raise
    if not result:
        return None
    trade, = result
    return trade.flow * 10000 / trade.orders[0].amount


class Portfolio:
    def __init__(self, capital):
        self.log = ReplayLog(capital)
        self.trades = []
        self.counters = Counter()
        self.daily = []

    def day(self, tape, picks):
        start = self.log.book.cash
        trades = replay(self.log, tape, picks, counters=self.counters)
        self.trades.extend(trades)
        cash = self.log.book.cash
        if cash != start + sum(t.flow for t in trades):
            raise Unsafe("Session cash mismatch")
        self.log.book.validate()
        self.daily.append(dict(date=str(tape.day), cash=cash / 100, net=(cash-start) / 100,
                               trades=len(trades), halt=self.log.book.halt))
        return trades

    def summary(self):
        stats = report(self.log, self.trades)
        costs = sum(fee(o.amount) for t in self.trades for o in t.orders)
        return dict(**stats, fees=costs/100, before_fees=(sum(t.flow for t in self.trades)+costs)/100,
                    days=sum(d["trades"] > 0 for d in self.daily), data_flags=dict(self.counters),
                    skips=dict(Counter(d["reason"] for e, d in self.log.events if e == "skip")),
                    stocks=dict(Counter(t.key for t in self.trades)),
                    setups=dict(Counter(t.setup for t in self.trades)),
                    exits=dict(Counter(t.exit_reason or "stop" for t in self.trades)))


def trade_rows(trades):
    result = []
    for t in trades:
        entry = t.orders[0]
        sell = sum(o.amount for o in t.orders[1:])
        result.append(dict(when=t.since, symbol=t.key, setup=t.setup, qty=entry.filled,
                           buy=entry.amount/entry.filled/100, sell=sell/entry.filled/100,
                           net=t.flow/100, fees=sum(fee(o.amount) for o in t.orders)/100,
                           exit=t.exit_reason or "stop"))
    return result
