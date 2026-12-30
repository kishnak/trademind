"""Independent, deterministic limits. Strategies never specify units or cash."""
from dataclasses import dataclass
from .book import fee
from .market import ceil_tick, floor_tick, FIRST, CUTOFF

MAX_POSITIONS = 2
MAX_DAILY = 4
RISK_BP = 50
DAILY_BP = 150
DRAWDOWN_BP = 600
MAX_WEIGHT_BP = 4000
SLIP_BP = 5


def stop_limit(stop, tick):
    return floor_tick(stop * (10000 - 20) // 10000, tick)


def buy_limit(ask, tick):
    return ceil_tick((ask * (10000 + SLIP_BP) + 9999) // 10000, tick)


@dataclass(frozen=True)
class Plan:
    qty: int
    limit: int
    stop: int
    target: int


def update_guard(book, prices):
    equity = book.mark(prices)
    book.peak = max(book.peak, equity)
    loss = book.start - equity
    book.max_drawdown = max(book.max_drawdown, 1 - equity / book.peak)
    if (book.peak - equity) * 10000 >= book.peak * DRAWDOWN_BP:
        book.halt = "drawdown lock"
        book.drawdown_lock = True
    elif loss * 10000 >= book.start * DAILY_BP:
        book.halt = "daily loss including open positions"
    return equity


def size(book, idea, stock, quote, now, broker_cash):
    if (book.halt or book.unreconciled or now.weekday() >= 5 or not FIRST <= now.time() < CUTOFF
            or book.day != now.date().isoformat()):
        return None, "halt or entry cutoff"
    if any(type(v) is not int or v <= 0 for v in (broker_cash, idea.distance, idea.reference)):
        return None, "invalid cash or plan"
    if not quote or not quote.liquid(now):
        return None, "stale or wide spread"
    if (idea.key != stock.key
            or abs(quote.ask - idea.reference) * 10000 > idea.reference * 30):
        return None, "invalid plan or price moved"
    if any(t.key == stock.key for t in book.trades) or len(book.trades) >= MAX_DAILY:
        return None, "duplicate symbol or daily attempt limit"
    if any(o.kind != "stop" or o.cancelling or o.status != "trigger pending"
           for t in book.trades for o in t.working):
        return None, "order still settling"
    active = [t for t in book.trades if t.qty]
    if len(active) >= MAX_POSITIONS or any(t.sector == stock.sector for t in active):
        return None, "position or sector cap"
    if any(t.exit_reason or len(t.working) != 1 for t in active):
        return None, "unprotected exposure"
    limit = buy_limit(quote.ask, stock.tick)
    stop = floor_tick(limit - idea.distance, stock.tick)
    floor = stop_limit(stop, stock.tick)
    if floor <= 0 or stop >= quote.bid or (limit - stop) * 100 > 2 * limit:
        return None, "invalid protective stop"

    # Reserve costs and the distance to the stop-limit price for every open trade.
    stressed = book.cash
    for t in active:
        proceeds = stop_limit(t.stop, t.tick) * t.qty
        stressed += proceeds - fee(proceeds)
    headroom = min(stressed - (book.start - book.start * DAILY_BP // 10000),
                   stressed - (book.peak - book.peak * DRAWDOWN_BP // 10000))
    budget = min(book.start * RISK_BP // 10000, headroom)
    per_share = limit - floor + fee(limit) + fee(floor)
    cash = min(book.cash, broker_cash, book.start * MAX_WEIGHT_BP // 10000)
    by_cash = cash // (limit + fee(limit))
    by_risk = budget // per_share
    qty = min(by_cash, by_risk, quote.size)
    if qty < 1:
        if by_risk < 1 and by_cash >= 1 and quote.size >= 1:
            return None, "drawdown or daily loss budget exhausted"
        return None, "insufficient unleveraged cash, depth or loss budget"
    target = limit + 2 * (limit - stop)
    return Plan(qty, limit, stop, target), "accepted"
