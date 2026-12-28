"""Durable order intents and cumulative broker fills. No double booking on replay."""
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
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
        if (not oid or (self.oid and self.oid != oid) or row["tag"] != self.tag
                or row["instrument_token"] != key or row["product"] != "I"
                or row["quantity"] != self.qty or row["transaction_type"] != side
                or row["validity"] != ("DAY" if self.kind == "stop" else "IOC")
                or row["is_amo"] is not False
                or row["order_type"] != ("SL" if self.kind == "stop" else "LIMIT")
                or paise(row["price"]) != self.price
                or paise(row.get("trigger_price") or 0) != self.trigger
                or type(filled) is not int or not self.filled <= filled <= self.qty
                or (status == "complete" and filled != self.qty)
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

    @classmethod
    def create(cls, mode, account, capital):
        if mode not in ("paper", "replay", "live") or capital <= 0 or not account:
            raise ValueError("Invalid account or capital")
        return cls(mode, account, capital, capital, capital)

    def advance(self, today):
        if self.day == today:
            return
        if today < self.day or any(t.qty or t.working for t in self.trades):
            raise Unsafe("Unresolved prior session or clock rollback. Check broker immediately.")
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
        if (book.capital <= 0 or book.peak < book.capital or book.start < 0
                or book.start > book.peak or book.cash < 0 or book.scans < 0
                or (book.drawdown_lock and not book.halt)
                or len({t.key for t in book.trades}) != len(book.trades)
                or any(t.qty < 0 or t.tick <= 0 or t.stop <= 0 or len(t.working) > 1
                       or not t.orders or t.orders[0].kind != "entry" for t in book.trades)
                or any(o.kind not in ("entry", "exit", "stop") or o.qty < 1
                       or not 0 <= o.filled <= o.qty or o.amount < 0
                       for t in book.trades for o in t.orders)):
            raise Unsafe("Inconsistent ledger. Reconcile manually.")
        return book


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
