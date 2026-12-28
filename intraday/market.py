"""Strict market inputs. Prices and cash are integer paise throughout the engine."""
import csv
import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
BAR = timedelta(minutes=5)
OPEN, FIRST, CUTOFF, FLAT = time(9, 15), time(9, 35), time(14, 40), time(15, 0)
BENCH = "NSE_INDEX|Nifty 50"
EQUITY = re.compile(r"NSE_EQ\|IN[A-Z0-9]{9}[0-9]")
COLUMNS = ("start", "key", "open", "high", "low", "close", "volume")


def paise(value):
    raw = Decimal(str(value))
    if not raw.is_finite() or raw < 0 or raw > 10**10:
        raise ValueError("Invalid rupee amount")
    return int((raw * 100).to_integral_value(rounding=ROUND_HALF_UP))


def rupees(value):
    return f"{value / 100:.2f}"


def stamp(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("Timezone required")
    return t.astimezone(IST)


def ceil_tick(x, tick):
    return ((x + tick - 1) // tick) * tick


def floor_tick(x, tick):
    return x // tick * tick


@dataclass(frozen=True)
class Instrument:
    key: str
    sector: str
    tick: int

    def __post_init__(self):
        if (not EQUITY.fullmatch(self.key) or not self.sector.strip()
                or self.tick not in (1, 5, 10, 50, 100, 500)):
            raise ValueError("Use an NSE cash equity with a sector and valid tick in paise")


def universe(path):
    stocks = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            item = Instrument(row["key"], row["sector"].strip().upper(), int(row["tick_paise"]))
            if item.key in stocks:
                raise ValueError("Duplicate instrument")
            stocks[item.key] = item
    if not 3 <= len(stocks) <= 20:
        raise ValueError("Use 3–20 liquid equities for this limited pilot")
    return stocks


@dataclass(frozen=True)
class Bar:
    start: datetime
    key: str
    open: int
    high: int
    low: int
    close: int
    volume: int

    def __post_init__(self):
        t = self.start
        if (t.utcoffset() is None or t.utcoffset() != timedelta(hours=5, minutes=30)
                or t.weekday() >= 5 or t.minute % 5 or t.second or t.microsecond
                or not OPEN <= t.time() < time(15, 30)):
            raise ValueError("Invalid regular NSE bar time")
        if self.key != BENCH and not EQUITY.fullmatch(self.key):
            raise ValueError("Invalid segment")
        if (not 0 < self.low <= min(self.open, self.close)
                or max(self.open, self.close) > self.high or self.volume < 0):
            raise ValueError("Bad OHLCV data")

    @classmethod
    def parse(cls, key, values):
        ts, o, h, low, c, v = values[:6]
        return cls(stamp(ts), key, paise(o), paise(h), paise(low), paise(c), int(v))

    def row(self):
        return [self.start.isoformat(), self.key, *map(rupees, (self.open, self.high, self.low, self.close)), self.volume]


def read_csv(path, stocks):
    by_time = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        if tuple(next(reader, ())) != COLUMNS:
            raise ValueError(f"CSV header must be {','.join(COLUMNS)}")
        for ts, key, *values in reader:
            bar = Bar.parse(key, [ts, *values])
            row = by_time.setdefault(bar.start, {})
            if key in row or key not in {*stocks, BENCH}:
                raise ValueError("Duplicate or unknown instrument")
            row[key] = bar
    if not by_time:
        raise ValueError("No candles")
    return dict(sorted(by_time.items()))


def save_csv(path, bars):
    with Path(path).open("x", newline="", encoding="utf8") as f:
        out = csv.writer(f)
        out.writerow(COLUMNS)
        for bar in sorted(bars, key=lambda b: (b.start, b.key)):
            out.writerow(bar.row())


@dataclass(frozen=True)
class Quote:
    at: datetime
    bid: int
    ask: int
    size: int

    def fresh(self, now):
        return (all(type(x) is int for x in (self.bid, self.ask, self.size))
                and 0 < self.bid <= self.ask and self.size > 0
                and 0 <= (now - self.at).total_seconds() <= 10)

    def liquid(self, now):
        return self.fresh(now) and (self.ask - self.bid) * 10000 <= 15 * self.bid
