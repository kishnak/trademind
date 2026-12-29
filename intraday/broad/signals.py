"""One cross-sectional scan per completed five-minute candle. No broker calls."""
from collections import deque
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
import csv
import re

import numpy as np
import pandas as pd

from ..market import IST, ceil_tick
from ..strategy import Idea
from .news import NEWS_FEATURES

SETUPS = ("opening-breakout", "momentum", "vwap-reclaim",
          "prior-high", "trend-pullback", "range-reversal")
# EQ includes some funds. These are historical name exclusions, not an ISIN master.
FUND = re.compile(r"ETF|BEES|LIQUID|SILVER|NIFTY|SENSEX|GILT|GOLDBETA|GOLDCASE|"
                  r"GOLDADD|GOLD1$|^GOLD$|^(TATA|AXIS|HDFC|SBI|GROWW|LIC|DSP|KOTAK|Q)GOLD$|"
                  r"^(TATSILV|BANKBETA|MON100|MAFANG|MOM100|GROWWSLVR|GROWWLIQID|"
                  r"HDFCSML250|AXISILVER|ICICIB22|MOTOUR|MOMENTUM50|SMALLCAP|ALPHA|"
                  r"MOCAPITAL|MODEFENCE|MOREALTY|GOLDAXIS|GOLDSHARE|MIDCAPBETA|GOLD360)$")
FEATURES = ("day", "week", "month", "index_day", "index_week", "index_month",
            "market", "market500", "breadth", "up_turnover", "relative",
            "group", "rv", "vwap_distance", "width", "minute", "gap",
            "log_lacs", "strength", *SETUPS, *NEWS_FEATURES)


@dataclass(frozen=True)
class Security:
    # Research identifiers deliberately cannot pass the broker's ISIN validator.
    key: str
    sector: str
    tick: int


@dataclass(frozen=True)
class Pick:
    bar: int
    idea: Idea
    features: tuple


