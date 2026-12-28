"""Exercise the timed supervisor with an artificial exchange and no network."""
from collections import defaultdict
from concurrent.futures import Future
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from intraday.book import Book, Journal, Unsafe
from intraday.engine import Engine, Paper
from intraday.market import BAR, Quote
from intraday.research import demo
from intraday.runner import _loop, bind_session, read_book
from tests.test_engine import CAP, NOW, STOCKS


class FakeClock:
    at = NOW

    @classmethod
    def now(cls, tz):
        return cls.at.astimezone(tz)

    @classmethod
    def tick(cls, seconds):
        cls.at += timedelta(seconds=seconds)


class Session(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.halt = self.folder/"HALT"
        self.path = self.folder/"paper.sqlite"
        self.log = Journal(self.path, Book.create("paper", "paper", CAP))
        self.addCleanup(self.log.close)
        self.engine = Engine(self.log, Paper(self.log.book))
        self.api, self.stream, self.pool = Mock(), Mock(), Mock()
        self.api.normal.return_value = True
        self.api.closed.side_effect = self.closed
        self.pool.submit.side_effect = self.submit
        self.stream.snapshot.side_effect = self.snapshot
        self.bars = demo(STOCKS)
        FakeClock.at = NOW.replace(hour=9, minute=30)
        self.log.book.advance(str(NOW.date()))
        self.log.save("session")
        bind_session(self.log, "exploration")

    @staticmethod
    def submit(fn, *args):
        future = Future()
        future.set_result(fn(*args))
        return future

    def closed(self, stocks, end):
        history = defaultdict(list)
        for bar in self.bars:
            if bar.start + BAR <= end:
                history[bar.key].append(bar)
        return history

    def snapshot(self):
        at = FakeClock.at
        return {b.key: Quote(at, b.open-5, b.open+5, 100)
                for b in self.bars if b.key in STOCKS and b.start <= at < b.start+BAR}

    def supervise(self):
        with patch("intraday.runner.datetime", FakeClock), patch("intraday.runner.HALT", self.halt), \
                patch("intraday.runner.time.sleep", FakeClock.tick), patch("builtins.print"):
            _loop(self.engine, self.api, self.stream, self.pool, STOCKS, None, NOW.date(), "exploration")

    def test_full_paper_session(self):
        self.supervise()
        book = read_book(self.path)
        self.assertEqual(book.scans, 61)
        self.assertEqual(len(book.trades), 2)
        self.assertFalse(book.positions)
        self.assertFalse(book.halt)
        self.assertEqual(FakeClock.at.hour, 15)
        finish, = self.log.db.execute("SELECT body FROM events WHERE event='paper finish'").fetchone()
        self.assertEqual(json.loads(finish)["pnl"], book.cash-CAP)

    def test_halt_during_exposure(self):
        def interrupt():
            if self.log.book.positions:
                self.halt.touch()
            return self.snapshot()
        self.stream.snapshot.side_effect = interrupt
        self.supervise()
        book = read_book(self.path)
        self.assertEqual(book.halt, "operator halt")
        self.assertFalse(book.positions)
        self.assertEqual(book.scans, 1)

    def test_missing_feed_never_qualifies(self):
        self.stream.snapshot.side_effect = lambda: {}
        with self.assertRaisesRegex(Unsafe, "fresh market depth"):
            self.supervise()
        self.assertTrue(read_book(self.path).halt)
        self.assertEqual(self.log.db.execute("SELECT COUNT(*) FROM events WHERE event='paper finish'").fetchone()[0], 0)

    def test_fragmentary_feed_cannot_accumulate_paper_evidence(self):
        def one_symbol():
            q = self.snapshot()
            key = next(iter(q))
            return {key: q[key]}
        self.stream.snapshot.side_effect = one_symbol
        self.supervise()
        book = read_book(self.path)
        self.assertEqual(book.scans, 0)
        self.assertFalse(book.trades)
