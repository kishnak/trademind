"""Transparent research hypotheses. Scores rank setups, they are not probabilities."""
from dataclasses import dataclass
from statistics import fmean
from math import ceil

from .market import BAR, BENCH, FIRST, CUTOFF, OPEN, ceil_tick

VERSION = "nse-5m-v3"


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

    # Compare thresholds in basis points using integer prices. For example,
    # 2,003,000 / 2,000,000 - 1 rounds to slightly more than 0.0015.
    opening = bars[0].open
    change = (bars[-1].close - opening) * 10000
    market_move = bars[-1].close / opening - 1
    returns = {k: history[k][-1].close / history[k][0].open - 1 for k in stocks}
    breadth = sum(r > 0 for r in returns.values()) / len(stocks)
    if (bars[-1].high - bars[-1].low)*10000 > 120*bars[-1].open or abs(change) > 250*opening:
        return "volatility pause", []
    if change >= 20*opening and breadth >= .6 and bars[-1].close > bars[-3].close:
        regime = "uptrend"
    elif abs(change) <= 15*opening and .25 <= breadth <= .75:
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
        # Each close must be compared with the cumulative VWAP at that close.
        previous_value = sum((b.low + b.close + b.high) * b.volume for b in series[:-1])
        previous_volume = sum(b.volume for b in series[:-1])
        previous_vwap = previous_value / (3 * previous_volume)
        current_value = previous_value + (last.low + last.close + last.high) * last.volume
        vwap = current_value / (3 * (previous_volume + last.volume))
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
        elif regime == "range" and prev.close < previous_vwap and last.close >= vwap and rv >= 1.1:
            name = "vwap-reclaim"
        else:
            continue
        width = max(last.close * .005, fmean(b.high - b.low for b in series[-6:]))
        if width > last.close * .015:
            continue
        score = min(rv, 4) + 100 * relative + 25 * sector
        ideas.append(Idea(k, name, round(score, 5), last.close, ceil_tick(ceil(width), stock.tick)))
    return regime, sorted(ideas, key=lambda s: (-s.strength, s.key))
