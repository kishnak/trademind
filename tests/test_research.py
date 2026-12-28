"""Replay timing, evidence requirements and input integrity."""
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from intraday.book import Book, Journal, Unsafe
from intraday.engine import Engine, Paper
from intraday.market import BAR, BENCH, Instrument, read_csv, save_csv, universe
from intraday.research import (ReplayLog, _intrabar, demo, estimate, reviewed,
                               walk_forward)
from intraday.runner import bind_session, paper_gate, record_paper
from intraday.strategy import rank
from tests.test_engine import A, B, CAP, NOW, STOCKS, idea, quotes


def tape(days):
    data = defaultdict(dict)
    bars = demo(STOCKS)
    for n in range(days):
        for bar in bars:
            at = bar.start+timedelta(days=n)
            if at.weekday() < 5:
                data[at][bar.key] = replace(bar, start=at)
    return data


class Market(unittest.TestCase):
    def test_bad_data_and_duplicates(self):
        with self.assertRaises(ValueError):
            Instrument("NSE_FO|12345", "IT", 5)
        with self.assertRaises(ValueError):
            Instrument(A, "", 3)
        bar = demo(STOCKS)[0]
        for invalid in (dict(start=NOW.replace(tzinfo=None)), dict(volume=-1),
                        dict(low=bar.high), dict(start=NOW.replace(minute=1))):
            with self.assertRaises(ValueError):
                replace(bar, **invalid)
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/"bad.csv"
            save_csv(file, [bar, bar])
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                read_csv(file, STOCKS)

    def test_universe_sample_and_synthetic_roundtrip(self):
        self.assertEqual(len(universe("examples/universe.csv")), 5)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"example.csv"
            save_csv(path, demo(STOCKS))
            self.assertEqual(read_csv(path, STOCKS), tape(1))
            with self.assertRaises(FileExistsError):
                save_csv(path, [])

    def test_rank_requires_complete_bars_and_benchmark(self):
        end = NOW.replace(hour=9, minute=35)
        h = defaultdict(list)
        for b in demo(STOCKS):
            if b.start < end:
                h[b.key].append(b)
        regime, choices = rank(h, STOCKS, end)
        self.assertEqual(regime, "uptrend")
        self.assertEqual(len(choices), 3)
        self.assertGreater(choices[0].strength, choices[-1].strength)
        self.assertEqual(rank(h, STOCKS, end+BAR)[1], [])
        self.assertEqual(rank({**h, B: h[B][1:]}, STOCKS, end)[1], [])
        self.assertEqual(rank({**h, BENCH: []}, STOCKS, end)[1], [])
        h[BENCH][-1] = replace(h[BENCH][-1], high=2100000)
        self.assertEqual(rank(h, STOCKS, end), ("volatility pause", []))

    def test_same_bar_both_levels_touched_stop_first(self):
        journal = ReplayLog(CAP)
        engine = Engine(journal, Paper(journal.book))
        engine.cycle(NOW, quotes())
        engine.enter(NOW, STOCKS, quotes(), [idea()], NOW)
        bar = replace(demo(STOCKS)[1], start=NOW, high=10500, low=9700)
        _intrabar(engine, {A: bar}, NOW, quotes())
        self.assertFalse(journal.book.positions)
        self.assertLess(journal.book.cash, CAP)

    def test_incomplete_replay_aborts(self):
        data = tape(1)
        del data[min(data)][A]
        with self.assertRaisesRegex(ValueError, "Missing aligned"):
            walk_forward(data, STOCKS, CAP)

    def test_evidence_minimum_and_uncertainty(self):
        self.assertFalse(estimate({"a": [100]*19}))
        self.assertFalse(estimate({"a": [10, -11]*10}))
        self.assertFalse(estimate({"a": [1]*19+[1000]}))
        self.assertIn("a", estimate({"a": [10]*20}))

    def test_single_day_never_passes(self):
        report = walk_forward(tape(1), STOCKS, CAP)
        self.assertEqual(report["exploratory"]["trades"], 2)
        self.assertEqual(report["forward"]["trades"], 0)
        self.assertFalse(report["model"])
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"one.json"
            path.write_text(json.dumps(report))
            with self.assertRaises(Unsafe):
                reviewed(path, STOCKS, CAP, date(2025, 1, 7))

    def test_only_completed_prior_days_train_model(self):
        # Duplicate a deliberately profitable fixture to reach the branches,
        # never as evidence for real trading.
        report = walk_forward(tape(84), STOCKS, CAP)
        self.assertEqual(report["sessions"], 60)
        self.assertTrue(all(not d["eligible"] for d in report["daily"][:20]))
        self.assertEqual(report["daily"][20]["eligible"], ["opening-breakout"])
        self.assertEqual(report["forward"]["trades"], 80)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"fake.json"
            path.write_text(json.dumps(report))
            tomorrow = date(2025, 3, 29)
            self.assertTrue(reviewed(path, STOCKS, CAP, tomorrow))
            for cap, day in [(CAP+1, tomorrow), (CAP, date(2025, 3, 28)), (CAP, date(2026, 1, 5))]:
                with self.assertRaises(Unsafe):
                    reviewed(path, STOCKS, cap, day)
            for k, v in [("net", "-1"), ("drawdown_lock", True), ("trades", 2),
                         ("max_drawdown_pct", 6)]:
                bad = {**report, "forward": {**report["forward"], k: v}}
                path.write_text(json.dumps(bad))
                with self.assertRaises(Unsafe):
                    reviewed(path, STOCKS, CAP, tomorrow)
            for edit in ({"version": "nse-5m-v1"}, {"version": "nse-5m-v2"},
                         {"sessions": float("nan")},
                         {"forward": {**report["forward"], "trades": float("nan")}}):
                path.write_text(json.dumps({**report, **edit}))
                with self.assertRaises(Unsafe):
                    reviewed(path, STOCKS, CAP, tomorrow)
            report["forward_by_setup"] = {}
            path.write_text(json.dumps(report))
            with self.assertRaises(Unsafe):
                reviewed(path, STOCKS, CAP, tomorrow)


class Evidence(unittest.TestCase):
    def test_paper_gate_counts_crashes_halts_and_matches_strategy(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"paper.sqlite"
            def check(proof="v", setup="breakout"):
                paper_gate(path, proof, CAP, date(2025, 5, 1), {setup: {}})
            with self.assertRaises(Unsafe):
                check()
            with Journal(path, Book.create("paper", "paper", CAP)) as log:
                def day(n, finish=True, **changes):
                    d = str(date(2025, 1, 1)+timedelta(days=n))
                    log.book.advance(d)
                    log.save("session")
                    bind_session(log, "v")
                    if finish:
                        item = dict(day=d, proof="v", trades=1, scans=61, pnl=5, capital=CAP,
                                    setups={"breakout": 5}, halt="")
                        log.save("paper finish", {**item, **changes})
                for n in range(19):
                    day(n)
                with self.assertRaises(Unsafe):
                    check()
                day(19)
                check()
                with self.assertRaises(Unsafe):
                    check(proof="different")
                with self.assertRaises(Unsafe):
                    check(setup="other")
                day(20, finish=False)
                with self.assertRaises(Unsafe):
                    check()
                log.book.halt = "risk"
                record_paper(log)
                day(21)
                with self.assertRaises(Unsafe):
                    check()
                for n in range(22, 41):
                    day(n)
                check()
                day(41, scans=1)
                with self.assertRaises(Unsafe):
                    check()
