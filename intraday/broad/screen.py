"""Read-only full NSE EQ screens, either at a historical timestamp or on Upstox."""
from datetime import datetime, timedelta
import gzip
import json
import time
from urllib import request
from urllib.parse import urlencode

import numpy as np

from ..book import Unsafe
from ..market import BENCH, IST, OPEN, paise
from ..upstox import APIClient, NoRedirect, MIS
from .data import read_day
from .model import WINDOW, RollingModel, ranked
from .samples import batches, dates
from .signals import History, decision, industries, load_events, scan
from .news import NewsDay
from .gdelt import record_due

WIDE_KEY = "NSE_INDEX|Nifty 500"
BOD = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
SUSPENDED = "https://assets.upstox.com/market-quote/instruments/exchange/suspended-instrument.json.gz"


def fit_screen(files, target, sectors, events, capital, workers, news_dir=None):
    if not files or len(files) < 22 + WINDOW or files[-1].stem >= str(target):
        raise ValueError("Need 82 completed sessions before the scan")
    files = files[-(22+WINDOW):]
    history = History()
    for path in files:
        day, _, _, idx, eq, daily = read_day(path)
        history.observe(day, eq, daily, idx[-1, 0, 3])
    hist = history.before(target)
    model = RollingModel()
    for path, info, picks, stocks, labels in batches(files, sectors, events, capital, workers, news_dir):
        model.observe(datetime.fromisoformat(info["date"]).date(), picks, labels)
    fit = model.fit_before(target)
    return model, hist, fit


def snapshot(day, symbols, bars, idx, hist, sectors, capital, events, end, model, news=None):
    picks, _, log = scan(day, symbols, bars, idx, hist, sectors, capital, events, end, news)
    current = [p for p in picks if p.bar == end]
    predictions = model.predict(day, current)
    guesses = dict(zip(current, predictions, strict=True))
    ordered = ranked(current, predictions, model.eligible, "ml")
    approved = set(ranked(current, predictions, model.eligible, "approved"))
    return dict(date=str(day), as_of=log[-1], prior_nifty_returns_1_5_21=hist["market"].tolist(),
                prior_eq=len(hist["names"]), mode="scan-only", actions_enabled=False,
                signals=len(current), approvals=len(approved),
                headlines=news.latest(decision(day, end)) if news is not None else [],
                unscored=sum(y is None for y in predictions), ranked=[
                    dict(symbol=p.idea.key, setup=p.idea.setup, net_bp=round(guesses[p], 3),
                         returns_1_5_21=list(p.features[:3]), qualified=p in approved,
                         company_story_count=int(p.features[-2]), company_tone=p.features[-1],
                         setup_eligible=p.idea.setup in model.eligible,
                         predicted_net_positive=guesses[p] > 0)
                    for p in ordered])


