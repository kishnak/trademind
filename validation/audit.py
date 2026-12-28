"""Offline setup diagnostics. Uses the existing replay engine, never the broker."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from statistics import fmean

from intraday.book import fee
from intraday.engine import Engine, Paper
from intraday.market import BAR, BENCH, CUTOFF, FIRST, FLAT, paise, read_csv, universe
from intraday.research import ReplayLog, _intrabar, _prices, session, walk_forward
from intraday.strategy import VERSION, rank

SETUPS = ("opening-breakout", "momentum", "vwap-reclaim")


def scans(days, stocks):
    regimes, candidates, features = Counter(), [], {}
    for day, rows in days.items():
        history = defaultdict(list)
        for at, row in sorted(rows.items()):
            if FIRST <= at.time() < CUTOFF:
                market, ideas = rank(history, stocks, at)
                regimes[market] += 1
                for idea in ideas:
                    index = history[BENCH]
                    move = (index[-1].close-index[0].open)/index[0].open
                    features[(at, idea.key)] = [
                        idea.strength, idea.distance/idea.reference, move,
                        at.hour*60+at.minute, *(int(idea.setup == s) for s in SETUPS)]
                    candidates.append((day, at, idea))
            for k, b in row.items():
                history[k].append(b)
    return dict(regimes), candidates, features


def breakdown(trades):
    pnl = sum(t.flow for t in trades)
    fees = sum(fee(o.amount) for t in trades for o in t.orders)
    exits = Counter(t.exit_reason or ("stop" if t.orders[-1].kind == "stop" else "other")
                    for t in trades)
    return dict(trades=len(trades), wins=sum(t.flow > 0 for t in trades),
                active_days=len({datetime.fromisoformat(t.since).date() for t in trades}),
                net=pnl/100, before_fees=(pnl+fees)/100, fees=fees/100, exits=dict(exits),
                symbols=dict(Counter(t.key for t in trades)))


def run_portfolio(days, stocks, capital, setup=None):
    """Independent books for each experiment. Keep every risk check active."""
    log = ReplayLog(capital)
    trades, lock_date = [], None
    # A one-name allowlist isolates the setup only in this diagnostic replay.
    model = None if setup is None else {setup: {"score_bps": 1.0}}
    for day, rows in days.items():
        trades.extend(session(Engine(log, Paper(log.book)), rows, stocks, model))
        if log.book.drawdown_lock and not lock_date:
            lock_date = day.isoformat()
    if log.book.cash != capital+sum(t.flow for t in trades):
        raise ValueError("Unbalanced portfolio replay")
    skipped = Counter(item["reason"] for event, item in log.events if event == "skip")
    return dict(**breakdown(trades), drawdown_pct=log.book.summary()["max_drawdown_pct"],
                drawdown_lock_on=lock_date, skips=dict(skipped),
                contribution={s: breakdown([t for t in trades if t.setup == s]) for s in SETUPS})


def independent_outcome(at, idea, rows, stocks, capital):
    """One candidate, fresh budget, observed future only in the outcome label."""
    log = ReplayLog(capital)
    engine = Engine(log, Paper(log.book))
    now = at
    while now.time() <= FLAT:
        row = rows[now]
        quotes = _prices(stocks, row, now)
        engine.cycle(now, quotes)
        if now == at:
            engine.enter(now, stocks, quotes, [idea], now)
            if not log.book.trades:
                return None
        if log.book.positions:
            _intrabar(engine, row, now+timedelta(seconds=1), quotes)
        if not log.book.positions:
            trade, = log.book.trades
            return trade.flow*10000/trade.orders[0].amount
        now += BAR
    raise ValueError("Candidate remained open")


def ml_probe(days, stocks, capital, candidates, features, split):
    """Research-only ridge baseline on isolated, feasible signals. No saved model."""
    from sklearn.dummy import DummyRegressor
    from sklearn.linear_model import Ridge
    from sklearn.metrics import mean_absolute_error
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    train, test = [], []
    for day, at, idea in candidates:
        net_bp = independent_outcome(at, idea, days[day], stocks, capital)
        if net_bp is not None:
            (train if day < split else test).append((day, features[(at, idea.key)], net_bp))
    counts = dict(split=str(split), train=len(train), test=len(test),
                  train_days=len({v[0] for v in train}), test_days=len({v[0] for v in test}))
    if len(train) < 2 or not test:
        return dict(**counts, status="insufficient examples")
    _, x, y = zip(*train)
    _, held_x, held_y = zip(*test)
    model = make_pipeline(StandardScaler(), Ridge(alpha=10.0))
    predictions = model.fit(x, y).predict(held_x)
    baseline = DummyRegressor(strategy="mean").fit(x, y).predict(held_x)
    return dict(**counts, mae_bp=round(float(mean_absolute_error(held_y, predictions)), 3),
                mean_baseline_mae_bp=round(float(mean_absolute_error(held_y, baseline)), 3),
                predicted_positive=sum(int(v > 0) for v in predictions),
                observed_positive=sum(v > 0 for v in held_y),
                true_positive=sum(int(p > 0 and v > 0) for p, v in zip(predictions, held_y)),
                observed_mean_bp=round(fmean(held_y), 3))


def audit(tape, stocks, allocations, split=None):
    days = defaultdict(dict)
    for at, row in sorted(tape.items()):
        days[at.date()][at] = row
    regimes, candidates, features = scans(days, stocks)
    result = dict(version=VERSION, first=str(min(days)), last=str(max(days)),
                  sessions=len(days), regime_scans=regimes,
                  candidate_signals=dict(Counter(i.setup for _, _, i in candidates)),
                  candidate_stocks=dict(Counter(i.key for _, _, i in candidates)), runs={})
    for capital in allocations:
        report = walk_forward(tape, stocks, capital)
        portfolio = run_portfolio(days, stocks, capital)
        if (portfolio["trades"] != report["exploratory"]["trades"]
                or portfolio["net"] != float(report["exploratory"]["net"])):
            raise ValueError("Exploratory totals disagree with standard walk-forward")
        run = dict(exploratory=portfolio, forward=report["forward"],
                   ever_eligible=sorted({s for d in report["daily"] for s in d["eligible"]}),
                   final_model=report["model"],
                   isolated={s: run_portfolio(days, stocks, capital, s) for s in SETUPS})
        for values in run["isolated"].values():
            del values["contribution"]
        if split is not None:
            run["ml_diagnostic"] = ml_probe(days, stocks, capital, candidates, features, split)
        result["runs"][f"{capital/100:.2f}"] = run
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--candles", required=True, type=Path)
    cli.add_argument("--universe", type=Path, default=Path("examples/universe.csv"))
    cli.add_argument("--capital", nargs="+", type=paise, default=[300000, 3000000])
    cli.add_argument("--ml-split", type=date.fromisoformat, help="First held-out session")
    opts = cli.parse_args()
    stocks = universe(opts.universe)
    result = audit(read_csv(opts.candles, stocks), stocks, opts.capital, opts.ml_split)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
