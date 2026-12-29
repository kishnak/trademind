"""Optional historical input for the read-only scanner. No credentials or orders."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from time import sleep

from intraday.market import IST

from intraday.broad.gdelt import fetch


def collect(job):
    stamp, out = job
    dest = out / f"{stamp}.json"
    if dest.exists():
        return stamp, len(json.loads(dest.read_text())["items"])
    batch = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    # Proxy availability for research only. Actual feed and network delays are unknown.
    usable = (batch+timedelta(minutes=30)).astimezone(IST)
    for retry in range(3):
        try:
            items = fetch(stamp)
            tmp = dest.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(batch=stamp, available=usable.isoformat(), items=items)))
            tmp.replace(dest)
            return stamp, len(items)
        except Exception as exc:
            error = type(exc).__name__
            sleep(1+retry)
    return stamp, error


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--workers", type=int, choices=range(1, 7), default=2)
    p.add_argument("--sessions", type=int, default=100)
    p.add_argument("--until", type=date.fromisoformat, required=True)
    args = p.parse_args()
    days = sorted(date.fromisoformat(p.stem) for p in args.cache.glob("????-??-??.npz"))
    days = [d for d in days if d <= args.until][-(60+args.sessions):]
    if args.sessions < 1 or len(days) != 60 + args.sessions:
        raise ValueError("Supply 60 prior days and the full test window")
    args.out.mkdir(parents=True, exist_ok=True)
    jobs = [(f"{d:%Y%m%d}{hour:02}3000", args.out) for d in reversed(days) for hour in range(3, 9)]
    failed = 0
    with ThreadPoolExecutor(args.workers) as pool:
        for stamp, count in pool.map(collect, jobs):
            print(stamp, count, flush=True)
            failed += not isinstance(count, int)
    if failed:
        raise SystemExit(f"{failed} missing batches. Rerun to retry them.")


if __name__ == "__main__":
    main()
