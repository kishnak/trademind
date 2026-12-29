"""GDELT GKG public data. Records the actual receipt time in read-only watch mode."""
from datetime import datetime
from html import unescape
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import urlopen
from zipfile import ZipFile

from ..market import IST
from .news import stamps

ORIGIN = "https://data.gdeltproject.org/gdeltv2/"
SITES = ("economictimes.indiatimes.com", "moneycontrol.com", "livemint.com",
         "business-standard.com", "thehindubusinessline.com", "ndtvprofit.com",
         "financialexpress.com", "cnbctv18.com", "business-standard.in", "businessworld.in",
         "businesstoday.in", "bseindia.com", "nseindia.com", "zeebiz.com", "bloombergquint.com",
         "upstox.com", "rbi.org.in", "sebi.gov.in", "businessinsider.in", "etnownews.com",
         "economictimes.com", "goodreturns.in", "bizzbuzz.news", "dalalstreetinvestmentjournal.com",
         "equitypandit.com", "moneylife.in", "tradebrains.in", "groww.in", "in.investing.com")
INDIA = re.compile(r"\b(?:nifty|sensex|nse|bse|sebi|rbi|indian (?:stocks?|shares?|markets?|rupee)|"
                   r"reserve bank of india)\b", re.I)
TITLE = re.compile(rb"<PAGE_TITLE>(.*?)</PAGE_TITLE>")


def extract(payload, stamp):
    """Retain titles and source references only inside the local cache."""
    items = {}
    matched = False
    with ZipFile(BytesIO(payload)) as z:
        info, = z.infolist()
        if info.file_size > 150_000_000:
            raise ValueError("Unexpected GKG size")
        with z.open(info) as f:
            for row in f:
                parts = row.rstrip(b"\r\n").split(b"\t")
                if len(parts) != 27 or parts[1] != stamp.encode() or parts[2] != b"1":
                    continue
                matched = True
                hit = TITLE.search(parts[-1])
                if not hit:
                    continue
                title = " ".join(unescape(hit[1].decode("utf-8", "replace")).split())
                url = parts[4].decode("utf-8", "replace")
                try:
                    host = urlsplit(url).hostname or ""
                except ValueError:
                    continue
                if host and title and (INDIA.search(title) or
                                       any(host == h or host.endswith("."+h) for h in SITES)):
                    items[url] = title
    if not matched:
        raise ValueError("GKG file has no matching web records")
    return list(items.items())


def fetch(stamp, timeout=30):
    with urlopen(ORIGIN + stamp + ".gkg.csv.zip", timeout=timeout) as r:
        return extract(r.read(25_000_000), stamp)


def record_due(root, now):
    """Fetch the latest scheduled batch. Never backdate a live observation."""
    for stamp, scheduled in stamps(now.date()):
        if not 0 <= (now-scheduled).total_seconds() < 3600:
            continue
        dest = Path(root) / f"{stamp}.json"
        if dest.exists():
            return
        items = fetch(stamp, timeout=8)
        received = datetime.now(IST)
        doc = dict(batch=stamp, available=received.isoformat(), items=items, observed=True)
        with dest.open("x") as f:
            json.dump(doc, f)
