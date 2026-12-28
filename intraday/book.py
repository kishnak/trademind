"""Durable order intents and cumulative broker fills. No double booking on replay."""
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
from math import isfinite
from pathlib import Path
from typing import Optional
import fcntl
import json
import sqlite3

from .market import IST, rupees

DONE = {"complete", "cancelled", "rejected"}


class Unsafe(RuntimeError):
    """Stop submitting orders and reconcile before proceeding."""


class NotSubmitted(Unsafe):
    """A local safety check failed before any broker request was attempted."""


@dataclass
class Order:
    tag: str
    kind: str
    qty: int
    price: int
    trigger: int = 0
    oid: str = ""
    status: str = "intent"
    filled: int = 0
    amount: int = 0
    cancelling: bool = False

    @property
    def done(self):
        return self.status in DONE

    def observe(self, row, key):
        """Acknowledge only observations matching the exact submitted order."""
        from .market import paise

        oid = row.get("order_id")
        status = str(row["status"]).strip().lower()
        filled = row["filled_quantity"]
        side = "BUY" if self.kind == "entry" else "SELL"
        if (not isinstance(oid, str) or not oid or (self.oid and self.oid != oid)
                or row["tag"] != self.tag or type(row["quantity"]) is not int
                or row["instrument_token"] != key or row["product"] != "I"
                or row["quantity"] != self.qty or row["transaction_type"] != side
                or row["validity"] != ("DAY" if self.kind == "stop" else "IOC")
                or row["is_amo"] is not False
                or row["order_type"] != ("SL" if self.kind == "stop" else "LIMIT")
                or paise(row["price"]) != self.price
                or paise(row.get("trigger_price") or 0) != self.trigger
                or type(filled) is not int or not self.filled <= filled <= self.qty
                or (status == "complete" and filled != self.qty)
                or (status == "rejected" and filled)
                or (status == "trigger pending" and (self.kind != "stop" or filled))
                or (self.done and (status != self.status or filled != self.filled))):
            raise Unsafe("Order identity, status or quantity mismatch")
        amount = paise(Decimal(str(row["average_price"])) * filled) if filled else 0
        if (filled and (amount <= 0 or (side == "BUY" and amount > self.price * filled)
                        or (side == "SELL" and amount < self.price * filled))):
            raise Unsafe("Execution outside submitted limit")
        if amount < self.amount or (
                filled == self.filled and amount != self.amount):
            raise Unsafe("Invalid cumulative fill value")
        self.oid, self.status, self.filled, self.amount = oid, status, filled, amount


def fee(notional):
    # Conservative research assumption per executed side, not a contract note.
    return (notional * 16 + 9999) // 10000


@dataclass
class Trade:
    key: str
    sector: str
    tick: int
    setup: str
    since: str
    stop: int
    target: int
    orders: list[Order] = field(default_factory=list)
    exit_reason: str = ""

    @property
    def qty(self):
        return sum(o.filled if o.kind == "entry" else -o.filled for o in self.orders)

    @property
    def flow(self):
        return sum((-o.amount if o.kind == "entry" else o.amount) - fee(o.amount)
                   for o in self.orders)

    @property
    def working(self):
        return [o for o in self.orders if not o.done]


