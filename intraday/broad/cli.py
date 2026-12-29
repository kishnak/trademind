"""Broad commands never expose live order arguments or credentials."""
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from functools import partial
import json
from pathlib import Path

from ..market import paise

NAMES = ("nse-prepare", "nse-backtest", "nse-scan", "nse-watch")


def add(sub):
    for cmd in NAMES:
        p = sub.add_parser(cmd)
        p.add_argument("--cache", type=Path, required=True)
        p.add_argument("--workers", type=int, choices=range(1, 9), default=1)
        if cmd == "nse-prepare":
            p.add_argument("--root", type=Path, required=True)
            p.add_argument("--delivery-dir", type=Path, help="OLO Day_Delivery/NSE directory")
            p.add_argument("--start", type=date.fromisoformat)
            p.add_argument("--end", type=date.fromisoformat)
            continue
        p.add_argument("--capital", type=paise, default=300000)
        p.add_argument("--sectors", type=Path)
        p.add_argument("--events", type=Path)
        news = p.add_mutually_exclusive_group()
        news.add_argument("--news-dir", type=Path, default=Path("local/gdelt"),
                          help="GDELT hourly sample cache, default local/gdelt")
        news.add_argument("--price-only", action="store_const", const=None, dest="news_dir",
                          help="Diagnostic control without automatic news features or pauses")
        if cmd == "nse-watch":
            p.add_argument("--previous-session", type=date.fromisoformat, required=True)
        elif cmd == "nse-scan":
            p.add_argument("--day", type=date.fromisoformat, required=True)
            p.add_argument("--at", required=True)
        else:
            p.add_argument("--sessions", type=int, default=100)
            p.add_argument("--until", type=date.fromisoformat)
            p.add_argument("--out", type=Path, required=True)


def run(opts):
    if opts.command == "nse-prepare":
        from .data import build_one, sources
        source = sources(opts.root, opts.delivery_dir, opts.start, opts.end)
        if any((opts.cache / f"{d}.npz").exists() for d in source):
            raise FileExistsError("Use a new cache or a non-overlapping range of dates")
        build = partial(build_one, opts.root, opts.cache, delivery_dir=opts.delivery_dir)
        with ProcessPoolExecutor(max_workers=opts.workers) as pool:
            rows = list(pool.map(build, source))
        print(f"Prepared {len(rows)} sessions from {rows[0][0]} to {rows[-1][0]}")
        return
    if opts.capital <= 0:
        raise ValueError("Positive starting cash required")
    if opts.command == "nse-scan":
        from .screen import archived
        print(json.dumps(archived(opts), allow_nan=False, indent=2))
        return
    if opts.command == "nse-watch":
        from ..runner import credential
        from .screen import watch
        return watch(opts, credential("UPSTOX_ANALYTICS_TOKEN"))
    from .audit import backtest
    if opts.out.exists():
        raise FileExistsError(opts.out)
    data = backtest(opts.cache, opts.capital, opts.sessions, opts.workers,
                    opts.sectors, opts.events, opts.until, opts.news_dir)
    with opts.out.open("x") as f:
        json.dump(data, f, indent=2, allow_nan=False, sort_keys=True)
    print(json.dumps({k: data[k] for k in ("version", "first", "last", "sessions", "news", "signals",
                                           "model", "live_eligible")}, indent=2))
    for key, arm in data["arms"].items():
        print(f"{key}: {arm['trades']} trades, INR {arm['net']} net")
