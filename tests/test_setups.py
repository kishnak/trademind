"""Controlled OHLCV shapes exercise all three decisions and real replay exits."""
from dataclasses import replace
from datetime import datetime
import unittest

from intraday.engine import Engine, Paper
from intraday.market import BAR, BENCH, IST, Bar, Instrument, universe
from intraday.research import ReplayLog, estimate, select, session
from intraday.strategy import rank


STOCKS = universe("examples/synthetic.csv")
A, B, C = STOCKS
START = datetime(2025, 1, 6, 9, 15, tzinfo=IST)
END = START+6*BAR
PATTERNS = {
    "opening-breakout": [10005, 10008, 10010, 10010, 10005, 10090],
    "momentum": [10005, 10008, 10010, 10035, 10045, 10080],
    "vwap-reclaim": [10020, 10015, 10005, 9990, 9950, 10025],
}


def series(key, prices, opening=10000, volume=200000):
    result = []
    for n, close in enumerate(prices):
        op = prices[n-1] if n else opening
        result.append(Bar(START+n*BAR, key, op, max(op, close)+5, min(op, close)-5,
                          close, volume if n == 5 else 100000))
    return result


def history(setup):
    growing = setup != "vwap-reclaim"
    return {
        A: series(A, PATTERNS[setup]),
        B: series(B, [10020 if growing else 9980]*6, volume=100000),
        C: series(C, [9980]*6, volume=100000),
        BENCH: series(BENCH, [2000000+i*(1200 if growing else 0) for i in range(6)],
                      opening=2000000, volume=0),
    }


def path(setup, move):
    """The candles before entry are identical for all three futures."""
    h = history(setup)
    for key, bars in h.items():
        price = bars[-1].close
        for n in range(6, 70):
            close = price + (move if key == A and n == 6 else 0)
            bars.append(Bar(START+n*BAR, key, price, max(price, close)+5,
                            min(price, close)-5, close, 100000))
            price = close
    return {b.start: {k: stream[n] for k, stream in h.items()} for n, b in enumerate(h[A])}