@dataclass
class Book:
    mode: str
    account: str
    capital: int
    start: int
    peak: int
    day: str = ""
    trades: list[Trade] = field(default_factory=list)
    halt: str = ""
    drawdown_lock: bool = False
    max_drawdown: float = 0.0
    last_scan: str = ""
    proof: str = ""
    scans: int = 0
    unreconciled: bool = False

    @classmethod
    def create(cls, mode, account, capital):
        if (mode not in ("paper", "replay", "live") or type(capital) is not int
                or capital <= 0 or not account):
            raise ValueError("Invalid account or capital")
        return cls(mode, account, capital, capital, capital)

    def advance(self, today):
        if self.day == today:
            return
        if self.unreconciled or today < self.day or any(t.qty or t.working for t in self.trades):
            raise Unsafe("Unresolved prior session or clock rollback. Check broker immediately.")
        if self.day:
            # A process can die after saving its last fill but before its last mark.
            from .limits import update_guard
            update_guard(self, {})
        self.start = self.cash
        self.trades = []
        self.last_scan = ""
        self.proof = ""
        self.scans = 0
        self.day = today
        self.halt = "drawdown lock" if self.drawdown_lock else ""

    @property
    def cash(self):
        return self.start + sum(t.flow for t in self.trades)

    @property
    def positions(self):
        return {t.key: t.qty for t in self.trades if t.qty}

    def mark(self, prices):
        return self.cash + sum(prices[k] * q - fee(prices[k] * q) for k, q in self.positions.items())

    def summary(self):
        return dict(mode=self.mode, session=self.day, free_cash=rupees(self.cash),
                    open_qty=self.positions, halt=self.halt, peak=rupees(self.peak),
                    reconciliation_required=self.unreconciled or any(
                        o.status == "intent" or o.cancelling for t in self.trades for o in t.working),
                    max_drawdown_pct=round(self.max_drawdown * 100, 3),
                    working=[o.tag for t in self.trades for o in t.working],
                    closed_net=rupees(sum(t.flow for t in self.trades if not t.qty and not t.working)))

    @classmethod
    def load(cls, raw):
        data = json.loads(raw)
        for trade in data["trades"]:
            trade["orders"] = [Order(**o) for o in trade["orders"]]
        data["trades"] = [Trade(**t) for t in data["trades"]]
        book = cls(**data)
        book.validate()
        return book

    def validate(self):
        """Reject an incoherent snapshot even if the SQLite file is intact."""
        from .limits import DRAWDOWN_BP, MAX_DAILY, MAX_POSITIONS

        if (any(type(x) is not int for x in (self.capital, self.peak, self.start, self.scans))
                or self.capital <= 0 or self.peak < self.capital or not 0 <= self.start <= self.peak
                or self.scans < 0 or type(self.drawdown_lock) is not bool
                or type(self.unreconciled) is not bool
                or type(self.max_drawdown) not in (int, float) or not isfinite(self.max_drawdown)
                or not 0 <= self.max_drawdown <= 1
                or (self.max_drawdown >= DRAWDOWN_BP / 10000 and not self.drawdown_lock)
                or ((self.drawdown_lock or self.unreconciled) and not self.halt)):
            raise Unsafe("Inconsistent ledger balances or locks. Reconcile manually.")

        if len(self.trades) > MAX_DAILY or len({t.key for t in self.trades}) != len(self.trades):
            raise Unsafe("Inconsistent daily entries. Reconcile manually.")
        tags = set()
        for t in self.trades:
            if (not t.orders or t.orders[0].kind != "entry"
                    or any(o.kind == "entry" for o in t.orders[1:])
                    or any(type(x) is not int or x <= 0 for x in (t.tick, t.stop, t.target))
                    or t.stop >= t.target or len(t.working) > 1):
                raise Unsafe("Inconsistent trade. Reconcile manually.")
            for o in t.orders:
                if (any(type(x) is not int for x in (o.qty, o.filled, o.amount, o.price, o.trigger))
                        or not o.tag or o.tag in tags or o.kind not in ("entry", "exit", "stop")
                        or o.price <= 0 or o.qty < 1 or not 0 <= o.filled <= o.qty or o.amount < 0
                        or (o.status == "complete" and o.filled != o.qty)
                        or (o.filled == 0) != (o.amount == 0)):
                    raise Unsafe("Inconsistent order. Reconcile manually.")
                tags.add(o.tag)
            if t.qty < 0:
                raise Unsafe("Negative position. Reconcile manually.")
        if self.cash < 0 or len(self.positions) > MAX_POSITIONS:
            raise Unsafe("Invalid exposure. Reconcile manually.")


class Journal:
    """One writer per account on one host. Never recover by discarding an unreadable DB."""
    def __init__(self, path, initial, *, initialize=False):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = self.path.with_suffix(".lock").open("a+")
        self.db: Optional[sqlite3.Connection] = None
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            exists = self.path.exists()
            if initial.mode == "live" and not exists and not initialize:
                raise Unsafe("Live journal missing. Never reset it to bypass a halt.")
            if initialize and exists:
                raise Unsafe("Journal exists; refusing reset")
            self.db = sqlite3.connect(self.path, timeout=2)
            self.db.execute("PRAGMA synchronous=FULL")
            if self.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise Unsafe("Journal failed integrity check")
            if not exists:
                self.db.executescript("""
                    CREATE TABLE state(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
                    CREATE TABLE events(seq INTEGER PRIMARY KEY, at TEXT, event TEXT, body TEXT);
                """)
                self.book = initial
                self.save("created")
            else:
                row = self.db.execute("SELECT body FROM state WHERE id=1").fetchone()
                if not row:
                    raise Unsafe("Empty journal")
                self.book = Book.load(row[0])
                old = self.book
                if (old.mode, old.account, old.capital) != (initial.mode, initial.account, initial.capital):
                    raise Unsafe("Wrong account, mode or initial allocation")
        except BaseException:
            self.close()
            raise

    def save(self, event, details=None):
        body = json.dumps(asdict(self.book), allow_nan=False)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES (1, ?)", (body,))
            self.db.execute("INSERT INTO events(at,event,body) VALUES (?,?,?)",
                            (datetime.now(IST).isoformat(), event, body if details is None
                             else json.dumps(details, allow_nan=False)))

    def close(self):
        if self.db is not None:
            self.db.close()
        self.lock.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
