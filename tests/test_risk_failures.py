"""Failure injection at risk boundaries, independent of an Upstox account."""
from dataclasses import asdict, replace
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intraday.book import Book, Journal, NotSubmitted, Unsafe
from intraday.engine import Engine, Paper
from intraday.limits import size, update_guard
from intraday.runner import read_book
from intraday.upstox import APIClient, Stream
from tests.test_engine import A, B, C, CAP, NOW, STOCKS, idea, quotes


class Faults(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "paper.sqlite"
        self.start()
        self.engine.cycle(NOW, quotes())

    def start(self):
        self.log = Journal(self.path, Book.create("paper", "paper", CAP))
        self.addCleanup(self.log.close)
        self.book = self.log.book
        self.broker = Paper(self.book)
        self.engine = Engine(self.log, self.broker)

    def buy(self, *keys):
        self.engine.enter(NOW, STOCKS, quotes(), [idea(k) for k in keys], NOW)

    def test_mark_open_loss_before_next_buy(self):
        self.buy(A)
        now = NOW + timedelta(minutes=5)
        q = quotes(now)
        q[A] = quotes(now, bid=9200)[A]
        self.engine.enter(now, STOCKS, q, [idea(B)], now)
        self.assertIn("daily loss", self.book.halt)
        self.assertEqual([t.key for t in self.book.trades], [A])

    def test_missing_held_tick_between_scan_and_entry(self):
        self.buy(A)
        now = NOW + timedelta(minutes=5)
        q = quotes(now)
        del q[A]
        self.engine.enter(now, STOCKS, q, [idea(B)], now)
        self.assertTrue(self.book.halt)
        self.assertEqual([t.key for t in self.book.trades], [A])

    def test_exit_due_between_scan_and_buy_has_priority(self):
        self.buy(A)
        now = NOW + timedelta(minutes=5)
        q = quotes(now)
        q[A] = quotes(now, bid=10400)[A]
        self.engine.enter(now, STOCKS, q, [idea(B)], now)
        self.assertNotIn(B, self.book.positions)
        self.engine.cycle(now, q)
        self.assertFalse(self.book.positions)

    def test_stale_first_instrument_does_not_strand_second_on_halt(self):
        self.buy(A, B)
        with self.assertRaisesRegex(Unsafe, "fresh bid"):
            self.engine.cycle(NOW, {B: quotes()[B]}, emergency=True)
        self.assertEqual(list(self.book.positions), [A])
        self.assertEqual(self.book.trades[0].working[0].status, "trigger pending")
        self.engine.cycle(NOW, quotes())
        self.assertFalse(self.book.positions)

    def test_unconfirmed_cancel_does_not_block_independent_exit(self):
        self.buy(A, B)
        stop = self.book.trades[0].working[0]
        original = self.broker.cancel
        def cancel(order):
            if order is not stop:
                original(order)
        with patch.object(self.broker, "cancel", side_effect=cancel):
            with self.assertRaisesRegex(Unsafe, "Cancel not confirmed"):
                self.engine.cycle(NOW, quotes(), emergency=True)
        self.assertTrue(stop.cancelling)
        self.assertEqual(list(self.book.positions), [A])
        self.assertEqual(len(self.book.trades[0].orders), 2)

    def test_mismatch_does_not_persist_a_false_flat_position(self):
        self.buy(A)
        initial = dict(self.book.positions)
        t, = self.book.trades
        stop, = t.working
        self.broker.rows[stop.tag] = self.broker._row(
            t, stop, "complete", stop.qty, stop.qty*stop.price)
        rows = list(self.broker.rows.values())
        with patch.object(self.broker, "snapshot", return_value=(rows, initial)):
            with self.assertRaisesRegex(Unsafe, "Position mismatch"):
                self.engine.cycle(NOW, quotes())
        snapshot = read_book(self.path)
        self.assertEqual(snapshot.positions, initial)
        self.assertEqual(snapshot.trades[0].working[0].tag, stop.tag)
        self.assertTrue(snapshot.halt)
        self.engine.cycle(NOW, quotes())
        self.assertFalse(self.book.positions)
        self.assertEqual(len(t.orders), 2)

    def test_conflicting_second_order_does_not_commit_the_first(self):
        self.buy(A, B)
        before = [asdict(t) for t in self.book.trades]
        first, second = self.book.trades
        stop = first.working[0]
        self.broker.rows[stop.tag] = self.broker._row(
            first, stop, "complete", stop.qty, stop.qty*stop.price)
        self.broker.rows[second.working[0].tag]["product"] = "D"
        with self.assertRaises(Unsafe):
            self.engine.cycle(NOW, quotes())
        self.assertEqual([asdict(t) for t in self.book.trades], before)

    def test_confirmed_partial_exit_protects_only_the_residual(self):
        self.buy(A)
        t, = self.book.trades
        n = t.qty
        original = self.broker.place
        def partial(trade, o):
            if o.kind != "exit":
                return original(trade, o)
            row = self.broker._row(trade, o, "cancelled", 2, o.price*2)
            self.broker.rows[o.tag] = row
            return row["order_id"]
        with patch.object(self.broker, "place", side_effect=partial):
            with self.assertRaisesRegex(Unsafe, "Residual"):
                self.engine.cycle(NOW, quotes(bid=10500))
        self.assertEqual(t.qty, n-2)
        self.assertEqual(t.working[0].qty, n-2)
        self.log.close()
        self.start()
        self.engine.cycle(NOW, quotes())
        self.assertEqual(self.book.positions, {})
        self.assertEqual(sum(o.filled for o in self.book.trades[0].orders[1:]), n)

    def test_timeout_after_exit_does_not_sell_twice(self):
        self.buy(A)
        original = self.broker.place
        def drop(t, order):
            original(t, order)
            raise TimeoutError
        with patch.object(self.broker, "place", side_effect=drop):
            with self.assertRaises(TimeoutError):
                self.engine.cycle(NOW, quotes(), emergency=True)
        self.engine.cycle(NOW, quotes())
        self.assertFalse(self.book.positions)
        self.assertEqual([o.kind for o in self.book.trades[0].orders].count("exit"), 1)

    def test_bad_numeric_inputs_never_result_in_a_plan(self):
        st, q = STOCKS[A], quotes()[A]
        for bad in (float("nan"), float("inf"), True):
            with self.subTest(value=bad):
                self.assertIsNone(size(self.book, idea(), st, q, NOW, bad)[0])
                self.assertIsNone(size(self.book, idea(), st, replace(q, size=bad), NOW, CAP)[0])
                self.assertIsNone(size(self.book, replace(idea(), distance=bad), st, q, NOW, CAP)[0])

    def test_corrupted_state_rejected_even_if_sqlite_is_readable(self):
        for key, value in [("start", float("nan")), ("peak", float("inf")),
                           ("max_drawdown", .07), ("scans", -1)]:
            state = {**asdict(self.book), key: value}
            with self.subTest(field=key), self.assertRaises((Unsafe, ValueError)):
                Book.load(json.dumps(state))

    def test_unsubmitted_local_throttle_never_creates_unknown_intent(self):
        api = APIClient("synthetic", trading=True)
        with patch("intraday.upstox.time.monotonic", return_value=1), \
                patch("intraday.upstox.request.build_opener") as transport:
            for _ in range(5):
                api._reserve(True)
            with self.assertRaises(NotSubmitted):
                api._call("/v3/order/place", "POST", {})
            transport.assert_not_called()

    def test_market_closed_frame_blocks_stray_ticks_until_reopen(self):
        stream = Stream(STOCKS)
        m = dict(ltpc=dict(ltt=int(NOW.timestamp()*1000)), marketLevel=dict(
            bidAskQuote=[dict(bidP=99.95, askP=100, bidQ=50, askQ=50)]))
        frame = {"feeds": {A: {"fullFeed": {"marketFF": m}}}}
        stream.message({"marketInfo": {"segmentStatus": {"NSE_EQ": "NORMAL_CLOSE"}}})
        stream.message(frame)
        self.assertFalse(stream.snapshot())
        stream.message({"marketInfo": {"segmentStatus": {"NSE_EQ": "NORMAL_OPEN"}}})
        stream.message(frame)
        self.assertIn(A, stream.snapshot())

    def test_exact_daily_and_drawdown_thresholds_are_inclusive(self):
        for loss, daily, locked in [(4499, False, False), (4500, True, False),
                                    (17999, True, False), (18000, True, True)]:
            b = Book.create("paper", "paper", CAP)
            with patch.object(b, "mark", return_value=CAP-loss):
                update_guard(b, {})
            self.assertEqual(bool(b.halt), daily)
            self.assertEqual(b.drawdown_lock, locked)

    def test_one_depth_snapshot_cannot_fill_two_sells(self):
        self.buy(A)
        t, = self.book.trades
        units = t.qty
        now = NOW + timedelta(seconds=5)
        with self.assertRaisesRegex(Unsafe, "Residual"):
            self.engine.cycle(now, quotes(now, bid=t.stop, depth=2))
        self.assertTrue(self.book.halt)
        self.assertEqual([o.filled for o in t.orders[1:]], [2, 0, 0])
        self.assertEqual(t.working[0].qty, units-2)
        later = now + timedelta(seconds=5)
        self.engine.cycle(later, quotes(later))
        self.assertFalse(self.book.positions)
        self.assertEqual(sum(o.filled for o in t.orders[1:]), units)

    def test_thin_bid_cannot_create_a_full_paper_profit(self):
        self.buy(A)
        t, = self.book.trades
        now = NOW + timedelta(seconds=5)
        with self.assertRaisesRegex(Unsafe, "Residual"):
            self.engine.cycle(now, quotes(now, bid=10500, depth=1))
        self.assertEqual(t.qty, t.orders[0].qty-1)
        self.assertEqual(t.working[0].qty, t.qty)
        self.assertEqual(self.book.summary()["closed_net"], "0.00")

    def test_unverified_account_state_survives_restart_and_day_change(self):
        with patch.object(self.broker, "snapshot", return_value=([], {A: 12})):
            with self.assertRaises(Unsafe):
                self.engine.cycle(NOW, quotes())
        self.log.close()
        self.start()
        self.assertTrue(self.book.summary()["reconciliation_required"])
        with self.assertRaises(Unsafe):
            self.book.advance("2025-01-07")
        self.engine.cycle(NOW, quotes())
        self.assertFalse(self.book.unreconciled)
        self.assertTrue(self.book.halt)

    def test_confirmed_gap_fill_persists_if_crash_precedes_mark(self):
        self.buy(A)
        t, = self.book.trades
        now = NOW + timedelta(seconds=5)
        self.broker.advance(self.book, quotes(now, bid=7000), now)
        self.engine.sync()
        self.engine._cancel(t, t.working[0])
        self.engine._submit(t, "exit", t.qty, 6995)
        self.log.close()
        self.start()
        self.book.advance("2025-01-07")
        self.assertTrue(self.book.drawdown_lock)
        self.assertEqual(self.book.halt, "drawdown lock")

    def test_api_budget_leaves_capacity_for_protection_and_exit(self):
        api = APIClient("synthetic", trading=True)
        with patch("intraday.upstox.time.monotonic", return_value=1), \
                patch("intraday.upstox.request.build_opener") as transport:
            for _ in range(3):
                api._reserve(True)
            with self.assertRaises(NotSubmitted):
                api._call("/v3/order/cancel?order_id=demo", "DELETE")
            api._reserve(True)
            with self.assertRaises(NotSubmitted):
                api._call("/v3/order/place", "POST", {"transaction_type": "BUY"})
            transport.assert_not_called()

    def test_four_attempts_even_if_zero_units_fill(self):
        stocks = dict(STOCKS)
        for i in (4, 5):
            k = f"NSE_EQ|INE000A0111{i}"
            stocks[k] = replace(STOCKS[C], key=k)
        q = {k: quotes()[A] for k in stocks}
        def no_fill(t, order):
            self.assertEqual(order.kind, "entry")
            row = self.broker._row(t, order, "cancelled", 0, 0)
            self.broker.rows[order.tag] = row
            return row["order_id"]
        with patch.object(self.broker, "place", side_effect=no_fill):
            self.engine.enter(NOW, stocks, q, [idea(k) for k in stocks], NOW)
        self.assertEqual(len(self.book.trades), 4)
        self.assertFalse(self.book.positions)
        self.assertEqual(self.book.cash, CAP)
