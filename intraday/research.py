"""Replay and train on completed sessions, never on the decision bar's future."""
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, time, timedelta
import json
from math import sqrt, isfinite
from pathlib import Path
from statistics import fmean, stdev

from .book import Book, Unsafe
from .engine import Engine, Paper
from .market import BAR, BENCH, FLAT, OPEN, Bar, Quote, rupees
from .strategy import VERSION, rank


def fingerprint(stocks):
    return [asdict(stocks[k]) for k in sorted(stocks)]


def estimate(samples):
    """Mean daily net bps per setup. A conservative screen, not a win probability."""
    model = {}
    for setup, days in samples.items():
        if len(days) < 20:
            continue
        score = fmean(days) - 2 * stdev(days) / sqrt(len(days))
        if score > 0:
            model[setup] = dict(days=len(days), score_bps=score)
    return model


def select(ideas, model):
    if model is None:  # explicitly exploratory run only
        return ideas
    eligible = (i for i in ideas if i.setup in model)
    return sorted(eligible, key=lambda i: (-model[i.setup]["score_bps"], -i.strength, i.key))


class ReplayLog:
    def __init__(self, capital):
        self.book = Book.create("replay", "simulation", capital)
        self.events = []

    def save(self, name, details=None):
        if name in ("skip", "halt", "session", "ranked scan"):
            self.events.append((name, details or self.book.summary()))


def _prices(stocks, row, at):
    # Quoted ask at the next open plus a tick, bid minus a tick. No future volume.
    return {k: Quote(at, row[k].open - s.tick, row[k].open + s.tick, 10**8)
            for k, s in stocks.items()}


def _intrabar(engine, row, now, quotes):
    # Stop first when the same candle spans both prices. Never exit at a better
    # target than requested. Single-bar OHLC cannot model the real order queue.
    for t in engine.book.trades:
        if t.qty:
            b = row[t.key]
            if b.low <= t.stop:
                px = min(t.stop, b.open)
            elif b.high >= t.target:
                px = t.target
            else:
                px = max(1, b.close - t.tick)
            quotes[t.key] = Quote(now, px, px + t.tick, 10**8)
    engine.cycle(now, quotes)


def session(engine, rows, stocks, model):
    history = defaultdict(list)
    expected = set(stocks) | {BENCH}
    first = next(iter(rows))
    now = datetime.combine(first.date(), OPEN, first.tzinfo)
    while now.time() <= FLAT:
        row = rows.get(now)
        if not row or set(row) != expected:
            raise ValueError(f"Missing aligned candle at {now.isoformat()}")
        quotes = _prices(stocks, row, now)
        engine.cycle(now, quotes)
        _, ideas = rank(history, stocks, now)
        if ideas:
            engine.enter(now, stocks, quotes, select(ideas, model), now)
        if engine.book.positions:
            _intrabar(engine, row, now + timedelta(seconds=1), quotes)
        for k, b in row.items():
            history[k].append(b)
        now += BAR
    if engine.book.positions or any(t.working for t in engine.book.trades):
        raise Unsafe("Replay not flat")
    return [t for t in engine.book.trades if t.orders and t.orders[0].filled]


def report(log, trades):
    profits = [t.flow for t in trades]
    gains = sum(p for p in profits if p > 0)
    losses = -sum(p for p in profits if p < 0)
    if sum(profits) != log.book.cash - log.book.capital:
        raise Unsafe("Cash and fills do not reconcile")
    return dict(initial=rupees(log.book.capital), final=rupees(log.book.cash),
                trades=len(profits), net=rupees(sum(profits)),
                winning_trades=sum(p > 0 for p in profits),
                net_per_trade=rupees(fmean(profits)) if profits else None,
                profit_factor=round(gains / losses, 3) if losses else None,
                max_drawdown_pct=log.book.summary()["max_drawdown_pct"],
                drawdown_lock=log.book.drawdown_lock)


def walk_forward(tape, stocks, capital):
    sessions = defaultdict(dict)
    for at, row in sorted(tape.items()):
        sessions[at.date()][at] = row
    samples = defaultdict(list)
    exploratory, forward = ReplayLog(capital), ReplayLog(capital)
    raw, checked = [], []
    decisions = []
    for day, rows in sessions.items():
        model = estimate(samples)
        # Freeze the prior days' model before computing either outcome today.
        test = session(Engine(forward, Paper(forward.book)), rows, stocks, model)
        baseline = session(Engine(exploratory, Paper(exploratory.book)), rows, stocks, None)
        raw.extend(baseline)
        checked.extend(test)
        decisions.append(dict(day=str(day), eligible=sorted(model), trades=len(test),
                              net=rupees(sum(t.flow for t in test))))
        within = defaultdict(list)
        for t in baseline:
            within[t.setup].append(t.flow * 10000 / t.orders[0].amount)
        for name, values in within.items():
            samples[name].append(fmean(values))
    return dict(version=VERSION, universe=fingerprint(stocks), capital_paise=capital,
                through=str(max(sessions)), sessions=len(sessions),
                exploratory=report(exploratory, raw), forward=report(forward, checked),
                forward_by_setup={name: dict(trades=len(trades), net=rupees(sum(t.flow for t in trades)))
                                  for name in samples
                                  if (trades := [t for t in checked if t.setup == name])},
                model=estimate(samples), daily=decisions)


def reviewed(path, stocks, capital, today):
    """Reject untrained, stale or look-ahead results. Reports are local, trusted inputs."""
    r = json.loads(Path(path).read_text())
    last = datetime.fromisoformat(r["through"]).date()
    test = r["forward"]
    if (r["version"] != VERSION or r["universe"] != fingerprint(stocks)
            or r["capital_paise"] != capital or not 0 < (today - last).days <= 90
            or type(r["sessions"]) is not int or r["sessions"] != len(r["daily"])
            or type(test["trades"]) is not int or r["sessions"] < 60 or test["trades"] < 30
            or not r["model"]
            or r["exploratory"]["drawdown_lock"] or test["drawdown_lock"]
            or not 0 < float(test["net"]) < float("inf")
            or not 0 <= float(test["max_drawdown_pct"]) < 6):
        raise Unsafe("Forward research gates failed. Stay in paper mode.")
    for name, s in r["model"].items():
        evidence = r["forward_by_setup"].get(name, {})
        if (name not in {"opening-breakout", "momentum", "vwap-reclaim"}
                or type(evidence.get("trades")) is not int or evidence["trades"] < 10
                or not 0 < float(evidence["net"]) < float("inf")
                or type(s["days"]) is not int or not 20 <= s["days"] <= r["sessions"]
                or type(s["score_bps"]) not in (float, int)
                or not isfinite(s["score_bps"]) or s["score_bps"] <= 0):
            raise Unsafe("Invalid model")
    return r["model"]


def demo(stocks):
    """One deliberately synthetic session for the CLI and regression tests."""
    from .market import IST
    start = datetime(2025, 1, 6, 9, 15, tzinfo=IST)
    bars = []
    for n in range(70):
        at = start + n * BAR
        ref = 2000000 + 1500 * min(n, 4)
        bars.append(Bar(at, BENCH, ref, ref+200, ref-200, ref, 0))
        for j, k in enumerate(sorted(stocks)):
            p = 10000 + 2000*j
            step = [0, 5, 10, 90, 95, 130, 230][min(n, 6)]
            close = p + step
            op = close - (60 if n == 3 else 5)
            bars.append(Bar(at, k, op, close+10, op-10, close,
                            100000 * ((2+j) if n == 3 else 1)))
    return bars
