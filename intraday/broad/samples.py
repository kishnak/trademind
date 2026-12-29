"""Separate candidate selection from forward labels and portfolio performance."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np

from .data import read_day
from .news import NewsDay
from .replay import Tape, label_bps
from .signals import History, scan


def inputs(files):
    state = History()
    for j, p in enumerate(files):
        with np.load(p, allow_pickle=False) as f:
            d = date.fromisoformat(str(f["date"]))
            if d != date.fromisoformat(p.stem) or d.weekday() >= 5:
                raise ValueError("Invalid session date")
            if j >= 22:
                yield p, state.before(d)
            # Observe only after the day has been handed off with immutable prior evidence.
            state.observe(d, f["eq"], f["daily"], f["idx"][-1, 0, 3])


def sample(args):
    path, hist, sectors, events, capital, news_dir = args
    day, symbols, bars, idx, _, _ = read_day(path)
    news = NewsDay(news_dir, day, hist["names"], sectors=sectors) if news_dir else None
    if news is not None and not news.batches:
        raise ValueError(f"No headline batches for {day}. Check --news-dir or use --price-only")
    picks, stocks, log = scan(day, symbols, bars, idx, hist, sectors, capital, events, news=news)
    tape = Tape(day, symbols, bars, stocks)
    labels = [label_bps(tape, pick, capital) for pick in picks]
    info = dict(news=news.summary if news is not None else {}, date=str(day),
                through=str(hist["through"]), universe=len(hist["names"]),
                avg_covered=round(sum(z["covered"] for z in log)/len(log), 2),
                avg_liquid=round(sum(z["liquid"] for z in log)/len(log), 2),
                equities=int(hist["equity"].sum()), liquid_history=int(hist["valid"].sum()),
                market_returns=hist["market"].tolist(), regimes=dict(Counter(z["mode"] for z in log)),
                signals=len(picks), symbols=len(stocks), labelled=sum(y is not None for y in labels),
                avg_breadth=round(sum(z["breadth"] for z in log)/len(log), 5),
                avg_up_turnover=round(sum(z["up_turnover"] for z in log)/len(log), 5))
    return path, info, picks, stocks, labels


def batches(files, sectors, events, capital, workers, news_dir=None):
    args = ((p, hist, sectors, events, capital, news_dir) for p, hist in inputs(files))
    if workers == 1:
        yield from map(sample, args)
    else:
        # map yields in chronological order even if a later day finishes first.
        with ProcessPoolExecutor(max_workers=workers) as pool:
            yield from pool.map(sample, args)


def dates(cache, until=None):
    files = sorted(Path(cache).glob("????-??-??.npz"))
    if until:
        files = [p for p in files if date.fromisoformat(p.stem) <= until]
    if len(files) < 23:
        raise ValueError("Supply full historical sessions including 22 prior closes")
    return files
