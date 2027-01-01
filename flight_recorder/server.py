"""Lightweight HTTP server + Mon-Fri IST scheduler for Render Free deployment of Flight-Recorder."""
from __future__ import annotations

import csv
from datetime import datetime, timedelta
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import signal
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional
from urllib.parse import urlsplit

from intraday.market import BENCH, IST
from intraday.upstox import APIClient

from .intraday_paper import (
    SLOT_CAPITAL_RS,
    CashPosition,
    build_scanner_snapshot,
    check_oco_trigger,
    check_pdh_pdl_sweep,
    compute_vwap,
    make_fill_price,
)
from .options_paper import OptionsShadowLedger
from .store import FlightRecorder, build_scoreboard, load_swing_readonly
from .supabase_sync import (
    SupabaseSync,
    build_daily_row,
    build_event_row,
    build_options_trade_row,
    build_paper_trade_row,
)

SYNC_EVENT_TYPES = {
    "session_open",
    "scanner_snapshot",
    "quote_depth",
    "paper_fill",
    "paper_exit",
    "options_fill",
    "options_exit",
    "order_skip",
    "error",
    "eod_summary",
}


class AlertLimiter:
    """Rate-limit noisy Telegram alerts (e.g. stale feed / transport errors)."""

    def __init__(self, cooldown_sec: float = 900.0):
        self.cooldown_sec = cooldown_sec
        self._last_sent: Dict[str, float] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now_mono: Optional[float] = None) -> bool:
        t = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            prev = self._last_sent.get(key)
            if prev is not None and t - prev < self.cooldown_sec:
                return False
            self._last_sent[key] = t
            return True


class RuntimeState:
    """Thread-safe health, stats, and trade snapshot exposed to HTTP routes."""

    def __init__(self, out_dir: Path, *, supabase_enabled: bool = False, telegram_enabled: bool = False):
        self.out_dir = Path(out_dir)
        self.lock = threading.Lock()
        now = datetime.now(IST)
        self.started_mono = time.monotonic()
        self.started_at_ist = now.isoformat(timespec="seconds")
        self.last_tick_ist: Optional[str] = now.isoformat(timespec="seconds")
        self.last_tick_mono = self.started_mono
        self.session_date = now.date().isoformat()
        self.market_status = "BOOTING"
        self.feed_status = "STARTING"
        self.last_error: Optional[str] = None
        self.open_cash_count = 0
        self.closed_trades_today = 0
        self.net_by_sleeve: Dict[str, float] = {}
        self.swing_readonly: Dict[str, Any] = load_swing_readonly()
        self.supabase_enabled = supabase_enabled
        self.supabase_last_ok_ist: Optional[str] = None
        self.supabase_last_error: Optional[str] = None
        self.telegram_enabled = telegram_enabled

    def mark_tick(self, *, market_status: Optional[str] = None, feed_status: Optional[str] = None, session_date: Optional[str] = None) -> None:
        now = datetime.now(IST)
        with self.lock:
            self.last_tick_ist = now.isoformat(timespec="seconds")
            self.last_tick_mono = time.monotonic()
            if market_status is not None:
                self.market_status = market_status
            if feed_status is not None:
                self.feed_status = feed_status
            if session_date is not None:
                self.session_date = session_date

    def mark_error(self, msg: str) -> None:
        with self.lock:
            self.last_error = msg[:200]

    def update_summary(
        self,
        *,
        open_cash_count: int,
        closed_trades_today: int,
        net_by_sleeve: Dict[str, float],
        swing_readonly: Dict[str, Any],
        supabase_sync: Optional[SupabaseSync] = None,
    ) -> None:
        with self.lock:
            self.open_cash_count = open_cash_count
            self.closed_trades_today = closed_trades_today
            self.net_by_sleeve = dict(net_by_sleeve)
            self.swing_readonly = dict(swing_readonly)
            if supabase_sync is not None:
                self.supabase_last_ok_ist = supabase_sync.last_ok_ist
                self.supabase_last_error = supabase_sync.last_error

    def health_payload(self) -> Dict[str, Any]:
        with self.lock:
            age = round(max(0.0, time.monotonic() - self.last_tick_mono), 1)
            return {
                "ok": True,
                "service": "trademind-flight-recorder",
                "mode": "READ_ONLY_PAPER",
                "session": self.session_date,
                "market_status": self.market_status,
                "feed_status": self.feed_status,
                "last_tick_ist": self.last_tick_ist,
                "feed_age_sec": age,
                "uptime_sec": round(max(0.0, time.monotonic() - self.started_mono), 1),
                "supabase_configured": self.supabase_enabled,
            }

    def status_payload(self) -> Dict[str, Any]:
        sb = build_scoreboard(self.out_dir, include_replay=False)
        trades = collect_closed_trades(self.out_dir, include_replay=False)
        slips = [float(t["entry_slip_bp"]) for t in trades if t.get("kind") == "cash" and t.get("entry_slip_bp") is not None]
        with self.lock:
            return {
                "service": "trademind-flight-recorder",
                "mode": "READ_ONLY_PAPER",
                "started_at_ist": self.started_at_ist,
                "session": self.session_date,
                "market_status": self.market_status,
                "feed_status": self.feed_status,
                "last_tick_ist": self.last_tick_ist,
                "feed_age_sec": round(max(0.0, time.monotonic() - self.last_tick_mono), 1),
                "last_error": self.last_error,
                "open_cash_count": self.open_cash_count,
                "closed_trades_today": self.closed_trades_today,
                "net_by_sleeve_today": dict(self.net_by_sleeve),
                "swing_readonly": dict(self.swing_readonly),
                "supabase": {
                    "enabled": self.supabase_enabled,
                    "last_ok_ist": self.supabase_last_ok_ist,
                    "last_error": self.supabase_last_error,
                },
                "telegram_enabled": self.telegram_enabled,
                "slippage_summary": {
                    "cash_trades": len(slips),
                    "avg_slip_bp": round(sum(slips) / len(slips), 2) if slips else None,
                    "max_slip_bp": round(max(slips), 2) if slips else None,
                },
                "scoreboard": sb,
                "recent_trades": trades[-50:],
            }


