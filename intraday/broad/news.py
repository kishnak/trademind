"""Timestamped news context. The historical clock is the GDELT batch plus a delay."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from ..market import IST

NEWS_FEATURES = ("market_story_count", "market_tone", "company_story_count", "company_tone")
MACRO = re.compile(r"\b(?:nifty|sensex|dalal street|indian (?:stock market|stocks|shares|rupee|equities)|"
                   r"rbi|reserve bank of india|sebi|rupee|fii[s]?|fpi[s]?|brent crude|crude oil prices?|"
                   r"fed rate|federal reserve|india(?:'s)? (?:gdp|inflation))\b", re.I)
CORPORATE = re.compile(r"\b(?:stocks?|shares?|earnings|revenues?|q[1-4]|dividends?|profits?|results?|"
                       r"trading|nse|bse|acquisition|sebi|equity|orders?|investors?)\b", re.I)
POS = re.compile(r"\b(?:ris(?:e|es|ing)|rall(?:y|ies)|surge[sd]?|gain[sd]?|soar[sd]?|jump[sd]?|"
                 r"rebound[sd]?|recover[sy]?|climb[sd]?|outperform[sd]?|upgrades?|record high|"
                 r"higher|bullish|wins?|growth|beats?|eases?)\b", re.I)
NEG = re.compile(r"\b(?:fall(?:s|ing)?|slip(?:s|ped)?|slump(?:s|ed)?|tank(?:s|ed)?|crash(?:es)?|plunge[sd]?|"
                 r"sink[sd]?|drop(?:s|ped)?|weaken(?:s|ed)?|los(?:e|es|s|ses)|decline[sd]?|cuts?|"
                 r"bearish|down|lower|tumble[sd]?|sell[ -]?off|miss(?:es)?|downgrades?|"
                 r"fraud|default|war|attack[sd]?)\b", re.I)
SHOCK = re.compile(r"\b(?:circuit breaker|market(?:s)? halt(?:ed)?|trading (?:halted|suspended)|"
                   r"emergency rate (?:hike|cut)|surprise rate hike|market crash(?:es)?|"
                   r"bankruptcy|insolvency|payment default|accounting fraud|"
                   r"(?:sensex|nifty)(?: 50)? (?:crashes|plunges|tanks))\b", re.I)
COMMON = {"INDIA", "POWER", "MARKET", "FINANCE", "CAPITAL", "CENTRAL", "GLOBAL", "SILVER",
          "GOLD", "BANK", "HOLDINGS", "TRADING", "RISK", "RESULTS", "SHARE", "EQUITY",
          "ENERGY", "GROWTH", "INDIAN", "HEALTH", "INDUSTRIES", "LIMITED", "STOCK",
          "TECH", "CONSUMER", "FOCUS", "INFRA", "DIVIDEND", "RETAIL", "STANLEY", "DEFENCE",
          "WEALTH", "VALUE", "ADVANCE", "MOMENTUM", "HEALTHY", "SUPREME", "IDEA", "OIL",
          "GROW", "BEST", "CASH", "TREND", "RECORD", "HOLD", "BUY", "SELL", "HIT", "BSE", "NSE", "MCX"}
SPORT = re.compile(r"\b(?:baseball|inning[s]?|homer[s]?|home run|rbi (?:single|double|triple|hit|groundout)|"
                   r"mlb|yankees|dodgers|walk-off|pitcher|run-scoring|rbis|ballpark)\b", re.I)
CONTEXT = re.compile(r"\b(?:markets?|ind(?:ia|ian)|stocks?|shares?|banks?|nse|bse|equities|repo|"
                     r"index|crude|investors?|rupee|inflation|rates?|monetary|loans?|50|points?|"
                     r"sebi|sensex|lending|fii[s]?|fpi[s]?|crore|lakh|rs|forex|earnings|policy)\b", re.I)
TOKEN = re.compile(r"\b[A-Z][A-Z0-9&-]{2,}\b")


@lru_cache(maxsize=4)
def alias_pattern(aliases):
    choices = "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True))
    return re.compile(r"(?<!\w)(?:" + choices + r")(?!\w)", re.I)


def stamps(day):
    # One 15-minute GKG snapshot per hour. No interpolation between batches.
    for hour in range(3, 9):
        batch = datetime(day.year, day.month, day.day, hour, 30, tzinfo=timezone.utc)
        yield batch.strftime("%Y%m%d%H%M%S"), (batch+timedelta(minutes=30)).astimezone(IST)


@dataclass(frozen=True)
class Story:
    at: datetime
    title: str
    source: str
    market: bool
    symbols: tuple
    polarity: int
    severe: bool


def classify(at, source, title, names, aliases=None, pattern=None):
    """Explicit keyword heuristic. An ambiguous or mixed headline is neutral."""
    if SPORT.search(title) or re.search(r"\barchives?\b", title, re.I):
        return None
    market = bool(MACRO.search(title) and CONTEXT.search(title))
    symbols = ()
    if CORPORATE.search(title):
        # Use case-sensitive exchange tickers or whole company names from the dated map.
        hits = (set(TOKEN.findall(title)) & names) - COMMON
        if pattern is not None:
            hits.update(aliases[m.group().casefold()] for m in pattern.finditer(title.casefold())
                        if m.group().casefold() in aliases and m.group().upper() not in COMMON)
        symbols = tuple(sorted(hits & names))
    if not market and not symbols:
        return None
    polarity = int(bool(POS.search(title))) - int(bool(NEG.search(title)))
    severe = bool(SHOCK.search(title))
    return Story(at, title, source, market, symbols, polarity, severe)


def balance(stories):
    return sum(s.polarity for s in stories)/max(1, len(stories))


class NewsDay:
    def __init__(self, root, day, names, *, sectors=None, through=None, live=False):
        self.batches = {}
        self.stories = []
        seen, universe = set(), set(names)
        aliases = getattr(sectors, "aliases", {})
        pattern = alias_pattern(tuple(aliases)) if aliases else None
        for stamp, scheduled in stamps(day):
            if through is not None and scheduled > through:
                continue
            p = Path(root) / f"{stamp}.json"
            if not p.is_file():
                continue
            doc = json.loads(p.read_text())
            at = datetime.fromisoformat(doc["available"])
            if (doc["batch"] != stamp or at.tzinfo is None or at < scheduled
                    or (live and not doc.get("observed"))):
                raise ValueError("Invalid or premature headline batch")
            if at >= scheduled+timedelta(hours=1) or (through is not None and at > through):
                continue
            self.batches[scheduled] = at
            for url, title in doc["items"]:
                if urlsplit(url).scheme not in ("https", "http") or not urlsplit(url).hostname:
                    continue
                canonical = re.sub(r"\W+", " ", title.split(" | ")[0].lower()).strip()
                if not canonical or url in seen or canonical in seen:
                    continue
                story = classify(at, url, title, universe, aliases, pattern)
                if story is not None:
                    seen.update([url, canonical])
                    self.stories.append(story)
        self.stories.sort(key=lambda s: s.at)
        self.summary = dict(batches=len(self.batches), relevant=len(self.stories),
                            active_batches=len({s.at for s in self.stories}),
                            market=sum(s.market for s in self.stories),
                            company=sum(bool(s.symbols) for s in self.stories),
                            severe=sum(s.severe for s in self.stories))

    def context(self, now):
        latest = max((t for t in self.batches if t <= now and self.batches[t] <= now), default=None)
        available = latest is not None and now-latest < timedelta(minutes=60)
        active = [s for s in self.stories if s.at <= now < s.at+timedelta(minutes=60)]
        broad = [s for s in active if s.market]
        companies = defaultdict(list)
        blocked = set()
        for s in active:
            for name in s.symbols:
                companies[name].append(s)
            if s.severe:
                blocked.update(s.symbols)
                if (s.market and not s.symbols) or re.search(
                        r"nifty|sensex|market crash|circuit breaker|rate hike", s.title, re.I):
                    blocked.add("*")
        stats = dict(available=available, market_count=len(broad),
                     market_tone=balance(broad), company_count=len(companies),
                     risk_pause="*" in blocked, blocked_symbols=len(blocked-{"*"}))
        company = {k:(len(v), balance(v)) for k, v in companies.items()}
        return stats, company, blocked

    def latest(self, now):
        return [dict(available=s.at.isoformat(), title=s.title, url=s.source,
                     polarity=s.polarity, risk=s.severe, symbols=list(s.symbols))
                for s in reversed(self.stories) if s.at <= now < s.at+timedelta(minutes=60)][:8]
