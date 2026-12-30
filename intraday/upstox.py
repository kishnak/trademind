"""Upstox V3 transport and data. Only the explicitly armed broker can send orders."""
from collections import defaultdict, deque
from datetime import datetime, timedelta, time as walltime
import gzip
import json
import ssl
from uuid import uuid4
import threading
import time
from urllib import request
from urllib.parse import quote, urlencode, urlsplit

from .book import NotSubmitted, Unsafe
from .market import BAR, BENCH, CUTOFF, FIRST, IST, OPEN, Bar, Quote, paise

API = "https://api.upstox.com"
HFT = "https://api-hft.upstox.com"
MIS = "https://assets.upstox.com/market-quote/instruments/exchange/NSE_MIS.json.gz"
USER_AGENT = "TradeMind/6"


def _ca_file():
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) == 0:
        try:
            import certifi
        except ImportError:
            return None
        return certifi.where()
    return None


def _tls_context():
    ca = _ca_file()
    return ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Unsafe("Unexpected broker redirect")


class APIClient:
    def __init__(self, token, *, algo="", trading=False):
        if not token or token.strip() != token:
            raise Unsafe("Missing credential or surrounding whitespace")
        self._token, self.algo, self.trading = token, algo, trading
        self.timers = defaultdict(deque)
        self.lock = threading.Lock()

    def _reserve(self, action, required=1):
        # Deliberately leave capacity below the broker's combined order limits.
        with self.lock:
            t = time.monotonic()
            times = self.timers[action]
            while times and t - times[0] >= 1800:
                times.popleft()
            for window, limit in ((1, 5 if action else 15), (60, 200), (1800, 1750)):
                threshold = limit - required + 1
                if len(times) >= threshold and t - times[-threshold] < window:
                    error = NotSubmitted if action else Unsafe
                    raise error("Local API budget reached")
            times.append(t)

    def _call(self, path, method="GET", payload=None):
        action = method != "GET"
        if action and not self.trading:
            raise NotSubmitted("Read-only client")
        # A single writer leaves room for protection after a buy, or for an
        # exit and replacement stop after a cancel. Local refusal sent nothing.
        required = 3 if method == "DELETE" else 1
        if method == "POST" and (payload or {}).get("transaction_type") == "BUY":
            required = 2
        self._reserve(action, required)
        host = HFT if action else API
        if action and (method, path.split("?")[0]) not in {
                ("POST", "/v3/order/place"), ("DELETE", "/v3/order/cancel")}:
            raise Unsafe("Unsupported mutation")
        headers = {"Accept": "application/json", "Authorization": "Bearer " + self._token,
                   "Content-Type": "application/json", "User-Agent": USER_AGENT}
        if self.algo and action:
            headers["X-Algo-Name"] = self.algo
        body = None if payload is None else json.dumps(payload, allow_nan=False).encode()
        try:
            req = request.Request(host + path, data=body, headers=headers, method=method)
            opener = request.build_opener(NoRedirect(), request.HTTPSHandler(context=_tls_context()))
            with opener.open(req, timeout=4) as r:
                data = json.load(r)
            if data.get("status") != "success":
                raise Unsafe("Broker response error")
            return data["data"]
        except Exception as exc:
            # Never print response bodies, tokens or request headers.
            raise Unsafe(f"Broker {method} failed ({getattr(exc, 'code', 'transport')})") from None

    def get(self, path):
        return self._call(path)

    def normal(self):
        status = self.get("/v2/market/status/NSE")
        return status["exchange"] == "NSE" and status["status"] == "NORMAL_OPEN"

    def candles(self, key, dates=None):
        escaped = quote(key, safe="")
        suffix = f"{escaped}/minutes/5"
        if dates is None:
            path = "intraday/" + suffix
        else:
            first, last = dates
            path = f"{suffix}/{last}/{first}"
        rows = self.get("/v3/historical-candle/" + path)["candles"]
        bars = []
        for r in rows:
            t = datetime.fromisoformat(r[0])
            if t.utcoffset() is None:
                bars.append(Bar.parse(key, r))
                continue
            local = t.astimezone(IST)
            if local.weekday() < 5 and OPEN <= local.time() < walltime(15, 30):
                bars.append(Bar.parse(key, r))
        return sorted(bars, key=lambda b: b.start)

    def history(self, stocks, start, end):
        if start > end or end >= datetime.now(IST).date():
            raise ValueError("Request past sessions only, in date order")
        while start <= end:
            last = min(start + timedelta(days=26), end)
            for k in [BENCH, *stocks]:
                yield from self.candles(k, (start, last))
                time.sleep(.35)
            start = last + timedelta(days=1)

    def closed(self, stocks, end):
        result = {}
        for k in (BENCH, *stocks):
            result[k] = [b for b in self.candles(k)
                         if b.start.date() == end.date() and b.start + BAR <= end]
            time.sleep(.1)
        return result