def collect_closed_trades(base_dir: Path, *, include_replay: bool = False) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    pdir = Path(base_dir)
    if not pdir.exists():
        return rows
    for p in sorted(pdir.glob("*.ndjson")):
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            ev = json.loads(line)
            if not include_replay and str(ev.get("run_id", "")).startswith("replay_"):
                continue
            etype = ev.get("event")
            sess = ev.get("session", p.stem)
            d = ev.get("data") or {}
            if etype == "paper_exit":
                rows.append({
                    "kind": "cash",
                    "session": sess,
                    "strategy": ev.get("sleeve", ""),
                    "sym": d.get("sym", ""),
                    "side": d.get("side", ""),
                    "qty": d.get("qty", ""),
                    "entry_t": d.get("entry_t", ""),
                    "trigger_px": d.get("trigger_px", ""),
                    "bid_at_entry": d.get("bid_at_entry", ""),
                    "ask_at_entry": d.get("ask_at_entry", ""),
                    "entry_fill_px": d.get("entry_fill_px", ""),
                    "entry_slip_bp": d.get("entry_slip_bp", ""),
                    "exit_t": d.get("exit_t", ""),
                    "exit_fill_px": d.get("exit_fill_px", ""),
                    "exit_reason": d.get("exit_reason", ""),
                    "fee_rs": d.get("fee_rs", ""),
                    "net_rs": d.get("net_rs", ""),
                    "mae_bp": d.get("mae_bp", ""),
                    "mfe_bp": d.get("mfe_bp", ""),
                })
            elif etype == "options_exit":
                rows.append({
                    "kind": "options",
                    "session": sess,
                    "strategy": d.get("strategy", ev.get("sleeve", "")),
                    "sym": "NIFTY",
                    "side": d.get("margin_tier", ""),
                    "qty": len(d.get("legs") or []),
                    "entry_t": d.get("entry_ts", ""),
                    "trigger_px": "",
                    "bid_at_entry": "",
                    "ask_at_entry": "",
                    "entry_fill_px": "",
                    "entry_slip_bp": "",
                    "exit_t": d.get("exit_ts", ""),
                    "exit_fill_px": "",
                    "exit_reason": d.get("reason", ""),
                    "fee_rs": d.get("fee_rs", ""),
                    "net_rs": d.get("net_rs", ""),
                    "mae_bp": "",
                    "mfe_bp": "",
                })
    return rows


def render_trades_csv(rows: List[Dict[str, Any]]) -> str:
    fields = [
        "kind", "session", "strategy", "sym", "side", "qty",
        "entry_t", "trigger_px", "bid_at_entry", "ask_at_entry",
        "entry_fill_px", "entry_slip_bp", "exit_t", "exit_fill_px",
        "exit_reason", "fee_rs", "net_rs", "mae_bp", "mfe_bp",
    ]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def _check_bearer(headers: Mapping[str, str], expected_token: str) -> tuple[bool, int, str]:
    if not expected_token:
        return False, 503, "status_token_not_configured"
    auth = headers.get("Authorization") or ""
    if not auth.startswith("Bearer "):
        return False, 401, "missing_bearer_token"
    provided = auth[len("Bearer "):].strip()
    if not provided or not hmac.compare_digest(provided, expected_token):
        return False, 401, "invalid_bearer_token"
    return True, 200, "ok"