class Industries(dict):
    """Optional dated sector map. A company missing here still gets scanned."""

    def __init__(self, path):
        super().__init__()
        self.aliases = {}
        if path:
            with Path(path).open(encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    symbol = r["Symbol"].strip()
                    if r["Industry"].strip():
                        self[symbol] = r["Industry"].strip()
                    company = re.sub(r"\s+(?:Ltd\.?|Limited)$", "", r.get("Company Name", "").strip(),
                                     flags=re.I)
                    if len(company) >= 4:
                        self.aliases[company.casefold()] = symbol


def industries(path):
    return Industries(path)


def ticks(rupees):
    # Estimated from the prior month-end, per NSE/CMTR/67133.
    return np.select([rupees < 250, rupees <= 1000, rupees <= 5000, rupees <= 10000,
                      rupees <= 20000], [1, 5, 10, 50, 100], 500)


def returns(matrix):
    """Columns of prices, through the previous close. 22 rows yield 21 changes."""
    if len(matrix) < 22:
        raise ValueError("Need 22 prior sessions")
    return np.array([matrix[-1] / matrix[-1 - k] - 1 for k in (1, 5, 21)])


class History:
    def __init__(self):
        self.history = deque(maxlen=22)
        self.month = None
        self.month_close = None

    def observe(self, day, eq, daily, close):
        if self.history and day <= self.history[-1][0]:
            raise ValueError("History must advance chronologically")
        df = pd.DataFrame(daily, index=eq, columns=["price", "turnover", "high", "low"])
        if (df.empty or not df.index.is_unique or (df.price <= 0).any() or close <= 0
                or (df.turnover < 0).any() or (df.low <= 0).any() or (df.high < df.low).any()
                or not np.isfinite(df.to_numpy()).all() or not np.isfinite(close)):
            raise ValueError("Invalid closing snapshot")
        if self.history:
            last, prior, _ = self.history[-1]
            if (last.year, last.month) != (day.year, day.month):
                # Retain month-end even after it leaves the 22-close rolling window.
                self.month_close = prior.price
                self.month = (day.year, day.month)
        self.history.append((day, df, close))

    def before(self, day):
        if len(self.history) < 22 or self.history[-1][0] >= day:
            raise ValueError("Only fully completed previous sessions can be used")
        if (day - self.history[-1][0]).days > 5:
            raise ValueError("Prior snapshot is stale")
        q = self.history[-1][1]
        names = q.index.to_numpy(dtype=str)
        prices = np.stack([r.reindex(names).price.to_numpy() for _, r, _ in self.history])
        turn = np.stack([r.reindex(names).turnover.to_numpy() for _, r, _ in self.history])
        closes = np.array([c for _, _, c in self.history])
        month = (day.year, day.month)
        if month != self.month:
            # When starting late in a month the month-end can fall outside 22 bars.
            earlier = [df for dt, df, _ in self.history if (dt.year, dt.month) < month]
            if not earlier:
                raise ValueError("Load the previous month-end for tick sizes")
            self.month_close = earlier[-1].price
            self.month = month
        with np.errstate(divide="ignore", invalid="ignore"):
            continuous = np.all((prices > 0) & np.isfinite(prices), axis=0)
            continuous &= (np.abs(prices[1:]/prices[:-1] - 1) < .24).all(axis=0)
            tr = returns(prices)
        month_end = self.month_close.reindex(names).to_numpy()
        liquidity = np.median(turn[-20:], axis=0)
        equity = np.array([not FUND.search(x) for x in names])
        ok = equity & continuous & (liquidity >= 500) & (prices[-1] >= 30) & (month_end > 0)
        return dict(names=names, prev=prices[-1]*100, high=q.high.to_numpy()*100,
                    low=q.low.to_numpy()*100, equity=equity, valid=ok, med=liquidity,
                    tick=ticks(month_end), stock=tr, market=returns(closes),
                    index_close=closes[-1], through=self.history[-1][0])


def load_events(path):
    """Optional timestamped risk notices. Use first observable time, never a date-only headline."""
    events = []
    if path:
        with Path(path).open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                pub = datetime.fromisoformat(r["published_at"])
                seen = datetime.fromisoformat(r["received_at"])
                if (pub.tzinfo is None or seen.tzinfo is None or seen < pub
                        or not r["symbol"].strip() or not r["source"].strip()):
                    raise ValueError("Bad event timestamps, symbol or source")
                events.append((seen.astimezone(IST), r["symbol"].strip().upper()))
    return events


def market_mode(nifty, wide, improving, breadth, demand, past, span):
    votes = sum(float(x) > 0 for x in past)
    if abs(nifty) > .025 or span > .012 or abs(wide) > .03:
        return "volatile"
    if (nifty >= .002 and improving and wide > 0 and breadth >= .55 and
            demand >= .52 and (votes >= 1 or nifty >= .005)):
        return "trend"
    if abs(nifty) <= .0015 and .30 <= breadth <= .70 and .30 <= demand <= .70:
        return "range"
    return "weak"


def pattern_masks(mode, x):
    """In each column the first matching setup wins. All comparisons use closed bars."""
    if mode == "trend":
        trend = (x["rel"] > 0) & (x["group"] >= x["nifty"]) & (x["c"] > x["vwap"])
        agreement = (x["week"] > 0) & (x["month"] > 0)
        return {
            SETUPS[0]: trend & (x["c"] > x["opening"]) & (x["prev"] <= x["opening"]) & (x["rv"] >= 1.5),
            SETUPS[1]: trend & (x["bar"] >= 6) & (x["c"] > x["high4"]) & (x["rv"] >= 1.3),
            SETUPS[3]: trend & (x["prev"] <= x["prior_high"]) & (x["c"] > x["prior_high"]) &
                       (x["rv"] >= 1.15) & (x["day"] > 0) & (x["week"] > 0),
            SETUPS[4]: trend & agreement & (x["bar"] >= 8) & (x["rv"] >= 1.05) &
                       (x["prev_low"] <= x["prev_vwap"]*1.002) & (x["prev"] >= x["prev_vwap"]) &
                       (x["c"] > x["prev_high"]) & (x["c"] < x["vwap"]*1.01),
        }
    if mode == "range":
        return {
            SETUPS[2]: (x["prev"] < x["prev_vwap"]) & (x["c"] >= x["vwap"]) & (x["rv"] >= 1.1),
            SETUPS[5]: (x["prev_low"] < x["prior_low"]) & (x["prev"] <= x["prior_low"]) &
                       (x["c"] > x["prior_low"]) & (x["c"] < x["vwap"]) & (x["rv"] >= 1.25) &
                       (x["c"] > x["op"]) & (x["month"] > 0),
        }
    return {}


def decision(day, bar):
    return datetime.combine(day, time(9, 15), IST) + timedelta(minutes=5*bar)


def scan(day, symbols, bars, idx, hist, sectors, capital, events=(), end=64, news=None):
    """Scan *all* previous EQ names. No full-day completeness filter, even for exits."""
    if (hist["through"] >= day or not 4 <= end <= 64 or len(bars) < end
            or len(idx) < end or not len(symbols) or capital <= 0):
        raise ValueError("Bad decision cutoff")
    names = hist["names"]
    pos = pd.Index(symbols).get_indexer(names)
    # Column membership depends only on the prior EQ file. Missing quotes stay missing.
    b = bars[:end, pos, :].copy()
    b[:, pos < 0] = 0
    o, hi, lo, cl, vol, count, _ = [b[:, :, j] for j in range(7)]
    full = np.logical_and.accumulate(count == 5, axis=0)
    value = cl * vol
    vwap = ((hi + lo + cl) * vol).cumsum(axis=0) / (3 * np.maximum(vol.cumsum(axis=0), 1))
    step = hist["tick"]
    d1, w1, m1 = hist["stock"]
    market = hist["market"]
    group = np.array([sectors.get(name, "UNCLASSIFIED") for name in names])
    groups, gid = np.unique(group, return_inverse=True)
    by_name = {str(k): j for j, k in enumerate(names)}
    securities = {}
    signals, log = [], []
    eligible = hist["valid"] & (np.abs(o[0]/hist["prev"]-1) <= .12)
    for t in range(4, end+1):
        if not np.all(idx[:t, :2, 5] == 5):
            raise ValueError("Incomplete benchmark prefix")
        k = t-1
        c, prev = cl[k], cl[k-1]
        known = (count[k] == 5) & (o[0] > 0) & hist["equity"] & (vol[k] > 0)
        liquid = known & eligible & full[k]
        chg = c / np.maximum(1, o[0]) - 1
        adv = (c > o[0]) & known
        total = int(known.sum())
        breadth = float(adv.sum())/max(total, 1)
        demand = float(value[k, adv].sum()) / max(1, int(value[k, known].sum()))
        n, wide = idx[k, :2, 3]/idx[0, :2, 0]-1
        span = (idx[k, 0, 1]-idx[k, 0, 2])/idx[k, 0, 0]
        mode = market_mode(round(float(n), 8), wide, idx[k, 0, 3] > idx[k-2, 0, 3],
                           breadth, demand, market, span)
        if total < max(20, int(.12 * len(names))):
            mode = "incomplete"
        now = decision(day, t)
        blocked = {s for at, s in events if at <= now < at + timedelta(minutes=60)}
        stats, company = {}, {}
        if news is not None:
            stats, company, pause = news.context(now)
            if not stats["available"]:
                mode = "news-missing"
            if "*" in pause:
                mode = "news-risk"
            blocked.update(pause-{"*"})
        if "*" in blocked:
            mode = "event"
        log.append(dict(time=now.strftime("%H:%M"), mode=mode, news=stats,
                        covered=total, liquid=int(liquid.sum()),
                        nifty=round(float(n), 6), nifty500=round(float(wide), 6),
                        breadth=round(breadth, 5), up_turnover=round(demand, 5)))
        if mode not in ("trend", "range"):
            continue
        # Leave the candidate out of sector evidence. Unknown sectors use broad peers.
        group_n = np.bincount(gid, weights=known, minlength=len(groups))[gid] - known
        group_r = np.bincount(gid, weights=chg*known, minlength=len(groups))[gid] - chg*known
        broad = (chg[known].sum()-chg*known) / max(total-1, 1)
        peers = np.where((group_n >= 3) & (group != "UNCLASSIFIED"),
                         group_r / np.maximum(1, group_n), broad)
        rv = vol[k] / np.maximum(1, vol[max(0,k-6):k].mean(axis=0))
        width = np.maximum(c*.005, (hi[max(0,t-6):t]-lo[max(0,t-6):t]).mean(axis=0))
        ok = (liquid & (value[k] >= 100_000_000) & (np.abs(chg) <= .07)
              & (hi[k]-lo[k] <= o[k]*.025) & (width <= c*.015)
              & (c >= 3000) & (c <= capital * .40))
        for key in blocked:
            if key in by_name:
                ok[by_name[key]] = False
        x = dict(op=o[k], c=c, prev=prev, prev_low=lo[k-1], prev_high=hi[k-1],
                 vwap=vwap[k], prev_vwap=vwap[k-1], high4=hi[max(0,k-4):k].max(axis=0),
                 opening=hi[:3].max(axis=0), prior_high=hist["high"], prior_low=hist["low"],
                 day=d1, week=w1, month=m1, rel=chg-n, group=peers, nifty=n, rv=rv, bar=t)
        masks = pattern_masks(mode, x)
        for setup, mask in masks.items():
            hits = np.flatnonzero(ok & mask)
            ok[hits] = False
            for j in hits:
                name, tick = str(names[j]), int(step[j])
                securities[name] = Security(name, str(group[j]), tick)
                score = (min(4, rv[j]) + 100*(chg[j]-n) + 25*peers[j] +
                         10*d1[j] + 5*w1[j] + 2*m1[j])
                idea = Idea(name, setup, round(float(score), 6), int(c[j]),
                            ceil_tick(int(np.ceil(width[j])), tick))
                vals = (d1[j], w1[j], m1[j], *market, n, wide, breadth, demand,
                        chg[j]-n, peers[j], rv[j], c[j]/vwap[k,j]-1, width[j]/c[j], t,
                        o[0,j]/hist["prev"][j]-1, np.log1p(hist["med"][j]), score,
                        *(int(setup == s) for s in SETUPS), stats.get("market_count", 0),
                        stats.get("market_tone", 0), *company.get(name, (0, 0)))
                signals.append(Pick(t, idea, tuple(map(float, vals))))
    return signals, securities, log
