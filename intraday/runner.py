"""IST session supervision. Slow bar downloads stay outside the order loop."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as walltime
from pathlib import Path
import hashlib
import json
import os
import signal
import sqlite3
import sys
import time

from .book import Book, Journal, Unsafe
from .engine import Engine, Paper
from .market import CUTOFF, FIRST, FLAT, IST, OPEN
from .research import reviewed, select
from .strategy import rank
from .upstox import APIClient, Live, Stream, verify_instruments

HOME = Path(__file__).resolve().parents[1] / ".runtime"
HALT = HOME / "HALT"


def credential(name):
    token = os.environ.get(name, "")
    if not token:
        raise Unsafe(f"Set {name} outside the repository")
    return token


def arm(account, day):
    if not sys.stdin.isatty() or not account:
        raise Unsafe("Live supervision needs a local interactive terminal")
    phrase = f"ARM {account} {day}"
    print("REAL MONEY. This session can buy and sell without another prompt.")
    if input(f"Type {phrase} to authorise this account for today: ") != phrase:
        raise Unsafe("Not armed")


def request_halt():
    HOME.mkdir(mode=0o700, exist_ok=True)
    HALT.touch(mode=0o600)
    print("HALT requested. Check the running process and broker until flat.", flush=True)


def proof_id(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def bind_session(journal, proof):
    book = journal.book
    if book.proof and book.proof != proof:
        raise Unsafe("Cannot switch strategy or report mid-session")
    if not book.proof:
        book.proof = proof
        journal.save("strategy", dict(day=book.day, proof=proof, capital=book.capital))


def record_paper(journal):
    b = journal.book
    if b.mode != "paper" or b.positions or any(t.working for t in b.trades):
        return
    settled = [t for t in b.trades if t.orders[0].filled]
    journal.save("paper finish", dict(day=b.day, proof=b.proof, capital=b.capital,
                                      trades=len(settled), scans=b.scans, halt=b.halt,
                                      pnl=b.cash-b.start,
                                      setups={s: sum(t.flow for t in settled if t.setup == s)
                                              for s in {t.setup for t in settled}}))


def read_book(path):
    if not path.is_file():
        raise Unsafe("Journal missing")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return Book.load(db.execute("SELECT body FROM state WHERE id=1").fetchone()[0])
    finally:
        db.close()


def paper_gate(path, proof, capital, today, model):
    book = read_book(path)
    if (book.mode != "paper" or book.halt or book.positions or book.capital != capital
            or any(t.working for t in book.trades) or book.day >= str(today)):
        raise Unsafe("Paper history unresolved or not from prior sessions")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        sessions = {}
        for kind, raw in db.execute(
                "SELECT event, body FROM events WHERE event IN ('session','paper finish') ORDER BY seq"):
            r = json.loads(raw)
            # A crash, halt, failed day or other model must not vanish from the sample.
            sessions[r["day"]] = r if kind == "paper finish" else None
        recent = list(sessions.values())[-20:]
        if (proof == "exploration" or len(recent) < 20 or not model
                or any(not x or x["proof"] != proof or x["capital"] != capital or x["halt"]
                       or any(type(x[k]) is not int for k in ("scans", "trades", "pnl"))
                       or not 55 <= x["scans"] <= 61 or not 0 <= x["trades"] <= 4
                       or any(type(v) is not int for v in x["setups"].values())
                       or sum(x["setups"].values()) != x["pnl"]
                       or x["day"] >= str(today) for x in recent)
                or sum(x["trades"] for x in recent) < 20
                or sum(x["pnl"] for x in recent) <= 0
                or any(sum(x["setups"].get(name, 0) for x in recent) <= 0 for name in model)):
            raise Unsafe("Insufficient forward paper evidence or risk lock")
    finally:
        db.close()


def connect_live(args, stocks, today):
    # Do not mix order credentials with the read-only data or sandbox credentials.
    account = credential("TM_ACCOUNT")
    api = APIClient(credential("TM_LIVE_TOKEN"), algo=os.getenv("TM_ALGO_NAME", ""), trading=True)
    if args.exit_only:
        model = {}
    else:
        if not args.report or HALT.exists():
            raise Unsafe("Live entries need a reviewed report and no operator halt")
        model = reviewed(args.report, stocks, args.capital, today)
        paper_gate(HOME / "paper.sqlite", proof_id(args.report), args.capital, today, model)
        verify_instruments(stocks)
    arm(account, today)
    return account, api, model


def run(args, stocks):
    today = datetime.now(IST).date()
    live = args.command == "live"
    proof = proof_id(args.report) if args.report else "exploration"
    if live:
        account, api, model = connect_live(args, stocks, today)
        if args.report and proof_id(args.report) != proof:
            raise Unsafe("Report changed during approval")
    else:
        api = APIClient(credential("UPSTOX_ANALYTICS_TOKEN"))
        model = reviewed(args.report, stocks, args.capital, today) if args.report else None
        account = "paper"
    initial = Book.create(args.command, account, args.capital)
    with Journal(HOME / f"{args.command}.sqlite", initial) as log:
        book = log.book
        if any(t.key not in stocks or stocks[t.key].tick != t.tick
               for t in book.trades if t.qty or t.working):
            raise Unsafe("Restore original watchlist to manage open orders")
        stream = Stream(stocks)
        broker = Live(api, account, stocks, stream, today, HALT) if live else Paper(book)
        engine = Engine(log, broker)
        if not OPEN <= datetime.now(IST).time() < walltime(15, 10) or not api.normal():
            raise Unsafe("Outside the regular NSE session. Check any existing exposure.")
        if book.day != str(today):
            book.advance(str(today))
            log.save("session")
        if live and args.exit_only:
            engine.halt("exit-only recovery")
        else:
            bind_session(log, proof)
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: request_halt())
        stream.connect(api)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                _loop(engine, api, stream, pool, stocks, model, today, proof)
        finally:
            stream.disconnect()


def _loop(engine, api, stream, pool, stocks, model, today, proof):
    book = engine.book
    future = None
    next_scan = None
    print(f"{book.mode.upper()} | {book.day} | model: {proof[:12]}", flush=True)
    while True:
        now = datetime.now(IST)
        if now.date() != today or now.time() >= walltime(15, 10):
            raise Unsafe("Session expired. Check account positions and orders manually.")
        try:
            quotes = stream.snapshot()
            stop = HALT.exists()
            if book.mode == "paper" and not api.normal():
                raise Unsafe("Market closed during paper session")
            engine.cycle(now, quotes, emergency=stop)
            if book.halt or now.time() >= FLAT:
                if book.positions or any(t.working for t in book.trades):
                    raise Unsafe("Unresolved exposure")
                record_paper(engine.journal)
                print(json.dumps(book.summary()), flush=True)
                return
            if future is not None and future.done():
                history = future.result()
                future = None
                now = datetime.now(IST)
                regime, ideas = rank(history, stocks, next_scan)
                if regime in {"missing benchmark", "missing interval", "incomplete universe"}:
                    raise Unsafe("Incomplete five-minute history")
                eligible = select(ideas, model)
                print(json.dumps(dict(at=str(next_scan), regime=regime,
                                      candidates=len(ideas), eligible=len(eligible),
                                      ledger=book.summary())), flush=True)
                current = stream.snapshot()
                if not any(q.fresh(now) for q in current.values()):
                    raise Unsafe("No fresh market depth")
                if any(k not in current or not current[k].fresh(now) for k in stocks):
                    # Keep monitoring exits, but never count a partial feed as evidence.
                    engine.journal.save("incomplete depth", dict(at=str(next_scan)))
                elif not HALT.exists():
                    engine.enter(now, stocks, current, eligible, next_scan)
            end = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
            if (future is None and FIRST <= end.time() < CUTOFF and 3 <= (now-end).seconds <= 35
                    and end != next_scan and book.last_scan < end.isoformat()):
                next_scan = end
                future = pool.submit(api.closed, stocks, end)
        except Exception as exc:
            engine.halt("broker or data failure")
            # No retry of mutations. Continue observing known orders to protect exits.
            msg = str(exc) if isinstance(exc, Unsafe) else type(exc).__name__
            print(f"ALERT: {msg}. Check broker before intervening.", file=sys.stderr, flush=True)
            if not book.trades:
                raise
        time.sleep(5)
