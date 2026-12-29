"""TradeMind intraday commands. Default actions never send an order."""
import argparse
from collections import defaultdict
from datetime import date
import json
import os
from pathlib import Path
import sys

from .book import Book, Journal, Unsafe
from .broad import cli as broad_cli
from .market import Instrument, paise, read_csv, save_csv, universe
from .research import demo, walk_forward
from .runner import HOME, credential, read_book, request_halt, run
from .upstox import APIClient


def parser():
    p = argparse.ArgumentParser(prog="python -m intraday")
    sub = p.add_subparsers(dest="command", required=True)
    broad_cli.add(sub)
    for name in ("demo", "download", "backtest", "paper", "init-live", "live", "halt", "sandbox", "status"):
        a = sub.add_parser(name)
        if name in ("demo", "backtest", "paper", "live", "init-live"):
            a.add_argument("--capital", type=paise, default=300000, required=name in ("live", "init-live"),
                           help="Initial allocation in rupees")
        if name in ("download", "backtest", "paper", "live"):
            a.add_argument("--universe", type=Path, required=True)
        if name in ("download", "demo"):
            a.add_argument("--out", type=Path, required=name == "download")
        if name == "download":
            a.add_argument("--start", type=date.fromisoformat, required=True)
            a.add_argument("--end", type=date.fromisoformat, required=True)
        if name == "backtest":
            a.add_argument("--candles", type=Path, required=True)
        if name in ("backtest", "paper", "live"):
            a.add_argument("--report", type=Path)
        if name == "status":
            a.add_argument("--mode", choices=["live", "paper"], required=True)
        if name == "live":
            a.add_argument("--exit-only", action="store_true")
    return p


def sandbox():
    """One API smoke test on the SDK sandbox only. Never import a live token here."""
    token = credential("UPSTOX_SANDBOX_ACCESS_TOKEN")
    import upstox_client as sdk
    cfg = sdk.Configuration(sandbox=True)
    cfg.access_token = token
    order = sdk.PlaceOrderV3Request(quantity=1, product="I", validity="IOC", price=100.0,
                                    tag="tmSandbox", instrument_token="NSE_EQ|INE467B01029",
                                    order_type="LIMIT", transaction_type="BUY",
                                    disclosed_quantity=0, trigger_price=0, is_amo=False, slice=False)
    result = sdk.OrderApiV3(sdk.ApiClient(cfg)).place_order(order)
    if result.status != "success":
        raise Unsafe("Sandbox request failed")
    print("Sandbox acknowledgement received. No proof of a fill.")


def main():
    os.umask(0o077)
    args = parser().parse_args()
    cmd = args.command
    if cmd in broad_cli.NAMES:
        return broad_cli.run(args)
    if cmd == "status":
        print(json.dumps(read_book(HOME / f"{args.mode}.sqlite").summary(), indent=2))
        return
    if cmd == "halt":
        return request_halt()
    if cmd == "sandbox":
        return sandbox()
    if cmd == "init-live":
        initial = Book.create("live", credential("TM_ACCOUNT"), args.capital)
        with Journal(HOME / "live.sqlite", initial, initialize=True):
            print("Empty journal initialized. Trading remains disarmed.")
        return
    if cmd == "demo":
        stocks = {}
        for n in range(1, 4):
            k = f"NSE_EQ|INE000A0111{n}"
            stocks[k] = Instrument(k, f"Demo{n}", 5)
        tape = defaultdict(dict)
        data = demo(stocks)
        for b in data:
            tape[b.start][b.key] = b
        if args.out:
            save_csv(args.out, data)
        print("SYNTHETIC REGRESSION EXAMPLE — no evidence of returns")
    else:
        stocks = universe(args.universe)
        if cmd == "download":
            api = APIClient(credential("UPSTOX_ANALYTICS_TOKEN"))
            bars = list(api.history(stocks, args.start, args.end))
            if not bars:
                raise Unsafe("No candles returned")
            save_csv(args.out, bars)
            print(f"Wrote {len(bars)} rows")
            return
        if cmd in ("paper", "live"):
            return run(args, stocks)
        tape = read_csv(args.candles, stocks)
    result = walk_forward(tape, stocks, args.capital)
    if getattr(args, "report", None):
        with args.report.open("x") as out:
            json.dump(result, out, indent=2, allow_nan=False)
    print(json.dumps({k: v for k, v in result.items() if k not in ("universe", "daily")}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        error = str(exc) if isinstance(exc, (Unsafe, FileNotFoundError, FileExistsError)) else type(exc).__name__
        print("STOP:", error, file=sys.stderr)
        if "live" in sys.argv:
            print("Check positions, orders and protections in Upstox immediately.", file=sys.stderr)
        sys.exit(2)