class Setups(unittest.TestCase):
    def test_exact_setup_and_regime(self):
        for setup in PATTERNS:
            with self.subTest(setup=setup):
                regime, signals = rank(history(setup), STOCKS, END)
                self.assertEqual(regime, "range" if setup == "vwap-reclaim" else "uptrend")
                self.assertEqual([(s.key, s.setup) for s in signals], [(A, setup)])

    def test_low_volume_blocks_each_setup(self):
        for name in PATTERNS:
            h = history(name)
            h[A][-1] = replace(h[A][-1], volume=100000)
            self.assertFalse(rank(h, STOCKS, END)[1])

    def test_breakout_has_priority_over_simultaneous_momentum(self):
        h = history("opening-breakout")
        self.assertEqual(rank(h, STOCKS, END)[1][0].setup, "opening-breakout")
        # Opening volume requirement fails while four-bar momentum still qualifies.
        h[A][-1] = replace(h[A][-1], volume=130000)
        self.assertEqual(rank(h, STOCKS, END)[1][0].setup, "momentum")

    def test_momentum_cannot_use_its_own_bar_for_prior_high(self):
        h = history("momentum")
        h[A][-2] = replace(h[A][-2], high=h[A][-1].close)
        self.assertFalse(rank(h, STOCKS, END)[1])

    def test_vwap_reclaim_needs_crossing(self):
        h = history("vwap-reclaim")
        h[A] = series(A, [10005, 10005, 10005, 10005, 10035, 10065])
        self.assertFalse(rank(h, STOCKS, END)[1])

    def test_low_breadth_weak_and_volatile_benchmarks(self):
        h = history("opening-breakout")
        h[B] = series(B, [9970]*6)
        self.assertEqual(rank(h, STOCKS, END), ("weak or unclear", []))
        h = history("momentum")
        h[BENCH] = series(BENCH, [2000000-i*2000 for i in range(6)], opening=2000000)
        self.assertEqual(rank(h, STOCKS, END), ("weak or unclear", []))
        h[BENCH][-1] = replace(h[BENCH][-1], high=2050000)
        self.assertEqual(rank(h, STOCKS, END), ("volatility pause", []))

    def test_sector_can_veto_individual_strength(self):
        h = history("opening-breakout")
        h[C] = series(C, [9830]*6)
        grouped = {**STOCKS, C: replace(STOCKS[C], sector=STOCKS[A].sector)}
        self.assertEqual(rank(h, grouped, END)[1], [])

    def test_top_rank_and_history_can_disagree(self):
        h = history("opening-breakout")
        h[B] = series(B, PATTERNS["momentum"], volume=300000)
        _, ideas = rank(h, STOCKS, END)
        self.assertEqual([x.key for x in ideas], [B, A])
        model = estimate({"momentum": [5]*20, "opening-breakout": [10]*20})
        self.assertEqual([x.key for x in select(ideas, model)], [A, B])
        self.assertEqual(select(ideas, {}), [])
        self.assertEqual(select(ideas, None), ideas)
        self.assertEqual([x.key for x in select(ideas, estimate({"momentum": [-5]*20,
                                                              "opening-breakout": [10]*20}))], [A])

    def test_replay_entry_is_independent_of_future_outcome(self):
        for setup in PATTERNS:
            results = []
            for move in (180, -180, 0):
                with self.subTest(setup=setup, move=move):
                    log = ReplayLog(300000)
                    engine = Engine(log, Paper(log.book))
                    trade, = session(engine, path(setup, move), STOCKS,
                                     {setup: {"score_bps": 10}})
                    self.assertFalse(log.book.positions)
                    self.assertEqual(trade.setup, setup)
                    self.assertEqual(trade.since, END.isoformat())
                    self.assertEqual(trade.qty, 0)
                    self.assertFalse(trade.working)
                    if move > 0:
                        self.assertEqual(trade.exit_reason, "target")
                        self.assertGreater(trade.flow, 0)
                    elif move < 0:
                        self.assertEqual(trade.orders[1].status, "complete")
                        self.assertLess(trade.flow, 0)
                    else:
                        self.assertEqual(trade.exit_reason, "time limit")
                        self.assertLess(trade.flow, 0)
                    entry = trade.orders[0]
                    results.append((entry.price, entry.qty, trade.stop, trade.target))
            self.assertEqual(len(set(results)), 1)

    def test_untrained_or_unapproved_setup_never_enters(self):
        for setup in PATTERNS:
            log = ReplayLog(300000)
            trades = session(Engine(log, Paper(log.book)), path(setup, 180), STOCKS, {})
            self.assertFalse(trades)
            self.assertEqual(log.book.cash, 300000)

    def test_outside_hours_or_bad_alignment_removes_signal(self):
        for name in PATTERNS:
            h = history(name)
            self.assertFalse(rank(h, STOCKS, END.replace(hour=15))[1])
            h[C].pop(2)
            self.assertEqual(rank(h, STOCKS, END), ("incomplete universe", []))

    def test_cash_equity_only(self):
        for key in ("NSE_FO|1234", "MCX_FO|1234", BENCH):
            with self.assertRaises(ValueError):
                Instrument(key, "IT", 5)

    def test_reclaim_requires_previous_bar_below_its_own_vwap(self):
        h = history("vwap-reclaim")
        # The last bar lifts cumulative VWAP above the previous close, but that
        # previous close was already above its contemporaneous VWAP.
        h[A] = series(A, [10000, 10000, 10000, 10000, 10005, 10080])
        self.assertEqual(rank(h, STOCKS, END), ("range", []))

    def test_range_boundary_is_inclusive_in_paise(self):
        h = history("vwap-reclaim")
        for change in (-3000, 3000):
            p = 2000000+change
            h[BENCH][-1] = replace(h[BENCH][-1], close=p, high=2003010, low=1996990)
            self.assertEqual(rank(h, STOCKS, END)[0], "range")
        h[BENCH][-1] = replace(h[BENCH][-1], close=2003001)
        self.assertEqual(rank(h, STOCKS, END)[0], "weak or unclear")
