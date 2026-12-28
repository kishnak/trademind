"""Fault injection at the order/position boundary. No outbound requests."""
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intraday.book import Book, Journal, NotSubmitted, Unsafe, fee
from intraday.engine import Engine, Paper
from intraday.limits import size, stop_limit
from intraday.market import IST, Quote, universe
from intraday.runner import bind_session, read_book
from intraday.strategy import Idea

STOCKS = universe("examples/synthetic.csv")
A, B, C = STOCKS
NOW = datetime(2025, 1, 6, 10, tzinfo=IST)
CAP = 300000


def quotes(now=NOW, bid=9995, depth=100):
    return {k: Quote(now, bid, bid+5, depth) for k in STOCKS}


def idea(k=A):
    return Idea(k, "opening-breakout", 1., 10000, 100)


class Execution(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "paper.sqlite"
        self.connect()
        self.engine.cycle(NOW, quotes())

    def connect(self):
        self.journal = Journal(self.path, Book.create("paper", "paper", CAP))
        self.addCleanup(self.journal.close)
        self.book = self.journal.book
        self.broker = Paper(self.book)
        self.engine = Engine(self.journal, self.broker)

    def enter(self, *symbols, now=NOW):
        self.engine.enter(now, STOCKS, quotes(now), [idea(k) for k in symbols or [A]], now)

    def test_entry_risk_reserves_cash_fees_and_stop_slippage(self):
        self.enter()
        t, = self.book.trades
        buy, stop = t.orders
        self.assertEqual(stop.status, "trigger pending")
        self.assertEqual(t.qty, stop.qty)
        self.assertEqual(stop.price, stop_limit(t.stop, t.tick))
        self.assertGreaterEqual(self.book.cash, .6*CAP)
        proceeds = stop.price * t.qty
        self.assertLessEqual(CAP-self.book.cash-proceeds+fee(proceeds), .005*CAP)
        self.assertEqual(self.book.cash, CAP-buy.amount-fee(buy.amount))

    def test_repeated_scan_and_daily_duplicate(self):
        self.enter(A, A)
        self.enter(B)
        self.enter(A, now=NOW+timedelta(minutes=5))
        self.assertEqual(list(self.book.positions), [A])
        self.assertEqual(self.book.scans, 2)

    def test_depth_cash_spread_age_price_time_and_unsupported_plan(self):
        st, q = STOCKS[A], quotes()[A]
        def plan(i=idea(), quote=q, now=NOW, cash=CAP):
            return size(self.book, i, st, quote, now, cash)[0]
        self.assertIsNone(plan(cash=0))
        self.assertIsNone(plan(cash=10005))
        self.assertEqual(plan(quote=replace(q, size=1)).qty, 1)
        self.assertIsNone(plan(quote=replace(q, bid=9700)))
        self.assertIsNone(plan(quote=replace(q, size=0)))
        self.assertIsNone(plan(quote=replace(q, at=NOW+timedelta(seconds=1))))
        self.assertIsNone(plan(now=NOW+timedelta(seconds=11)))
        self.assertIsNone(plan(i=replace(idea(), reference=9900)))
        self.assertIsNone(plan(i=replace(idea(), distance=500)))
        for when in [NOW.replace(hour=9, minute=30), NOW.replace(hour=14, minute=40)]:
            self.assertIsNone(plan(now=when, quote=replace(q, at=when)))

    def test_position_limit_and_sector_cap(self):
        self.enter(A, B, C)
        self.assertEqual(list(self.book.positions), [A, B])
        other = replace(STOCKS[B], sector=STOCKS[A].sector)
        self.book.trades.pop()
        self.assertIsNone(size(self.book, idea(B), other, quotes()[B], NOW, CAP)[0])

    def test_timeout_after_broker_acceptance_never_repeats_buy(self):
        original = self.broker.place
        def timeout(t, o):
            original(t, o)
            raise TimeoutError
        with patch.object(self.broker, "place", side_effect=timeout):
            with self.assertRaises(TimeoutError):
                self.enter()
        pending = read_book(self.path)
        self.assertEqual(pending.trades[0].orders[0].status, "intent")
        self.assertTrue(pending.halt)
        self.engine.cycle(NOW, quotes())
        self.enter(B, now=NOW+timedelta(minutes=5))
        self.assertEqual([o.kind for o in self.book.trades[0].orders], ["entry", "exit"])
        self.assertEqual(self.book.positions, {})

    def test_missing_ack_and_tag_do_not_authorize_retry(self):
        with patch.object(self.broker, "place", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.enter()
        with self.assertRaisesRegex(Unsafe, "missing"):
            self.engine.cycle(NOW, quotes())
        self.assertTrue(self.book.halt)
        self.assertEqual(len(self.book.trades[0].orders), 1)

    def test_local_refusal_is_distinct_from_ambiguous_timeout(self):
        with patch.object(self.broker, "place", side_effect=NotSubmitted):
            with self.assertRaises(NotSubmitted):
                self.enter()
        self.assertEqual(read_book(self.path).trades, [])
        self.assertTrue(self.book.halt)
        self.engine.cycle(NOW, quotes())

    def test_partial_cancel_protects_confirmed_quantity(self):
        original = self.broker.place
        def partial(t, o):
            if o.kind == "entry":
                row = self.broker._row(t, o, "cancelled", 2, 2*o.price)
                self.broker.rows[o.tag] = row
                return row["order_id"]
            return original(t, o)
        with patch.object(self.broker, "place", side_effect=partial):
            self.enter()
        t, = self.book.trades
        self.assertEqual(t.qty, 2)
        self.assertEqual(t.working[0].qty, 2)
        self.engine.sync()
        self.assertEqual(t.qty, 2)

    def test_cancel_fill_race_never_oversells(self):
        self.enter()
        t, = self.book.trades
        def race(o):
            self.broker.rows[o.tag] = self.broker._row(t, o, "complete", o.qty, o.price*o.qty)
        with patch.object(self.broker, "cancel", side_effect=race):
            self.engine.cycle(NOW, quotes(bid=10500))
        self.assertFalse(self.book.positions)
        self.assertEqual(len(t.orders), 2)
        self.assertLess(t.flow, 0)

    def test_no_second_sell_without_cancel_confirmation(self):
        self.enter()
        with patch.object(self.broker, "cancel", return_value=None) as c:
            for _ in range(2):
                with self.assertRaisesRegex(Unsafe, "Cancel not confirmed"):
                    self.engine.cycle(NOW, quotes(bid=10500))
            c.assert_called_once()
        self.assertTrue(self.book.positions)
        self.assertEqual(len(self.book.trades[0].orders), 2)

    def reject(self, kind):
        original = self.broker.place
        def place(t, o):
            if o.kind == kind:
                row = self.broker._row(t, o, "rejected", 0, 0)
                self.broker.rows[o.tag] = row
                return row["order_id"]
            return original(t, o)
        return patch.object(self.broker, "place", side_effect=place)

    def test_rejected_entry_has_no_phantom_fill(self):
        with self.reject("entry"):
            self.enter(A, B)
        self.assertTrue(self.book.halt)
        self.assertEqual(self.book.cash, CAP)
        self.assertEqual(self.book.positions, {})
        self.assertEqual(len(self.book.trades), 1)

    def test_rejected_stop_requests_exit_and_locks_entries(self):
        with self.reject("stop"):
            self.enter(A, B)
        self.assertTrue(self.book.halt)
        self.assertFalse(self.book.positions)
        self.assertEqual([o.kind for o in self.book.trades[0].orders], ["entry", "stop", "exit"])

    def test_rejected_exit_keeps_real_quantity_and_reprotects(self):
        self.enter()
        qty = self.book.positions[A]
        with self.reject("exit"):
            with self.assertRaisesRegex(Unsafe, "Residual"):
                self.engine.cycle(NOW, quotes(bid=10500))
        self.assertTrue(self.book.halt)
        self.assertEqual(self.book.positions[A], qty)
        self.assertEqual(self.book.trades[0].working[0].kind, "stop")
        self.assertEqual(self.book.summary()["closed_net"], "0.00")

    def test_broker_mismatch_freezes_entries(self):
        self.enter()
        with patch.object(self.broker, "snapshot", return_value=(list(self.broker.rows.values()), {})):
            with self.assertRaisesRegex(Unsafe, "Position mismatch"):
                self.engine.cycle(NOW, quotes())
        self.assertTrue(self.book.halt)

    def test_inconsistent_order_identity_or_fill_is_rejected(self):
        self.enter()
        t, = self.book.trades
        o = t.orders[0]
        row = self.broker.rows[o.tag]
        for change in (dict(tag="unknown"), dict(filled_quantity=o.qty-1),
                       dict(instrument_token=B), dict(average_price=1000), dict(status="open")):
            with self.assertRaises(Unsafe):
                o.observe({**row, **change}, A)

    def test_stale_quote_leaves_protection_then_flattens(self):
        self.enter()
        now = NOW+timedelta(seconds=11)
        with self.assertRaisesRegex(Unsafe, "fresh bid"):
            self.engine.cycle(now, quotes())
        self.assertTrue(self.book.halt)
        self.assertEqual(self.book.trades[0].working[0].status, "trigger pending")
        self.engine.cycle(now, quotes(now))
        self.assertFalse(self.book.positions)

    def test_stop_and_target_use_net_cash(self):
        self.enter(A, B)
        low = self.book.trades[0].stop
        mixed = {**quotes(bid=10500), A: quotes(bid=low)[A]}
        self.engine.cycle(NOW, mixed)
        self.assertFalse(self.book.positions)
        first, second = self.book.trades
        self.assertLess(first.flow, 0)
        self.assertGreater(second.flow, 0)
        self.assertEqual(self.book.cash, CAP+first.flow+second.flow)
        self.engine.sync()
        self.assertEqual(self.book.cash, CAP+first.flow+second.flow)

    def test_daily_marked_loss_locks_across_restart_then_carries_cash(self):
        self.enter()
        self.engine.cycle(NOW, quotes(bid=9300))
        self.assertIn("daily loss", self.book.halt)
        self.assertLess(self.book.cash, .985*CAP)
        closed = self.book.cash
        self.journal.close()
        self.connect()
        self.enter(B, now=NOW+timedelta(minutes=5))
        self.assertFalse(self.book.positions)
        tomorrow = NOW+timedelta(days=1)
        self.engine.cycle(tomorrow, quotes(tomorrow))
        self.assertFalse(self.book.halt)
        self.assertEqual(self.book.start, closed)

    def test_drawdown_lock_persists_after_next_day(self):
        self.enter()
        self.engine.cycle(NOW, quotes(bid=7000))
        self.assertTrue(self.book.drawdown_lock)
        tomorrow = NOW+timedelta(days=1)
        self.engine.cycle(tomorrow, quotes(tomorrow))
        self.assertEqual(self.book.halt, "drawdown lock")

    def test_session_cutoff_and_emergency_flatten(self):
        self.enter()
        end = NOW.replace(hour=15)
        self.engine.cycle(end, quotes(end))
        self.assertFalse(self.book.positions)
        tomorrow = NOW+timedelta(days=1)
        self.engine.cycle(tomorrow, quotes(tomorrow))
        self.enter(now=tomorrow)
        self.engine.cycle(tomorrow, quotes(tomorrow), emergency=True)
        self.assertFalse(self.book.positions)
        self.assertTrue(self.book.halt)

    def test_restart_and_time_limit(self):
        self.enter()
        self.journal.close()
        self.connect()
        later = NOW+timedelta(minutes=45)
        self.engine.cycle(later, quotes(later))
        self.assertFalse(self.book.positions)
        self.assertEqual(self.book.trades[0].exit_reason, "time limit")

    def test_unresolved_previous_day_never_resets(self):
        self.enter()
        with self.assertRaisesRegex(Unsafe, "prior session"):
            self.engine.cycle(NOW+timedelta(days=1), {})
        self.assertEqual(self.book.day, str(NOW.date()))
        self.assertTrue(self.book.positions)

    def test_lock_and_mode_and_proof_isolation(self):
        with self.assertRaises(BlockingIOError):
            Journal(self.path, self.book)
        bind_session(self.journal, "first")
        with self.assertRaises(Unsafe):
            bind_session(self.journal, "second")
        self.journal.close()
        real = Book.create("live", "account", CAP)
        with self.assertRaises(Unsafe):
            Paper(real)
        with self.assertRaises(Unsafe):
            Journal(self.path, real)
        with self.assertRaises(Unsafe):
            Journal(self.path.with_name("live.sqlite"), real)
        with self.assertRaises(Unsafe):
            Journal(self.path, Book.create("paper", "paper", CAP+1))