def make_handler(state: RuntimeState, status_token: str) -> type[BaseHTTPRequestHandler]:
    class PaperHTTPHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep logs clean and never print Authorization headers.

        def _send_bytes(self, code: int, body: bytes, content_type: str, extra_headers: Optional[Dict[str, str]] = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self._send_bytes(code, body, "application/json; charset=utf-8")

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path == "/health":
                self._send_json(200, state.health_payload())
                return
            if path in ("/status", "/export.csv"):
                ok, code, reason = _check_bearer(self.headers, status_token)
                if not ok:
                    self._send_json(code, {"error": reason})
                    return
                if path == "/status":
                    self._send_json(200, state.status_payload())
                    return
                csv_text = render_trades_csv(collect_closed_trades(state.out_dir, include_replay=False))
                self._send_bytes(
                    200,
                    csv_text.encode("utf-8"),
                    "text/csv; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="trademind_paper_trades.csv"'},
                )
                return
            self._send_json(404, {"error": "not_found"})

    return PaperHTTPHandler


def start_http_server(state: RuntimeState, *, host: str = "0.0.0.0", port: int = 10000, status_token: str = "") -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, int(port)), make_handler(state, status_token))
    srv.daemon_threads = True
    return srv


def _is_rate_limit_err(exc: Exception) -> bool:
    return "(429)" in str(exc) or "429" in str(exc)


def _in_entry_window(hm: str, start_hm: str, end_hm: str) -> bool:
    return start_hm <= hm <= end_hm


