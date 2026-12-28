"""Transparent research hypotheses. Scores rank setups, they are not probabilities."""
from dataclasses import dataclass
from statistics import fmean
from math import ceil

from .market import BAR, BENCH, FIRST, CUTOFF, OPEN, ceil_tick

VERSION = "nse-5m-v2"


@dataclass(frozen=True)
class Idea:
    key: str
    setup: str
    strength: float
    reference: int
    distance: int


def rank(history, stocks, end):
    """Only use a full aligned prefix of today's closed candles."""
    if not FIRST <= end.time() < CUTOFF:
        return "outside entry window", []
    bars = history.get(BENCH, [])
    if (not bars or bars[0].start.time() != OPEN or bars[-1].start + BAR != end
            or bars[0].start.date() != end.date()):
        return "missing benchmark", []
    stamps = [b.start for b in bars]
    if any(y - x != BAR for x, y in zip(stamps, stamps[1:])):
        return "missing interval", []
    if any([b.start for b in history.get(k, [])] != stamps for k in stocks):
        return "incomplete universe", []

    market_move = bars[-1].close / bars[0].open - 1
    returns = {k: history[k][-1].close / history[k][0].open - 1 for k in stocks}
    breadth = sum(r > 0 for r in returns.values()) / len(stocks)
    if (bars[-1].high - bars[-1].low) / bars[-1].open > 0.012 or abs(market_move) > .025:
        return "volatility pause", []
    if market_move >= .002 and breadth >= .6 and bars[-1].close > bars[-3].close:
        regime = "uptrend"
    elif abs(market_move) <= .0015 and .25 <= breadth <= .75:
        regime = "range"
    else:
        return "weak or unclear", []

    ideas = []
    for k, stock in stocks.items():
        series = history[k]
        last, prev = series[-1], series[-2]
        base = fmean(b.volume for b in series[-7:-1])
        if base <= 0 or last.close * last.volume < 100_000_000:
            continue  # at least Rs 10 lakh traded in this five-minute bar
        rv = last.volume / base
        vwap = sum((b.low + b.close + b.high) * b.volume for b in series) / (3 * sum(b.volume for b in series))
        sector = fmean(returns[s] for s in stocks if stocks[s].sector == stock.sector)
        relative = returns[k] - market_move
        opening_high = max(b.high for b in series[:3])
        if last.high - last.low > last.open * .025 or abs(returns[k]) > .07:
            continue
        if regime == "uptrend" and sector >= market_move and relative > 0 and last.close > vwap:
            if last.close > opening_high >= prev.close and rv >= 1.5:
                name = "opening-breakout"
            elif len(series) >= 6 and last.close > max(b.high for b in series[-5:-1]) and rv >= 1.3:
                name = "momentum"
            else:
                continue
        elif regime == "range" and prev.close < vwap <= last.close and rv >= 1.1:
            name = "vwap-reclaim"
        else:
            continue
        width = max(last.close * .005, fmean(b.high - b.low for b in series[-6:]))
        if width > last.close * .015:
            continue
        score = min(rv, 4) + 100 * relative + 25 * sector
        ideas.append(Idea(k, name, round(score, 5), last.close, ceil_tick(ceil(width), stock.tick)))
    return regime, sorted(ideas, key=lambda s: (-s.strength, s.key))
