"""Point-in-time data preparation for the full NSE cash scan (IST)."""
from datetime import datetime, date
from tempfile import NamedTemporaryFile
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pandas as pd

NIFTY = "NIFTY 50.NSE_IDX"
WIDE = "NIFTY 500.NSE_IDX"
CLOCK = {f"{m // 60:02d}:{m % 60:02d}:59": m - 555 for m in range(555, 930)}
COLUMNS = ["Open", "High", "Low", "Close", "Volume"]


def minutes(path, day, index):
    with ZipFile(path) as z:
        info, = z.infolist()
        if info.file_size > 85_000_000 or not info.filename.lower().endswith(".csv"):
            raise ValueError("Expected one bounded CSV")
        with z.open(info) as f:
            df = pd.read_csv(f, usecols=["Ticker", "Date", "Time", *COLUMNS],
                             dtype={"Ticker": "category", "Time": "category", "Date": "category"},
                             keep_default_na=False)
    if not df.Date.eq(day.strftime("%d/%m/%Y")).all():
        raise ValueError(f"Wrong date in {path}")
    # Match only regular .NSE symbols. The previous EQ list filters the series.
    allowed = df.Ticker.isin([NIFTY, WIDE]) if index else df.Ticker.str.fullmatch(r"[^.]+\.NSE")
    valid = df.Time.isin(CLOCK)
    df = df.loc[allowed & valid].copy()
    df["m"] = df.Time.map(CLOCK).astype("int16")
    if df.duplicated(["Ticker", "m"]).any():
        raise ValueError(f"Duplicate minute in {path}")
    o, h, lo, c, v = df[COLUMNS].to_numpy(dtype=float).T
    good = ((lo > 0) & (lo <= o) & (lo <= c) & (h >= o) & (h >= c) &
            (v >= 0) & (v == np.floor(v)) & np.isfinite(o+h+lo+c+v))
    if not good.all():
        raise ValueError(f"Invalid prices in {path}")
    # The first timestamp of a five-minute bucket must be present for a quote.
    df["first"] = df.m % 5 == 0
    if not df.groupby("Ticker", observed=True).m.diff().fillna(1).gt(0).all():
        df.sort_values(["Ticker", "m"], inplace=True)
    g = df.groupby(["Ticker", df.m // 5], observed=True, sort=False)
    rows = g.agg({"Open": "first", "High": "max", "Low": "min", "Close": "last",
                  "Volume": "sum", "m": "size", "first": "max"})
    names, col = np.unique(rows.index.get_level_values(0).astype(str), return_inverse=True)
    vals = rows.to_numpy(dtype=float)
    vals[:, :4] = np.floor(vals[:, :4] * 100 + .50000001)
    out = np.zeros((75, len(names), 7), dtype=np.int64)
    out[rows.index.get_level_values(1), col] = vals.astype(np.int64)
    if index:
        out = out[:, [names.tolist().index(sym) for sym in (NIFTY, WIDE)]]
        if not np.all(out[:, :, 5] == 5):
            raise ValueError(f"Incomplete index history in {path}")
        return out
    return np.array([s[:-4] for s in names]), out


def delivery(path, day):
    df = pd.read_csv(path, skipinitialspace=True, keep_default_na=False)
    df.columns = df.columns.str.strip()
    if not df.DATE1.str.strip().eq(day.strftime("%d-%b-%Y")).all():
        raise ValueError(f"Wrong date in {path}")
    eq = df.loc[df.SERIES.str.strip().eq("EQ")].copy()
    eq.index = eq.SYMBOL.str.strip()
    if not eq.index.is_unique or len(eq) == 0:
        raise ValueError(f"Bad EQ series for {day}")
    return eq[["CLOSE_PRICE", "TURNOVER_LACS", "HIGH_PRICE", "LOW_PRICE"]].astype(float)


def daily_path(root, day, delivery_dir=None):
    if delivery_dir:
        return Path(delivery_dir) / day.strftime("delivery_%d-%b-%Y.csv")
    return Path(root) / "daily" / day.strftime("%Y%m%d.csv")


def build_one(root, cache, day, delivery_dir=None):
    """The cached daily table is for future days only. Keep it separate from today's bars."""
    root, cache = Path(root), Path(cache)
    name = day.strftime("%d%m%Y.zip")
    eq = delivery(daily_path(root, day, delivery_dir), day)
    symbols, bars = minutes(root / "NSE" / name, day, False)
    idx = minutes(root / "NSE_IDX" / name, day, True)
    cache.mkdir(exist_ok=True, parents=True)
    dest = cache / f"{day}.npz"
    # Publish a complete session atomically without overwriting an existing date.
    with NamedTemporaryFile(dir=cache) as output:
        np.savez(output, date=str(day), symbols=symbols, bars=bars, idx=idx,
                 eq=eq.index.to_numpy(dtype=str), daily=eq.to_numpy())
        output.flush()
        dest.hardlink_to(output.name)
    return str(day), len(symbols), len(eq)


def sources(root, delivery_dir=None, start=None, end=None):
    """Select weekdays in both minute folders. Daily-only holiday files are ignored."""
    root = Path(root)
    def selected(folder):
        result = set()
        for f in (root / folder).glob("????????.zip"):
            day = datetime.strptime(f.name, "%d%m%Y.zip").date()
            if day.weekday() < 5 and (not start or day >= start) and (not end or day <= end):
                result.add(day)
        return result

    days = selected("NSE")
    if (not days or days != selected("NSE_IDX") or
            any(not daily_path(root, d, delivery_dir).is_file() for d in days)):
        raise ValueError("Each date needs a matching equity ZIP, index ZIP and dated daily CSV")
    return sorted(days)


def read_day(path):
    with np.load(path, allow_pickle=False) as f:
        day = date.fromisoformat(str(f["date"]))
        if day != date.fromisoformat(Path(path).stem) or day.weekday() >= 5:
            raise ValueError("Invalid cache date")
        return day, f["symbols"], f["bars"], f["idx"], f["eq"], f["daily"]