def archived(opts):
    day = opts.day
    files = dates(opts.cache, day)
    if files[-1].stem != str(day):
        raise ValueError("No aligned archive for requested session")
    sectors, events = industries(opts.sectors), load_events(opts.events)
    model, hist, fit = fit_screen(files[:-1], day, sectors, events, opts.capital, opts.workers, opts.news_dir)
    d, names, bars, idx, _, _ = read_day(files[-1])
    at = datetime.strptime(opts.at, "%H:%M")
    minutes = at.hour*60 + at.minute - 555
    if minutes % 5 or not 20 <= minutes <= 320:
        raise ValueError("Use a five-minute boundary from 09:35 to 14:35 IST")
    news = NewsDay(opts.news_dir, day, hist["names"], sectors=sectors, through=decision(day, minutes//5)) if opts.news_dir else None
    return dict(training=fit, **snapshot(d, names, bars, idx, hist, sectors, opts.capital,
                                         events, minutes//5, model, news))


def master_rows(url):
    with request.build_opener(NoRedirect()).open(url, timeout=15) as r:
        rows = json.loads(gzip.decompress(r.read()))
    if not isinstance(rows, list):
        raise Unsafe("Invalid instrument file")
    return rows


def equities(bod, mis, suspended):
    blocked = {r["instrument_key"] for r in suspended}
    eligible = {r["instrument_key"] for r in mis if r.get("segment") == "NSE_EQ"
                and r.get("instrument_type") == "EQ" and r.get("lot_size") == 1}
    by_key = {}
    for r in bod:
        key = r["instrument_key"]
        if (r.get("segment") != "NSE_EQ" or r.get("instrument_type") != "EQ"
                or not key.startswith("NSE_EQ|INE") or key in blocked or r.get("lot_size") != 1):
            continue
        symbol = r["trading_symbol"]
        tick = int(r["tick_size"])
        if key in by_key or tick not in (1, 5, 10, 50, 100, 500) or tick != r["tick_size"]:
            raise Unsafe("Check instrument file")
        by_key[key] = (symbol, tick, key in eligible)
    if len({r[0] for r in by_key.values()}) != len(by_key):
        raise Unsafe("Ambiguous symbol mapping")
    return by_key


def closed_minute(api, keys, at):
    """Previous I1 bars only. Bound each URL and validate exact minute start in IST."""
    if api.trading:
        raise Unsafe("An analytics client is required")
    result = {}
    for start in range(0, len(keys), 250):
        batch = keys[start:start+250]
        query = urlencode(dict(interval="I1", instrument_key=",".join(batch)))
        rows = api.get("/v3/market-quote/ohlc?" + query)
        for obj in rows.values():
            key = obj["instrument_token"]
            bar = obj.get("prev_ohlc")
            if not bar or bar.get("ts") != int(at.timestamp())*1000:
                continue
            if key not in batch or key in result:
                raise Unsafe("Mismatched or repeated market instrument")
            o, h, lo, c = [paise(bar[f]) for f in ("open", "high", "low", "close")]
            volume = bar.get("volume")
            if volume is None and key in (BENCH, WIDE_KEY):
                volume = 0
            if (not 0 < lo <= min(o, c) <= max(o, c) <= h or volume is None
                    or int(volume) != volume or volume < 0):
                continue
            result[key] = (o, h, lo, c, int(volume))
        time.sleep(.08)
    if BENCH not in result or WIDE_KEY not in result:
        raise Unsafe("Missing current benchmark")
    return result


def aggregate(block):
    if len(block) != 5:
        raise ValueError("Expected five minute rows")
    present = block[:, :, 0] > 0
    # Match the archive aggregation for sparse bars. Entries still need all five.
    col = np.arange(block.shape[1])
    first = block[present.argmax(axis=0), col, 0]
    last = block[4-present[::-1].argmax(axis=0), col, 3]
    low = np.where(present, block[:, :, 2], np.inf).min(axis=0)
    return np.stack((first, block[:, :, 1].max(axis=0), np.where(present.any(axis=0), low, 0),
                     last, block[:, :, 4].sum(axis=0), present.sum(axis=0),
                     present[0]), axis=1).astype(np.int64)


def watch(opts, token):
    """Start before the open. Emits JSON only. A restart with a missing prefix must stop."""
    from ..runner import HALT
    day = datetime.now(IST).date()
    if day.weekday() >= 5 or HALT.exists():
        raise Unsafe("Non-regular day or local stop")
    start = datetime.combine(day, OPEN, IST)
    if datetime.now(IST) >= start + timedelta(minutes=1):
        raise Unsafe("Start before the open to collect the full prefix")
    api = APIClient(token)
    files = dates(opts.cache, day-timedelta(days=1))
    if files[-1].stem != str(opts.previous_session):
        raise Unsafe("Previous session does not match cache")
    sectors = industries(opts.sectors)
    model, hist, training = fit_screen(files, day, sectors, load_events(opts.events),
                                      opts.capital, opts.workers, opts.news_dir)
    instruments = equities(master_rows(BOD), master_rows(MIS), master_rows(SUSPENDED))
    if len(instruments) < 1000 or not any(r[2] for r in instruments.values()):
        raise Unsafe("Incomplete equity master or missing MIS file")
    keys = [BENCH, WIDE_KEY, *instruments]
    symbols = np.array([r[0] for r in instruments.values()])
    symmap = {r[0]: r for r in instruments.values()}
    for j, symbol in enumerate(hist["names"]):
        if symbol not in symmap or not symmap[symbol][2]:
            hist["valid"][j] = False
        else:
            hist["tick"][j] = symmap[symbol][1]
    print(json.dumps(dict(training=training, universe=len(instruments), mode="scan-only")), flush=True)
    data = np.zeros((64, len(keys), 7), dtype=np.int64)
    mins = np.zeros((5, len(keys), 5), dtype=np.int64)
    for m in range(320):
        at = start + timedelta(minutes=m)
        due = at + timedelta(seconds=64)
        while (left := (due-datetime.now(IST)).total_seconds()) > 0:
            if HALT.exists():
                return
            time.sleep(min(2, left))
        if HALT.exists() or datetime.now(IST) > due + timedelta(seconds=20) or not api.normal():
            raise Unsafe("Stop, stale interval or market not open")
        replies = closed_minute(api, keys, at)
        if HALT.exists() or datetime.now(IST) >= due + timedelta(seconds=50):
            raise Unsafe("Stopped or stale snapshot")
        mins[m%5] = [replies.get(key, (0,)*5) for key in keys]
        # Refresh shortly after each hourly boundary. A missing batch pauses new ideas.
        if opts.news_dir and m >= 15 and (m-15) % 60 in (0, 5, 10):
            try:
                record_due(opts.news_dir, datetime.now(IST))
            except Exception:
                print(json.dumps(dict(warning="News unavailable", actions_enabled=False)), flush=True)
        if m%5 != 4:
            continue
        bucket = m//5
        data[bucket] = aggregate(mins)
        if bucket >= 3:
            news = (NewsDay(opts.news_dir, day, hist["names"], sectors=sectors, through=decision(day, bucket+1),
                            live=True) if opts.news_dir else None)
            out = snapshot(day, symbols, data[:, 2:], data[:, :2], hist, sectors,
                           opts.capital, load_events(opts.events), bucket+1, model, news)
            print(json.dumps(out, allow_nan=False), flush=True)
