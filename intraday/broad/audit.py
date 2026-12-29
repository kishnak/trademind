"""Forward-only equity scan, portfolio comparison and prediction error audit."""
from collections import Counter
from datetime import date
from statistics import fmean

from ..book import fee
from .data import read_day
from .model import RollingModel, ranked, WINDOW
from .replay import Portfolio, Tape, trade_rows
from .samples import batches, dates
from .signals import SETUPS, FEATURES, load_events, industries

MODES = ("approved", "rules-approved", "rules", "ml", "positive", "original-three")


def test_window(records, capital, sessions, notices=False):
    """First 60 candidate sessions train. There is a new independent cash book per arm."""
    model = RollingModel()
    books = {m: Portfolio(capital) for m in (*MODES, *SETUPS)}
    calendar, symbols, universe, frequencies, regimes = [], set(), set(), Counter(), Counter()
    independent = {key: [] for key in ("rules", "ml", "approved")}
    actual, naive_errors, errors, positive, scores = [], [], [], [], []
    scored, ml_positive, swaps, competitions, approvals = 0, 0, 0, 0, 0
    for i, (path, info, picks, stocks, outcomes) in enumerate(records):
        day = date.fromisoformat(info["date"])
        if date.fromisoformat(info["through"]) >= day:
            raise ValueError("Future input in market history")
        if i < WINDOW:
            model.observe(day, picks, outcomes)
            continue
        fit = model.fit_before(day)
        pred = model.predict(day, picks)
        _, names, bars, _, _, _ = read_day(path)
        tape = Tape(day, names, bars, stocks)
        universe.update(names.tolist())
        frequencies.update(p.idea.setup for p in picks)
        regimes.update(info["regimes"])
        symbols.update(stocks)
        arms = {k: ranked(picks, pred, model.eligible, k) for k in MODES[:5]}
        arms["original-three"] = [p for p in arms["rules"] if p.idea.setup in SETUPS[:3]]
        arms.update({s: [p for p in arms["rules"] if p.idea.setup == s] for s in SETUPS})
        approvals += len(arms["approved"])
        count = Counter(p.bar for p in picks)
        first = {p.bar: p.idea.key for p in reversed(arms["rules"])}
        chosen = {p.bar: p.idea.key for p in reversed(arms["ml"])}
        comparisons = [k for k in chosen if count[k] > 1]
        competitions += len(comparisons)
        swaps += sum(first[k] != chosen[k] for k in comparisons)
        for mode, portfolio in books.items():
            portfolio.day(tape, arms[mode])
        # A separate fresh one-day book for each restart experiment. The continuous
        # accounts above always carry cash, drawdown and halts across sessions.
        for mode, rows in independent.items():
            fresh = Portfolio(capital)
            fills = fresh.day(tape, arms[mode])
            rows.append(dict(**fresh.daily[0], wins=sum(t.flow > 0 for t in fills),
                             fees=sum(fee(o.amount) for t in fills for o in t.orders)/100,
                             flags=dict(fresh.counters)))
        # Scoring metrics are calculated *after* every arm has made its decisions.
        for guess, outcome in zip(pred, outcomes, strict=True):
            if guess is None:
                continue
            scored += 1
            scores.append(guess)
            ml_positive += int(guess > 0)
            if outcome is not None:
                errors.append(abs(guess-outcome))
                naive_errors.append(abs(model.prior-outcome))
                actual.append(outcome)
                if guess > 0:
                    positive.append(outcome)
        calendar.append(dict(**info, **fit, positive=len(arms["positive"]),
                             approved=len(arms["approved"])))
        model.observe(day, picks, outcomes)
    if len(calendar) != sessions:
        raise ValueError(f"Expected {sessions} evaluated sessions, saw {len(calendar)}")
    ml = dict(model="HistGradientBoostingRegressor", features=list(FEATURES), scored=scored,
              fitted_days=sum(r["fitted"] for r in calendar), evaluated=len(actual),
              predicted_positive=ml_positive, actual_positive=sum(y > 0 for y in actual),
              mean_forecast_bp=round(fmean(scores), 4) if scores else None,
              best_forecast_bp=round(max(scores), 4) if scores else None,
              mean_realized_bp=round(fmean(actual), 4) if actual else None,
              valid_positive_predictions=len(positive), true_positive=sum(y > 0 for y in positive),
              positive_mean_bp=round(fmean(positive), 4) if positive else None,
              mae_bp=round(fmean(errors), 4) if errors else None,
              prior_mean_mae_bp=round(fmean(naive_errors), 4) if naive_errors else None,
              competing_scans=competitions, first_choice_changed=swaps, approved=approvals)
    headlines = Counter()
    for info in calendar:
        headlines.update(info.get("news", {}))
    return dict(version="nse-broad-research-v1", live_eligible=False, capital=capital/100,
                sessions=sessions, news=dict(headlines), first=calendar[0]["date"], last=calendar[-1]["date"],
                notices_supplied=notices, distinct_eq_observed=len(universe),
                distinct_candidates=len(symbols), signals=dict(frequencies), regimes=dict(regimes),
                model=ml, arms={m: b.summary() for m, b in books.items()},
                calendar=calendar, independent=independent,
                ledgers={m: dict(days=b.daily, trades=trade_rows(b.trades))
                         for m, b in books.items()})


def backtest(cache, capital, sessions, workers, sector_file=None, event_file=None, until=None, news_dir=None):
    files = dates(cache, until)
    required = 22 + WINDOW + sessions
    if sessions < 1 or capital <= 0 or not 1 <= workers <= 8 or len(files) < required:
        raise ValueError(f"Need positive capital, 1–8 workers and {required} complete sessions")
    events = load_events(event_file)
    data = batches(files[-required:], industries(sector_file), events, capital, workers, news_dir)
    return test_window(data, capital, sessions, bool(events))