class Stream:
    """Subscribe to full depth. A reconnect clears the cache until new ticks arrive."""
    def __init__(self, stocks):
        self.stocks = stocks
        self.lock = threading.Lock()
        self.quotes = {}
        self.market_closed = False

    def clear(self, *_):
        with self.lock:
            self.quotes.clear()

    def message(self, msg):
        try:
            if "marketInfo" in msg:
                status = msg["marketInfo"].get("segmentStatus", {}).get("NSE_EQ")
                with self.lock:
                    self.market_closed = status != "NORMAL_OPEN"
                    if self.market_closed:
                        self.quotes.clear()
                return
            if self.market_closed:
                return
            for k, value in msg.get("feeds", {}).items():
                if k not in self.stocks:
                    continue
                m = value["fullFeed"]["marketFF"]
                depth = m["marketLevel"]["bidAskQuote"][0]
                at = datetime.fromtimestamp(int(m["ltpc"]["ltt"]) / 1000, IST)
                item = Quote(at, paise(depth["bidP"]), paise(depth["askP"]),
                             min(int(depth["bidQ"]), int(depth["askQ"])))
                with self.lock:
                    if k not in self.quotes or at >= self.quotes[k].at:
                        self.quotes[k] = item
        except Exception:
            self.clear()

    def snapshot(self):
        with self.lock:
            return self.quotes.copy()

    def connect(self, api):
        # Use the SDK schema with a verified TLS connection. Never put a trading
        # bearer token in a WebSocket header or follow an arbitrary redirect.
        import websocket
        from google.protobuf.json_format import MessageToDict
        from upstox_client.feeder.proto.MarketDataFeedV3_pb2 import FeedResponse

        self.closed = threading.Event()

        def subscribe(ws):
            payload = dict(guid=uuid4().hex, method="sub",
                           data=dict(mode="full", instrumentKeys=list(self.stocks)))
            ws.send(json.dumps(payload).encode(), opcode=websocket.ABNF.OPCODE_BINARY)

        def read(ws, msg):
            try:
                self.message(MessageToDict(FeedResponse.FromString(msg)))
            except Exception:
                self.clear()

        def receive():
            while not self.closed.is_set():
                try:
                    uri = api.get("/v3/feed/market-data-feed/authorize")["authorized_redirect_uri"]
                    sslopt = dict(cert_reqs=ssl.CERT_REQUIRED, check_hostname=True)
                    ca = _ca_file()
                    if ca:
                        sslopt["ca_certs"] = ca
                    self.ws = websocket.create_connection(
                        self.endpoint(uri), timeout=10, redirect_limit=0,
                        sslopt=sslopt)
                    if not self.closed.is_set():
                        subscribe(self.ws)
                    while not self.closed.is_set():
                        payload = self.ws.recv()
                        if not payload:
                            break
                        read(self.ws, payload)
                except Exception:
                    pass  # Never log single-use URLs. The stale quote guard blocks entries.
                finally:
                    self.clear()
                    if hasattr(self, "ws"):
                        self.ws.shutdown()
                self.closed.wait(5)

        self.worker = threading.Thread(target=receive, daemon=True)
        self.worker.start()

    @staticmethod
    def endpoint(uri):
        parts = urlsplit(uri)
        if (parts.scheme != "wss" or not (parts.hostname or "").endswith(".upstox.com")
                or parts.username is not None or parts.port not in (443, None) or not parts.query):
            raise Unsafe("Invalid data feed endpoint")
        return uri

    def disconnect(self):
        self.closed.set()
        if hasattr(self, "ws"):
            self.ws.shutdown()
        self.worker.join(timeout=5)
        self.clear()


def verify_instruments(stocks):
    req = request.Request(MIS, headers={"User-Agent": USER_AGENT})
    opener = request.build_opener(NoRedirect(), request.HTTPSHandler(context=_tls_context()))
    with opener.open(req, timeout=10) as r:
        rows = json.loads(gzip.decompress(r.read()))
    valid = {r["instrument_key"]: r for r in rows if r.get("segment") == "NSE_EQ"
             and r.get("instrument_type") == "EQ" and r.get("lot_size") == 1}
    for k, st in stocks.items():
        if k not in valid or valid[k].get("tick_size") != st.tick:
            raise Unsafe(f"Check latest NSE MIS eligibility and tick size for {k}")