def _run_live_session(
    *,
    env: Dict[str, str],
    out_dir: Path,
    poll_seconds: int,
    state: RuntimeState,
    sb_sync: SupabaseSync,
    limiter: AlertLimiter,
    stop_event: threading.Event,
    telegram_fn: Callable[[Dict[str, str], str], bool],
    api_factory: Callable[[Dict[str, str]], APIClient],
    keymap_fn: Callable[[], Dict[str, str]],
    vix_spot_fn: Callable[[APIClient], Any],
    vix_last_fn: Callable[[APIClient], Optional[float]],
    expiry_fn: Callable[[APIClient], str],
    opt_snap_fn: Callable[[APIClient, str, Optional[float]], Dict],
    quote_fn: Callable[[APIClient, str], Dict],
    bars_fn: Callable[..., Dict[str, List[float]]],
) -> None:
    """Execute one Mon-Fri live read-only market session with Supabase sync & Telegram alerts."""
    today = datetime.now(IST).date()
    today_iso = today.isoformat()
    run_id = datetime.now(IST).strftime("%Y%m%dT%H%M%S")
    rec = FlightRecorder(today_iso, base_dir=out_dir, run_id=run_id)
    opt_ledger = OptionsShadowLedger(out_dir / "options_state.json")
    api = api_factory(env)
    swing_snap = load_swing_readonly()
    pending_events: List[Dict[str, Any]] = []
    latest_scanner: Dict[str, Any] = {}
    nf_spot = nf_prev = vx_now = None
    market_status = "PENDING_OPEN"
    active_pos: List[CashPosition] = []
    net_by_sleeve: Dict[str, float] = {}
    closed_cash = 0
    closed_opts = 0

    def _emit(event_type: str, payload: Dict[str, Any], sleeve: str = "system") -> Dict[str, Any]:
        ev = rec.log(event_type, payload, sleeve=sleeve)
        if sb_sync.enabled and event_type in SYNC_EVENT_TYPES:
            pending_events.append(build_event_row(ev, is_replay=False))
        return ev

    def _flush_events() -> None:
        if not sb_sync.enabled or not pending_events:
            return
        batch = pending_events[:50]
        del pending_events[:50]
        try:
            sb_sync.insert_events(batch, ts_ist=datetime.now(IST).isoformat(timespec="seconds"))
        except Exception as exc:
            state.mark_error(str(exc))

    def _sync_daily(feed_status: str) -> None:
        ts_now = datetime.now(IST).isoformat(timespec="seconds")
        state.update_summary(
            open_cash_count=sum(1 for p in active_pos if not p.closed),
            closed_trades_today=closed_cash + closed_opts,
            net_by_sleeve=net_by_sleeve,
            swing_readonly=swing_snap,
            supabase_sync=sb_sync,
        )
        if not sb_sync.enabled:
            return
        row = build_daily_row(
            session=today_iso,
            run_id=run_id,
            market_status=market_status,
            nifty_spot=nf_spot,
            nifty_prev_close=nf_prev,
            scanner_snap=latest_scanner,
            india_vix=vx_now,
            trades_closed=closed_cash + closed_opts,
            net_by_sleeve=net_by_sleeve,
            swing_readonly=swing_snap,
            feed_status=feed_status,
            last_tick_ist=ts_now,
            is_replay=False,
        )
        try:
            sb_sync.upsert_daily(row, ts_ist=ts_now)
            state.update_summary(
                open_cash_count=sum(1 for p in active_pos if not p.closed),
                closed_trades_today=closed_cash + closed_opts,
                net_by_sleeve=net_by_sleeve,
                swing_readonly=swing_snap,
                supabase_sync=sb_sync,
            )
        except Exception as exc:
            state.mark_error(str(exc))
            if limiter.allow("supabase_err"):
                telegram_fn(env, f"[TradeMind] Supabase sync error: {exc}")

    def _alert_err(key: str, msg: str) -> None:
        state.mark_error(msg)
        if limiter.allow(key):
            telegram_fn(env, f"[TradeMind ALERT] {msg}")

    state.mark_tick(market_status="PRELOAD", feed_status="PRELOADING", session_date=today_iso)
    keymap = keymap_fn()
    try:
        mkt = api.get("/v2/market/status/NSE")
        market_status = f"{mkt.get('exchange')}:{mkt.get('status')}"
    except Exception as exc:
        market_status = "STATUS_ERR"
        _emit("error", {"msg": f"market_status: {exc}"})

    try:
        nf_spot, nf_prev, vx_now, _ = vix_spot_fn(api)
    except Exception as exc:
        _emit("error", {"msg": f"vix_spot: {exc}"})

    try:
        expiry = expiry_fn(api)
    except Exception as exc:
        expiry = ""
        _emit("error", {"msg": f"expiry: {exc}"})

    _emit("session_open", {
        "mode": "LIVE_PAPER_READONLY_BROAD",
        "market_status": market_status,
        "nifty_spot": nf_spot,
        "nifty_prev_close": nf_prev,
        "india_vix": vx_now,
        "nearest_expiry": expiry,
        "universe_loaded": len(keymap),
        "swing_readonly": swing_snap,
    })
    _sync_daily("PRELOADING")
    _flush_events()
    telegram_fn(
        env,
        f"[TradeMind] Market-open heartbeat {today_iso}\n"
        f"Status: {market_status} | Universe: {len(keymap)} | Nifty: {nf_spot} | VIX: {vx_now}\n"
        f"Expiry: {expiry or 'n/a'} | Supabase: {'ON' if sb_sync.enabled else 'OFF'} | READ-ONLY PAPER",
    )

    prev_closes: Dict[str, float] = {}
    prev_highs: Dict[str, float] = {}
    prev_lows: Dict[str, float] = {}
    hist_vol15: Dict[str, List[float]] = {}
    start_hist = today - timedelta(days=20)
    end_hist = today - timedelta(days=1)
    for sym, key in keymap.items():
        if stop_event.is_set():
            return
        try:
            by_d: Dict[str, Dict[str, List[float]]] = {}
            for b in api.candles(key, (start_hist, end_hist)):
                dt = b.start.astimezone(IST)
                by_d.setdefault(dt.strftime("%Y-%m-%d"), {})[dt.strftime("%H:%M")] = [
                    b.open / 100.0, b.high / 100.0, b.low / 100.0, b.close / 100.0, int(b.volume),
                ]
            ds = sorted(by_d)
            if ds:
                last_b = by_d[ds[-1]]
                prev_closes[sym] = float(last_b.get("15:10", last_b[max(last_b)])[3])
                prev_highs[sym] = float(max(v[1] for v in last_b.values()))
                prev_lows[sym] = float(min(v[2] for v in last_b.values()))
            pvs = []
            for d in ds[-10:]:
                if all(t in by_d[d] for t in ("09:15", "09:20", "09:25")):
                    pvs.append(sum(by_d[d][t][4] for t in ("09:15", "09:20", "09:25")))
            hist_vol15[sym] = pvs
        except Exception as exc:
            _emit("error", {"msg": f"preload {sym}: {exc}"}, sleeve="scanner")
            if _is_rate_limit_err(exc):
                stop_event.wait(2.0)
        stop_event.wait(0.18)

    _emit("heartbeat", {"stage": "preload_done", "syms_with_hist": len(prev_closes)})
    state.mark_tick(feed_status="READY")

    scanned = False
    wls: Dict[str, list] = {}
    triggered: Dict[str, set] = {k: set() for k in ("p1_oco", "p1_chase_open", "vwap_pullback_inplay", "pdh_pdl_sweep")}
    orb_opt_done = False
    last_opt_log = 0.0
    last_vix_poll = 0.0
    opt_backoff_until = 0.0
    opt_backoff_sec = 120.0
    bars_cache: Dict[tuple, Dict[str, List[float]]] = {}
    last_ok_poll = time.monotonic()
    poll_s = max(int(poll_seconds), 30)

    def _cached_bars(sym_name: str, inst_key: str, bucket_hm: str) -> Dict[str, List[float]]:
        ck = (sym_name, bucket_hm)
        if ck not in bars_cache:
            bars_cache[ck] = bars_fn(api, inst_key)
        return bars_cache[ck]

    def _open_cash(sleeve: str, sym: str, side: int, t_str: str, trig: float, stop: float) -> None:
        qd = quote_fn(api, keymap[sym])
        _emit("quote_depth", {"sym": sym, "stage": "entry", **qd}, sleeve=sleeve)
        fill, sb = make_fill_price(trig, side, bid=qd.get("best_bid"), ask=qd.get("best_ask"))
        qty = int(SLOT_CAPITAL_RS // fill)
        if qty >= 1:
            pos = CashPosition(sleeve, sym, side, qty, t_str, trig, fill, stop, sb, qd.get("best_bid"), qd.get("best_ask"))
            active_pos.append(pos)
            _emit("paper_fill", pos.to_fill_dict(), sleeve=sleeve)
            if sleeve in ("p1_oco", "p1_chase_open", "b1_d3_d2"):
                telegram_fn(
                    env,
                    f"[PAPER ENTRY] {sleeve} | {sym} {'LONG' if side == 1 else 'SHORT'} x{qty}\n"
                    f"Trig: {trig:.2f} | Bid/Ask: {qd.get('best_bid')}/{qd.get('best_ask')} | Fill: {fill:.2f}\n"
                    f"Slip: {sb:+.2f} bps | Spread: {qd.get('spread_bp')} bps | SL: {stop:.2f}",
                )

    while not stop_event.is_set():
        now = datetime.now(IST)
        hm = now.strftime("%H:%M")
        if hm >= "15:25":
            break
        if hm < "09:15":
            state.mark_tick(market_status="WAITING_0915", feed_status="IDLE")
            stop_event.wait(min(poll_s, 30))
            continue

        poll_ok = False
        opt_snap: Optional[Dict] = None
        now_mono = time.monotonic()
        bucket_5m = f"{now.hour:02d}:{(now.minute // 5) * 5:02d}"
        if expiry and now_mono >= opt_backoff_until:
            try:
                if now_mono - last_vix_poll >= 300.0 or vx_now is None:
                    vi = vix_last_fn(api)
                    if vi is not None:
                        vx_now = vi
                    last_vix_poll = now_mono
                opt_snap = opt_snap_fn(api, expiry, vx_now)
                opt_backoff_sec = 120.0
                if opt_snap and opt_snap.get("present"):
                    poll_ok = True
                    nf_spot = opt_snap.get("spot", nf_spot)
                if time.time() - last_opt_log >= 900 or hm in ("09:20", "09:30", "15:10", "15:15"):
                    _emit("options_snapshot", opt_snap, sleeve="options_shadow")
                    last_opt_log = time.time()
                if _in_entry_window(hm, "09:20", "09:35"):
                    for p in opt_ledger.open_intraday_suite(opt_snap, now.isoformat(timespec="seconds")):
                        _emit("options_fill", p, sleeve=p["strategy"])
                if _in_entry_window(hm, "09:30", "09:50"):
                    for p in opt_ledger.open_weekly_suite(opt_snap, now.isoformat(timespec="seconds")):
                        _emit("options_fill", p, sleeve=p["strategy"])
                for c_opt in opt_ledger.update_all(
                    opt_snap,
                    now.isoformat(timespec="seconds"),
                    force_intraday=(hm >= "15:15"),
                    force_weekly=(expiry == today_iso and hm >= "15:15"),
                ):
                    _emit("options_exit", c_opt, sleeve=c_opt["strategy"])
                    closed_opts += 1
                    st_name = c_opt["strategy"]
                    net_by_sleeve[st_name] = round(net_by_sleeve.get(st_name, 0.0) + float(c_opt["net_rs"]), 2)
                    if sb_sync.enabled:
                        try:
                            sb_sync.upsert_options_trade(
                                build_options_trade_row(session=today_iso, run_id=run_id, data=c_opt, is_replay=False),
                                ts_ist=now.isoformat(timespec="seconds"),
                            )
                        except Exception as exc:
                            _alert_err("sb_opt", f"Supabase options_trade sync failed: {exc}")
            except Exception as exc:
                _emit("error", {"msg": f"options_loop: {exc}"}, sleeve="options_shadow")
                _alert_err("opt_loop", f"options_loop: {exc}")
                if _is_rate_limit_err(exc):
                    opt_backoff_until = time.monotonic() + opt_backoff_sec
                    opt_backoff_sec = min(opt_backoff_sec * 2.0, 600.0)

        if hm >= "09:30" and not scanned:
            try:
                nf_today = bars_fn(api, BENCH)
                univ_today: Dict[str, Dict[str, List[float]]] = {}
                for sym, key in keymap.items():
                    try:
                        univ_today[sym] = bars_fn(api, key)
                    except Exception as exc:
                        if _is_rate_limit_err(exc):
                            stop_event.wait(2.0)
                    stop_event.wait(0.18)
                snap, wls = build_scanner_snapshot(
                    univ_today, prev_closes, hist_vol15, nf_today,
                    prev_highs=prev_highs, prev_lows=prev_lows,
                )
                latest_scanner = snap
                _emit("scanner_snapshot", snap, sleeve="scanner")
                poll_ok = True
                if _in_entry_window(hm, "09:30", "09:40"):
                    for sl_name in ("b1_d3_d2", "d3_gapup_fade", "orb15_all50_blind"):
                        for c in wls[sl_name]:
                            trig = float(univ_today.get(c.sym, {}).get("09:30", [c.c25])[0])
                            _open_cash(sl_name, c.sym, c.dir15, hm, trig, c.l15 if c.dir15 == 1 else c.h15)
                else:
                    for sl_name in ("b1_d3_d2", "d3_gapup_fade", "orb15_all50_blind"):
                        _emit("order_skip", {"reason": "late_boot_missed_0930_window", "hm": hm}, sleeve=sl_name)
                scanned = True
                _sync_daily("LIVE_SCANNED")
            except Exception as exc:
                _emit("error", {"msg": f"scanner: {exc}"}, sleeve="scanner")
                _alert_err("scanner", f"scanner: {exc}")

        if scanned and not orb_opt_done and opt_snap and "09:30" <= hm <= "11:00":
            try:
                nf_bars = bars_fn(api, BENCH)
                if all(t in nf_bars for t in ("09:15", "09:20", "09:25")):
                    nh15 = max(nf_bars[t][1] for t in ("09:15", "09:20", "09:25"))
                    nl15 = min(nf_bars[t][2] for t in ("09:15", "09:20", "09:25"))
                    for bt in [t for t in sorted(nf_bars) if "09:30" <= t <= "11:00"]:
                        sd, _tr, sl_sp = check_oco_trigger(nf_bars[bt], nh15, nl15)
                        if sd == 0:
                            if nf_bars[bt][1] >= nh15 and nf_bars[bt][2] <= nl15:
                                orb_opt_done = True
                                break
                            continue
                        opened_orb = opt_ledger.open_orb_option(opt_snap, now.isoformat(timespec="seconds"), sd, sl_sp)
                        if opened_orb:
                            _emit("options_fill", opened_orb, sleeve="opt_orb15_buy_atm")
                        orb_opt_done = True
                        break
            except Exception as exc:
                _emit("error", {"msg": f"orb_opt: {exc}"}, sleeve="opt_orb15_buy_atm")

        if scanned and "09:30" <= hm <= "12:00":
            if hm <= "11:00":
                for c in wls.get("p1_oco", []):
                    if c.sym in triggered["p1_oco"]:
                        continue
                    try:
                        bars = _cached_bars(c.sym, keymap[c.sym], bucket_5m)
                        cand_times = [t for t in sorted(bars) if "09:30" <= t <= "11:00"]
                        for ti, bt in enumerate(cand_times):
                            side, trig, stop = check_oco_trigger(bars[bt], c.h15, c.l15)
                            if side == 0:
                                if bars[bt][1] >= c.h15 and bars[bt][2] <= c.l15:
                                    triggered["p1_oco"].add(c.sym)
                                    triggered["p1_chase_open"].add(c.sym)
                                    _emit("order_skip", {"sym": c.sym, "reason": "ambiguous_both_sides_bar", "t": bt}, sleeve="p1_oco")
                                    break
                                continue
                            triggered["p1_oco"].add(c.sym)
                            _open_cash("p1_oco", c.sym, side, bt, trig, stop)
                            if ti + 1 < len(cand_times):
                                nt = cand_times[ti + 1]
                                triggered["p1_chase_open"].add(c.sym)
                                _open_cash("p1_chase_open", c.sym, side, nt, float(bars[nt][0]), stop)
                            break
                    except Exception as exc:
                        _emit("error", {"msg": f"p1_watch {c.sym}: {exc}"}, sleeve="p1_oco")

            for c in wls.get("vwap_pullback_inplay", []):
                if c.sym in triggered["vwap_pullback_inplay"]:
                    continue
                try:
                    bars = _cached_bars(c.sym, keymap[c.sym], bucket_5m)
                    ts = [t for t in sorted(bars) if "09:30" <= t <= "12:00"]
                    for ti in range(1, len(ts)):
                        t, pt = ts[ti], ts[ti - 1]
                        vwap = compute_vwap(bars, t)
                        if not vwap:
                            continue
                        _, ph, pl, pc = bars[pt][0], bars[pt][1], bars[pt][2], bars[pt][3]
                        if (c.dir15 == 1 and pl <= vwap <= pc) or (c.dir15 == -1 and ph >= vwap >= pc):
                            triggered["vwap_pullback_inplay"].add(c.sym)
                            trig = float(bars[t][0])
                            _open_cash("vwap_pullback_inplay", c.sym, c.dir15, t, trig, trig * (1.0 - c.dir15 * 0.01))
                            break
                except Exception as exc:
                    _emit("error", {"msg": f"vwap_watch {c.sym}: {exc}"}, sleeve="vwap_pullback_inplay")

            if len(triggered["pdh_pdl_sweep"]) < 2:
                for c in wls.get("pdh_pdl_sweep", []):
                    if len(triggered["pdh_pdl_sweep"]) >= 2:
                        break
                    if c.sym in triggered["pdh_pdl_sweep"]:
                        continue
                    try:
                        bars = _cached_bars(c.sym, keymap[c.sym], bucket_5m)
                        ts = [t for t in sorted(bars) if "09:20" <= t <= "12:00"]
                        for ti in range(len(ts) - 1):
                            sd, stop = check_pdh_pdl_sweep(bars[ts[ti]], c.pdh, c.pdl)
                            if sd != 0:
                                nt = ts[ti + 1]
                                triggered["pdh_pdl_sweep"].add(c.sym)
                                _open_cash("pdh_pdl_sweep", c.sym, sd, nt, float(bars[nt][0]), stop)
                                break
                    except Exception as exc:
                        _emit("error", {"msg": f"sweep_watch {c.sym}: {exc}"}, sleeve="pdh_pdl_sweep")

        for pos in active_pos:
            if pos.closed:
                continue
            try:
                qd = quote_fn(api, keymap[pos.sym])
                ltp = qd.get("ltp") or 0.0
                if ltp <= 0:
                    continue
                poll_ok = True
                pos.update_excursion(ltp, ltp)
                hit_stop = (pos.side == 1 and ltp <= pos.stop_px) or (pos.side == -1 and ltp >= pos.stop_px)
                if hit_stop or hm >= "15:10":
                    exit_fill, _ = make_fill_price(ltp, -pos.side, bid=qd.get("best_bid"), ask=qd.get("best_ask"))
                    _emit("quote_depth", {"sym": pos.sym, "stage": "exit", **qd}, sleeve=pos.sleeve)
                    exit_data = pos.close(hm, exit_fill, "stop" if hit_stop else "eod_1510")
                    _emit("paper_exit", exit_data, sleeve=pos.sleeve)
                    closed_cash += 1
                    net_by_sleeve[pos.sleeve] = round(net_by_sleeve.get(pos.sleeve, 0.0) + pos.net_rs, 2)
                    if pos.sleeve in ("p1_oco", "p1_chase_open", "b1_d3_d2"):
                        telegram_fn(
                            env,
                            f"[PAPER EXIT] {pos.sleeve} | {pos.sym} ({exit_data['exit_reason']})\n"
                            f"Fill: {exit_fill:.2f} | EntrySlip: {pos.entry_slip_bp:+.2f} bps | Fee: Rs {pos.fee_rs:.2f}\n"
                            f"Net: Rs {pos.net_rs:+.2f}",
                        )
                    if sb_sync.enabled:
                        try:
                            _sync_daily("LIVE")
                            sb_sync.upsert_paper_trade(
                                build_paper_trade_row(session=today_iso, run_id=run_id, sleeve=pos.sleeve, data=exit_data, is_replay=False),
                                ts_ist=now.isoformat(timespec="seconds"),
                            )
                        except Exception as exc:
                            _alert_err("sb_cash", f"Supabase paper_trade sync failed: {exc}")
                    bars = bars_fn(api, keymap[pos.sym])
                    bw = [{"t": t, "o": v[0], "h": v[1], "l": v[2], "c": v[3], "v": v[4]} for t, v in sorted(bars.items())]
                    _emit("bar_window", {"sym": pos.sym, "bars": bw}, sleeve=pos.sleeve)
            except Exception as exc:
                _emit("error", {"msg": f"manage {pos.sym}: {exc}"}, sleeve=pos.sleeve)

        if poll_ok:
            last_ok_poll = time.monotonic()
            state.mark_tick(market_status="LIVE", feed_status="OK")
        else:
            stale_sec = time.monotonic() - last_ok_poll
            state.mark_tick(feed_status="STALE" if stale_sec > 180 else "DEGRADED")
            if stale_sec > 180:
                _alert_err("stale_feed", f"No fresh market quote for {int(stale_sec)}s at {hm} IST")

        state.update_summary(
            open_cash_count=sum(1 for p in active_pos if not p.closed),
            closed_trades_today=closed_cash + closed_opts,
            net_by_sleeve=net_by_sleeve,
            swing_readonly=swing_snap,
            supabase_sync=sb_sync,
        )
        _flush_events()
        stop_event.wait(poll_s)

    summary = {
        "session": today_iso,
        "trades_closed": closed_cash + closed_opts,
        "cash_closed": closed_cash,
        "options_closed": closed_opts,
        "net_by_sleeve": net_by_sleeve,
        "swing_readonly": swing_snap,
    }
    _emit("eod_summary", summary)
    _sync_daily("EOD_COMPLETE")
    _flush_events()
    report_path = rec.write_report()
    eod_json = out_dir / f"{today_iso}_eod.json"
    eod_json.write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    state.mark_tick(market_status="CLOSED", feed_status="EOD_COMPLETE")

    lines = [
        f"[TradeMind EOD] {today_iso}",
        f"Closed: {summary['trades_closed']} (cash={closed_cash}, opt={closed_opts})",
        f"Supabase: {'OK ' + (sb_sync.last_ok_ist or '') if sb_sync.enabled and not sb_sync.last_error else ('ERR ' + str(sb_sync.last_error) if sb_sync.enabled else 'OFF')}",
    ]
    for k, v in sorted(net_by_sleeve.items()):
        lines.append(f"- {k}: Rs {v:+.2f}")
    lines.append(f"Report: {report_path.name}")
    telegram_fn(env, "\n".join(lines))


def run_serve(
    *,
    env: Dict[str, str],
    out_dir: Path,
    port: int,
    poll_seconds: int,
    helpers: Dict[str, Callable[..., Any]],
) -> int:
    """Run persistent HTTP server + Mon-Fri IST trading scheduler until SIGTERM/SIGINT."""
    out_dir.mkdir(parents=True, exist_ok=True)
    status_token = (env.get("STATUS_API_TOKEN") or "").strip()
    sb_sync = SupabaseSync.from_env(env)
    tg_ok = bool((env.get("TELEGRAM_BOT_TOKEN") or "").strip() and (env.get("TELEGRAM_CHAT_ID") or "").strip())
    state = RuntimeState(out_dir, supabase_enabled=sb_sync.enabled, telegram_enabled=tg_ok)
    limiter = AlertLimiter(cooldown_sec=900.0)
    stop_event = threading.Event()
    telegram_fn = helpers["telegram_fn"]

    server = start_http_server(state, port=port, status_token=status_token)

    def _handle_stop(_sig: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    http_thread = threading.Thread(target=server.serve_forever, name="PaperHTTP", daemon=True)
    http_thread.start()

    telegram_fn(
        env,
        f"[TradeMind] READ-ONLY paper server started\n"
        f"Port: {port} | Supabase: {'ON' if sb_sync.enabled else 'OFF'} | "
        f"StatusAuth: {'SET' if status_token else 'MISSING'} | Mode: 16-sleeve broad",
    )

    last_session_run = ""
    try:
        while not stop_event.is_set():
            now = datetime.now(IST)
            today_iso = now.date().isoformat()
            hm = now.strftime("%H:%M")
            is_weekday = now.weekday() < 5
            if is_weekday and "09:00" <= hm < "15:10" and last_session_run != today_iso:
                last_session_run = today_iso
                try:
                    _run_live_session(
                        env=env,
                        out_dir=out_dir,
                        poll_seconds=poll_seconds,
                        state=state,
                        sb_sync=sb_sync,
                        limiter=limiter,
                        stop_event=stop_event,
                        **helpers,
                    )
                except Exception as exc:
                    state.mark_error(str(exc))
                    state.mark_tick(feed_status="ERROR")
                    if limiter.allow("session_crash"):
                        telegram_fn(env, f"[TradeMind ERROR] Session crashed: {exc}")
            else:
                if not is_weekday:
                    state.mark_tick(market_status="WEEKEND", feed_status="IDLE", session_date=today_iso)
                elif hm >= "15:25":
                    state.mark_tick(market_status="AFTER_HOURS", feed_status="IDLE", session_date=today_iso)
                else:
                    state.mark_tick(market_status="PRE_OPEN", feed_status="IDLE", session_date=today_iso)
                stop_event.wait(30)
    finally:
        server.shutdown()
        server.server_close()
    return 0
