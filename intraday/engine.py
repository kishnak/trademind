"""Single-writer order state machine shared by replay, forward paper and Upstox."""
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from uuid import uuid4

from .book import NotSubmitted, Order, Trade, Unsafe
from .limits import SLIP_BP, size, stop_limit, update_guard
from .market import FLAT, floor_tick


class DeferredExit(Unsafe):
    """This symbol needs another observation. The account snapshot is consistent."""


class Engine:
    def __init__(self, journal, broker):
        self.journal, self.broker, self.book = journal, broker, journal.book
        if self.book.mode != broker.mode:
            raise Unsafe("Broker and ledger modes differ")

    def halt(self, reason):
        if not self.book.halt:
            self.book.halt = reason
            self.journal.save("halt")

    def sync(self):
        """Stage every observation before changing any confirmed quantity or cash."""
        try:
            pending = self._validated_snapshot()
        except Exception:
            if not self.book.unreconciled:
                self.book.unreconciled = True
                self.book.halt = self.book.halt or "reconciliation required"
                self.journal.save("unconfirmed broker state")
            raise
        if pending or self.book.unreconciled:
            for original, observed in pending:
                # _submit and _cancel retain references to these exact orders.
                original.oid = observed.oid
                original.status = observed.status
                original.filled = observed.filled
                original.amount = observed.amount
            self.book.unreconciled = False
            self.journal.save("broker update")

    def _validated_snapshot(self):
        rows, positions = self.broker.snapshot(self.book)
        orders = [o for t in self.book.trades for o in t.orders]
        by_tag = {row["tag"]: row for row in rows}
        if (len(rows) != len(orders) or len(by_tag) != len(rows)
                or set(by_tag) != {o.tag for o in orders}):
            raise Unsafe("Unknown or missing orders; do not retry")
        if len({r["order_id"] for r in rows}) != len(rows):
            raise Unsafe("Ambiguous broker order IDs")
        changes, projected = [], {}
        for trade in self.book.trades:
            preview = replace(trade, orders=[])
            for order in trade.orders:
                observed = replace(order)
                observed.observe(by_tag[order.tag], trade.key)
                preview.orders.append(observed)
                if observed != order:
                    changes.append((order, observed))
            if preview.qty < 0 or len(preview.working) > 1:
                raise Unsafe("Short or overlapping order detected")
            if preview.qty:
                projected[trade.key] = preview.qty
        if projected != positions or any(type(q) is not int or q <= 0 for q in positions.values()):
            raise Unsafe("Position mismatch. Reconcile broker activity.")
        return changes

    def _submit(self, t, kind, qty, price, trigger=0):
        if t.working or qty <= 0 or price <= 0 or (kind != "entry" and qty != t.qty):
            raise Unsafe("Invalid order transition")
        if kind == "entry" and (self.book.halt or t.orders):
            raise Unsafe("Entry locked")
        o = Order("tm" + uuid4().hex[:18], kind, qty, price, trigger)
        t.orders.append(o)
        # Commit before touching the wire. A timeout leaves this intent outstanding.
        self.journal.save("intent " + kind)
        try:
            o.oid = self.broker.place(t, o)
        except NotSubmitted:
            # Only a proven local refusal can retire a tag without an order book row.
            t.orders.pop()
            if not t.orders:
                self.book.trades.remove(t)
            self.halt("preflight refused")
            self.journal.save("not submitted", dict(tag=o.tag, kind=kind))
            raise
        if not o.oid:
            raise Unsafe("Unknown acknowledgement")
        self.journal.save("ack " + kind)
        self.sync()
        if o.status == "rejected":
            self.halt("rejected " + kind)
        return o

    def _cancel(self, t, o):
        if not o.cancelling:
            o.cancelling = True
            self.journal.save("cancel requested")
            try:
                self.broker.cancel(o)
            except NotSubmitted:
                o.cancelling = False
                self.journal.save("cancel not submitted")
                raise DeferredExit("Local refusal. Stop cancellation was not sent.") from None
        self.sync()
        # The stop may have filled during the cancellation race.
        return o.done

    def _protect(self, t):
        if not t.qty or t.working:
            return
        price = stop_limit(t.stop, t.tick)
        o = self._submit(t, "stop", t.qty, price, t.stop)
        if t.qty and not o.done and o.status != "trigger pending":
            self.halt("protection uncertain")
            raise Unsafe("Protective order not confirmed. Check broker immediately.")
        if t.qty and o.done:
            self.halt("protection failed")
            t.exit_reason = "protection failed"
            self.journal.save("unprotected")

    def _manage(self, t, now, quote):
        """Uncertain states never authorize another sell. Exit only our net units."""
        if t.working and t.working[0].kind != "stop":
            raise Unsafe("IOC order not terminal; awaiting order book")
        if not t.qty:
            if t.working:
                raise Unsafe("Unexpected orphan order")
            if not t.exit_reason and t.orders and t.orders[-1].kind == "stop" and t.orders[-1].filled:
                t.exit_reason = "stop"
            return
        if t.working:
            active = t.working[0]
            if active.qty - active.filled != t.qty:
                raise Unsafe("Protection quantity mismatch")
            if active.status == "open" or active.filled or active.cancelling:
                t.exit_reason = t.exit_reason or "stop triggered"
            elif active.status != "trigger pending":
                raise Unsafe("Protective stop unconfirmed")
        elif t.orders[-1].kind == "stop":
            t.exit_reason = t.exit_reason or "stop no longer active"
            self.halt("stop no longer active")

        fresh = quote and quote.fresh(now)
        if self.book.halt or now.time() >= FLAT:
            t.exit_reason = t.exit_reason or self.book.halt or "session cutoff"
        elif now - datetime.fromisoformat(t.since) >= timedelta(minutes=45):
            t.exit_reason = t.exit_reason or "time limit"
        elif fresh and (quote.bid <= t.stop or quote.bid >= t.target):
            t.exit_reason = t.exit_reason or ("stop" if quote.bid <= t.stop else "target")
        if not t.exit_reason:
            self._protect(t)
            if not t.exit_reason or not t.qty:
                return
        if not fresh:
            if not t.working and t.orders[-1].status != "rejected":
                self._protect(t)
            raise DeferredExit("Cannot flatten without a fresh bid. Check position now.")
        attempts = sum(o.kind == "exit" for o in t.orders)
        if attempts >= 2:
            raise DeferredExit("Unfilled exit limit reached. Manual intervention required.")
        limit = floor_tick(quote.bid * (10000 - SLIP_BP) // 10000, t.tick)
        if limit <= 0:
            raise DeferredExit("No valid tick for exit. Check position now.")
        if (t.working and not t.working[0].cancelling and self.book.mode == "live"
                and not self.broker.exit_ready(t.key, limit)):
            raise DeferredExit("Current bid cannot support exit. Leaving stop in place.")
        if t.working and not self._cancel(t, t.working[0]):
            raise DeferredExit("Cancel not confirmed")
        if not t.qty:
            return
        try:
            o = self._submit(t, "exit", t.qty, limit)
        except NotSubmitted:
            if not t.working:
                self._protect(t)
            raise
        if t.qty:
            self.halt("exit incomplete")
            if o.done:
                self._protect(t)
                if t.working:
                    raise DeferredExit("Residual position after exit. Check broker now.")
            raise Unsafe("Residual position after exit. Check broker now.")

    def _mark(self, now, quotes):
        keys = self.book.positions
        if any(k not in quotes or not quotes[k].fresh(now) for k in keys):
            if keys:
                self.halt("stale held quote")
            return
        previous = self.book.peak, self.book.halt, self.book.max_drawdown
        update_guard(self.book, {k: quotes[k].bid for k in keys})
        if previous != (self.book.peak, self.book.halt, self.book.max_drawdown):
            self.journal.save("mark")

    def cycle(self, now, quotes, *, emergency=False):
        """Always manage exits before evaluating any entries."""
        try:
            day = now.date().isoformat()
            if self.book.day != day:
                self.book.advance(day)
                self.journal.save("session")
            if emergency:
                self.halt("operator halt")
            self.broker.advance(self.book, quotes, now)
            self.sync()
            self._mark(now, quotes)
            deferred = None
            for t in self.book.trades:
                try:
                    self._manage(t, now, quotes.get(t.key))
                except DeferredExit as exc:
                    # An illiquid first stock must not strand a second, sellable one.
                    # Transport errors and inconsistent snapshots still stop all writes.
                    self.halt("exit deferred")
                    deferred = deferred or exc
            self._mark(now, quotes)
            if deferred:
                raise deferred
            if now.time() >= FLAT and self.book.positions:
                raise Unsafe("Not flat at cutoff")
        except Exception:
            self.halt("reconciliation required")
            raise

    def _can_add(self, now, quotes):
        self._mark(now, quotes)
        if self.book.halt or self.book.unreconciled:
            return False
        for trade in self.book.trades:
            if not trade.qty:
                continue
            if (not trade.stop < quotes[trade.key].bid < trade.target
                    or now - datetime.fromisoformat(trade.since) >= timedelta(minutes=45)
                    or any(o.filled for o in trade.working)):
                return False
        return True

    def enter(self, now, stocks, quotes, ideas, decision_time):
        """Consume each complete ranked cross-section once, even across crashes."""
        if (self.book.halt or not 0 <= (now - decision_time).total_seconds() <= 55
                or decision_time.minute % 5 or decision_time.second or decision_time.microsecond):
            return
        scan = decision_time.isoformat()
        if self.book.last_scan >= scan:
            return
        self.book.last_scan = scan
        self.book.scans += 1
        self.journal.save("ranked scan", dict(at=scan, ideas=[asdict(i) for i in ideas]))
        try:
            for idea in ideas:
                if not self._can_add(now, quotes):
                    break
                st = stocks[idea.key]
                cash = self.broker.available(self.book)
                if self.book.mode == "live":
                    # An earlier stop can fill, or the portfolio can breach its limit,
                    # while a scan or funds request is in flight.
                    self.sync()
                    now, quotes = self.broker.entry_view()
                    if not 0 <= (now - decision_time).total_seconds() <= 55 or not self._can_add(now, quotes):
                        break
                quote = quotes.get(st.key)
                plan, reason = size(self.book, idea, st, quote, now, cash)
                if not plan:
                    self.journal.save("skip", dict(key=st.key, reason=reason))
                    continue
                t = Trade(st.key, st.sector, st.tick, idea.setup, now.isoformat(), plan.stop, plan.target)
                self.book.trades.append(t)
                self._submit(t, "entry", plan.qty, plan.limit)
                self._manage(t, now, quote)
                self._mark(now, quotes)
        except Exception:
            self.halt("entry or protection uncertain")
            raise


class Paper:
    """Synchronous simulated exchange, with separate acknowledgement and fill events."""
    def __init__(self, book):
        if book.mode not in ("paper", "replay"):
            raise Unsafe("Paper cannot attach to a real ledger")
        self.mode = book.mode
        self.rows = {}
        self.depth = {}
        for t in book.trades:
            for o in t.orders:
                if not o.oid or (not o.done and (o.kind != "stop" or o.cancelling)):
                    raise Unsafe("Interrupted simulation; inspect journal")
                self.rows[o.tag] = self._row(t, o, o.status, o.filled, o.amount)

    @staticmethod
    def _row(t, o, status, filled, amount):
        return dict(tag=o.tag, order_id=o.oid or "sim" + o.tag, instrument_token=t.key,
                    validity="DAY" if o.kind == "stop" else "IOC", is_amo=False,
                    product="I", transaction_type="BUY" if o.kind == "entry" else "SELL",
                    order_type="SL" if o.kind == "stop" else "LIMIT",
                    quantity=o.qty, filled_quantity=filled, status=status,
                    price=o.price / 100, trigger_price=o.trigger / 100,
                    average_price=amount / filled / 100 if filled else 0)

    def _sell(self, t, o):
        # At most the visible size on this tick. A stop and the following IOC
        # must not consume the same liquidity twice.
        stamp, bid, left = self.depth.get(t.key, (None, 0, 0))
        units = min(o.qty-o.filled, left) if bid >= o.price else 0
        self.depth[t.key] = stamp, bid, left-units
        filled = o.filled+units
        status = "complete" if filled == o.qty else ("open" if o.kind == "stop" else "cancelled")
        return self._row(t, o, status, filled, o.amount+units*o.price)

    def place(self, t, o):
        if o.kind == "stop":
            row = self._row(t, o, "trigger pending", 0, 0)
        elif o.kind == "exit":
            row = self._sell(t, o)
        else:
            row = self._row(t, o, "complete", o.qty, o.price * o.qty)
        self.rows[o.tag] = row
        return row["order_id"]

    def advance(self, book, quotes, now):
        if not book.trades:
            self.rows.clear()
        for k, q in quotes.items():
            if q.fresh(now):
                prev = self.depth.get(k)
                left = min(q.size, prev[2]) if prev and prev[:2] == (q.at, q.bid) else q.size
                self.depth[k] = q.at, q.bid, left
        for t in book.trades:
            q = quotes.get(t.key)
            if not q or not q.fresh(now):
                continue
            for o in t.working:
                if o.kind == "stop" and (q.bid <= o.trigger or o.status == "open"):
                    self.rows[o.tag] = self._sell(t, o)

    def cancel(self, o):
        self.rows[o.tag]["status"] = "cancelled"

    def snapshot(self, book):
        pos = {}
        for row in self.rows.values():
            k = row["instrument_token"]
            sign = 1 if row["transaction_type"] == "BUY" else -1
            pos[k] = pos.get(k, 0) + sign * row["filled_quantity"]
        return list(self.rows.values()), {k: v for k, v in pos.items() if v}

    @staticmethod
    def available(book):
        return book.cash