def order_payload(t, o):
    return dict(instrument_token=t.key, product="I", quantity=o.qty, tag=o.tag,
                transaction_type="BUY" if o.kind == "entry" else "SELL",
                order_type="SL" if o.kind == "stop" else "LIMIT",
                validity="DAY" if o.kind == "stop" else "IOC", price=o.price / 100,
                trigger_price=o.trigger / 100, disclosed_quantity=0, is_amo=False, slice=False)


class Live:
    """Single dedicated account only. Poll actual fills even after transport errors."""
    mode = "live"

    def __init__(self, api, account, stocks, stream, session, halt_file):
        self.api, self.stocks, self.stream = api, stocks, stream
        self.session, self.halt_file = session, halt_file
        profile = api.get("/v2/user/profile")
        if (profile["user_id"] != account or profile["is_active"] is not True
                or "NSE" not in profile["exchanges"] or "I" not in profile["products"]):
            raise Unsafe("Inactive, wrong or ineligible Upstox account")
        if api.get("/v3/order/gtt") != []:
            raise Unsafe("Use a dedicated account without GTT orders")
        self.open = False
        self.now = lambda: datetime.now(IST)

    def advance(self, book, quotes, now):
        self.open = self.api.normal()
        if not self.open or now.date() != self.session:
            raise Unsafe("No regular NSE session")

    def available(self, book):
        available = self.api.get("/v3/user/get-funds-and-margin")["available_to_trade"]
        # The broker may reserve only a fraction of the notional of product I.
        # Reserve our open buys in full even if this double-counts some margin.
        held = sum(t.orders[0].amount for t in book.trades if t.qty)
        return max(0, paise(available["cash_available_to_trade"]["total"]) - held)

    def _window(self):
        now = self.now()
        if not self.open or now.date() != self.session or not OPEN <= now.time() < walltime(15, 10):
            raise Unsafe("Outside authorised session")
        return now

    def entry_view(self):
        return self._window(), self.stream.snapshot()

    def exit_ready(self, key, price):
        now = self._window()
        q = self.stream.snapshot().get(key)
        return bool(q and q.fresh(now) and q.bid >= price)

    def place(self, t, o):
        try:
            now = self._window()
        except Unsafe as exc:
            raise NotSubmitted(str(exc)) from exc
        if t.key not in self.stocks:
            raise NotSubmitted("Not allowlisted")
        if o.kind == "exit":
            q = self.stream.snapshot().get(t.key)
            if not q or not q.fresh(now) or q.bid < o.price:
                raise NotSubmitted("No executable bid at exit submission")
        if o.kind == "entry":
            q = self.stream.snapshot().get(t.key)
            if (self.halt_file.exists() or not FIRST <= now.time() < CUTOFF or not q
                    or not q.liquid(now) or q.ask > o.price or q.bid <= t.stop
                    or q.size < o.qty
                    or not 0 <= (now - datetime.fromisoformat(t.since)).total_seconds() <= 10):
                raise NotSubmitted("Pre-send market or safety check failed")
        ids = self.api._call("/v3/order/place", "POST", order_payload(t, o))["order_ids"]
        if not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str):
            raise Unsafe("Ambiguous order response")
        return ids[0]

    def cancel(self, o):
        self._window()
        if not o.oid or o.kind != "stop":
            raise Unsafe("Can only cancel our confirmed protective order")
        result = self.api._call("/v3/order/cancel?" + urlencode({"order_id": o.oid}), "DELETE")
        if result["order_id"] != o.oid:
            raise Unsafe("Cancel acknowledgement mismatch")

    def snapshot(self, book):
        # Never send a second POST. Allow brief propagation of an order/cancel.
        orders = [o for t in book.trades for o in t.orders]
        for attempt in range(3):
            rows = self.api.get("/v2/order/retrieve-all")
            states = {r.get("tag"): r["status"].lower() for r in rows}
            if all(states.get(o.tag) in ({"complete", "rejected", "cancelled"}
                   if o.kind != "stop" or o.cancelling else
                   {"trigger pending", "open", "complete", "rejected", "cancelled"})
                   for o in orders):
                break
            if attempt < 2:
                time.sleep(.25)
        positions = {}
        for p in self.api.get("/v2/portfolio/short-term-positions"):
            if type(p["quantity"]) is not int or p["overnight_quantity"] != 0:
                raise Unsafe("Unconfirmed or overnight account exposure")
            if p["quantity"] == 0:
                continue
            k = p["instrument_token"]
            if (p["product"] != "I" or k not in self.stocks or k in positions
                    or p["quantity"] < 0):
                raise Unsafe("Unexpected account exposure")
            positions[k] = p["quantity"]
        return rows, positions
