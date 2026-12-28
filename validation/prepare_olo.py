"""Convert the OLO minute archives into a strictly aligned five-minute tape."""
import argparse
from collections import defaultdict
import csv
from datetime import date, datetime, timedelta
from io import TextIOWrapper
from itertools import chain
from pathlib import Path
from zipfile import ZipFile

from intraday.market import BENCH, IST, OPEN, Bar, paise, save_csv

SYMBOLS = {
    "TCS.NSE": "NSE_EQ|INE467B01029",
    "INFY.NSE": "NSE_EQ|INE009A01021",
    "HDFCBANK.NSE": "NSE_EQ|INE040A01034",
    "SBIN.NSE": "NSE_EQ|INE062A01020",
    "RELIANCE.NSE": "NSE_EQ|INE002A01018",
    "NIFTY 50.NSE_IDX": BENCH,
}


def minute_rows(archive):
    with ZipFile(archive) as z:
        files = [x for x in z.infolist() if x.filename.lower().endswith(".csv")]
        if len(files) != 1 or files[0].file_size > 68_000_000:
            raise ValueError("Expected one bounded CSV")
        with z.open(files[0]) as data, TextIOWrapper(data, encoding="utf-8-sig") as stream:
            for row in csv.reader(stream):
                if row and row[0] in SYMBOLS:
                    yield row


def convert(day, rows):
    """Require 350 distinct minute closes per instrument, including the 15:00 bar."""
    origin = datetime.combine(day, OPEN, IST)
    expected = day.strftime("%d/%m/%Y")
    values = defaultdict(dict)
    for row in rows:
        ticker, stamp, clock, op, hi, lo, cl, volume, _ = row
        if ticker not in SYMBOLS or not "09:15:00" <= clock < "15:05:00":
            continue
        hour, minute, second = map(int, clock.split(":"))
        n = hour*60 + minute - 555
        if stamp != expected or second != 59 or not 0 <= minute < 60 or n in values[ticker]:
            raise ValueError(f"Date, timestamp or duplicate at {ticker} {stamp} {clock}")
        prices = tuple(map(paise, (op, hi, lo, cl)))
        o, h, low, c = prices
        if not 0 < low <= min(o, c) <= max(o, c) <= h or int(volume) < 0:
            raise ValueError(f"Invalid OHLCV at {ticker} {clock}")
        values[ticker][n] = (*prices, int(volume))

    result = []
    for ticker, key in SYMBOLS.items():
        series = values[ticker]
        if set(series) != set(range(350)):
            raise ValueError(f"{ticker} has {len(series)} valid minutes instead of 350")
        for start in range(0, 350, 5):
            block = [series[m] for m in range(start, start+5)]
            result.append(Bar(origin + timedelta(minutes=start), key, block[0][0],
                              max(x[1] for x in block), min(x[2] for x in block),
                              block[-1][3], sum(x[4] for x in block)))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("minute", type=Path, help="Directory containing NSE and NSE_IDX daily ZIPs")
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    bars = []
    archives = {p.name for folder in ("NSE", "NSE_IDX") for p in (args.minute/folder).glob("*.zip")}
    for name in sorted(archives):
        day = datetime.strptime(name, "%d%m%Y.zip").date()
        if not args.start <= day <= args.end:
            continue
        try:
            streams = [minute_rows(args.minute/folder/name) for folder in ("NSE", "NSE_IDX")]
            bars.extend(convert(day, chain.from_iterable(streams)))
        except (FileNotFoundError, ValueError) as exc:
            print(f"Excluded {day} — {exc}")
    if not bars:
        raise SystemExit("No complete sessions")
    save_csv(args.out, bars)
    print(f"Wrote {len(bars)//420} complete sessions to {args.out}")


if __name__ == "__main__":
    main()
