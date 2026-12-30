"""Read-only-safe Supabase REST sync helper for TradeMind Flight-Recorder (stdlib + certifi TLS)."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict, List, Mapping, Optional
from urllib import request
from urllib.parse import urlencode

from intraday.upstox import NoRedirect, USER_AGENT, _tls_context


def get_supabase_creds(env: Mapping[str, str]) -> tuple[str, str]:
    """Return (url, service_key) from env, supporting SUPABASE_SERVICE_ROLE_KEY or SUPABASE_KEY."""
    url = (env.get("SUPABASE_URL") or "").strip().rstrip("/")
    key = (env.get("SUPABASE_SERVICE_ROLE_KEY") or env.get("SUPABASE_KEY") or "").strip()
    return url, key


def _clean_num(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def spread_bp_from_quote(bid: Optional[float], ask: Optional[float], ref_px: Optional[float]) -> Optional[float]:
    b, a, r = _clean_num(bid), _clean_num(ask), _clean_num(ref_px)
    if b is None or a is None or r is None or b <= 0 or a <= 0 or r <= 0 or a < b:
        return None
    return round((a - b) / r * 10000.0, 2)


def deterministic_trade_id(*parts: Any) -> str:
    raw = "|".join(str(p or "").strip() for p in parts)
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return f"tm_{digest}"


def build_daily_row(
    *,
    session: str,
    run_id: str,
    mode: str = "LIVE_PAPER_READONLY_BROAD",
    market_status: Optional[str] = None,
    nifty_spot: Optional[float] = None,
    nifty_prev_close: Optional[float] = None,
    scanner_snap: Optional[Dict[str, Any]] = None,
    india_vix: Optional[float] = None,
    trades_closed: int = 0,
    net_by_sleeve: Optional[Dict[str, float]] = None,
    swing_readonly: Optional[Dict[str, Any]] = None,
    feed_status: Optional[str] = None,
    last_tick_ist: Optional[str] = None,
    is_replay: bool = False,
) -> Dict[str, Any]:
    sc = scanner_snap or {}
    br = sc.get("breadth") or {}
    return {
        "session": session,
        "run_id": run_id,
        "mode": mode,
        "market_status": market_status,
        "nifty_spot": _clean_num(nifty_spot),
        "nifty_prev_close": _clean_num(nifty_prev_close),
        "nifty_15m_pct": _clean_num(sc.get("nifty_15m_pct")),
        "india_vix": _clean_num(india_vix),
        "adv": br.get("adv"),
        "dec": br.get("dec"),
        "median_abs_gap_pct": _clean_num(br.get("median_abs_gap_pct")),
        "median_rvol15": _clean_num(br.get("median_rvol15")),
        "universe_count": sc.get("universe_count"),
        "eligible_count": sc.get("eligible_count"),
        "inplay_count": sc.get("inplay_count"),
        "trades_closed": int(trades_closed),
        "net_by_sleeve": dict(net_by_sleeve or {}),
        "scanner_top": list(sc.get("top_candidates") or []),
        "skip_reason_counts": dict(sc.get("skip_reason_counts") or {}),
        "swing_readonly": dict(swing_readonly or {}),
        "feed_status": feed_status,
        "last_tick_ist": last_tick_ist,
        "is_replay": bool(is_replay),
    }


def build_paper_trade_row(
    *,
    session: str,
    run_id: str,
    sleeve: str,
    data: Dict[str, Any],
    is_replay: bool = False,
) -> Dict[str, Any]:
    fee_rs = _clean_num(data.get("fee_rs")) or 0.0
    net_rs = _clean_num(data.get("net_rs")) or 0.0
    gross_rs = _clean_num(data.get("gross_rs"))
    if gross_rs is None:
        gross_rs = round(net_rs + fee_rs, 2)
    bid = _clean_num(data.get("bid_at_entry"))
    ask = _clean_num(data.get("ask_at_entry"))
    trig = _clean_num(data.get("trigger_px")) or 0.0
    sym = str(data.get("sym") or "")
    entry_t = str(data.get("entry_t") or "")
    return {
        "trade_id": deterministic_trade_id("cash", session, run_id, sleeve, sym, entry_t),
        "session": session,
        "run_id": run_id,
        "sleeve": sleeve,
        "sym": sym,
        "side": str(data.get("side") or "LONG").upper(),
        "qty": max(1, int(data.get("qty") or 1)),
        "entry_t": entry_t,
        "trigger_px": trig,
        "bid_at_entry": bid,
        "ask_at_entry": ask,
        "spread_bp_at_entry": spread_bp_from_quote(bid, ask, trig),
        "entry_fill_px": _clean_num(data.get("entry_fill_px")) or trig,
        "entry_slip_bp": _clean_num(data.get("entry_slip_bp")) or 0.0,
        "stop_px": _clean_num(data.get("stop_px")),
        "exit_t": data.get("exit_t"),
        "exit_fill_px": _clean_num(data.get("exit_fill_px")),
        "exit_reason": data.get("exit_reason"),
        "fee_rs": fee_rs,
        "gross_rs": gross_rs,
        "net_rs": net_rs,
        "mae_bp": _clean_num(data.get("mae_bp")) or 0.0,
        "mfe_bp": _clean_num(data.get("mfe_bp")) or 0.0,
        "is_replay": bool(is_replay),
    }


def build_options_trade_row(
    *,
    session: str,
    run_id: str,
    data: Dict[str, Any],
    is_replay: bool = False,
) -> Dict[str, Any]:
    strategy = str(data.get("strategy") or "")
    entry_ts = data.get("entry_ts")
    exit_ts = data.get("exit_ts")
    fee_rs = _clean_num(data.get("fee_rs")) or 0.0
    net_rs = _clean_num(data.get("net_rs")) or 0.0
    gross_rs = _clean_num(data.get("gross_rs"))
    if gross_rs is None:
        gross_rs = round(net_rs + fee_rs, 2)
    return {
        "trade_id": deterministic_trade_id("opt", session, strategy, entry_ts or "", exit_ts or ""),
        "session": session,
        "run_id": run_id,
        "strategy": strategy,
        "margin_tier": str(data.get("margin_tier") or "OPTIONS"),
        "expiry": data.get("expiry"),
        "entry_ts": entry_ts,
        "exit_ts": exit_ts,
        "reason": data.get("reason"),
        "legs": list(data.get("legs") or []),
        "gross_rs": gross_rs,
        "fee_rs": fee_rs,
        "net_rs": net_rs,
        "is_replay": bool(is_replay),
    }


def build_event_row(rec: Dict[str, Any], *, is_replay: bool = False) -> Dict[str, Any]:
    return {
        "session": rec["session"],
        "run_id": rec.get("run_id", ""),
        "ts_ist": rec["ts_ist"],
        "sleeve": rec.get("sleeve", "system"),
        "event": rec.get("event", "unknown"),
        "data": rec.get("data") or {},
        "is_replay": bool(is_replay),
    }


def _post_json(
    endpoint: str,
    payload: Any,
    *,
    service_key: str,
    prefer: str = "return=minimal",
    timeout: int = 10,
) -> bool:
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False, default=str).encode("utf-8")
    req = request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Content-Type": "application/json",
            "Prefer": prefer,
            "User-Agent": USER_AGENT,
        },
    )
    opener = request.build_opener(NoRedirect(), request.HTTPSHandler(context=_tls_context()))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        # Never print keys, headers, or response bodies.
        code = getattr(exc, "code", "transport")
        raise RuntimeError(f"Supabase POST failed ({code})") from None


class SupabaseSync:
    """Best-effort Supabase PostgREST sync with graceful no-op fallback when unconfigured."""

    def __init__(self, url: str = "", service_key: str = ""):
        self.url = (url or "").strip().rstrip("/")
        self.service_key = (service_key or "").strip()
        self.enabled = bool(self.url and self.service_key)
        self.last_ok_ist: Optional[str] = None
        self.last_error: Optional[str] = None

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "SupabaseSync":
        url, key = get_supabase_creds(env)
        return cls(url=url, service_key=key)

    def _mark_ok(self, ts_ist: str) -> None:
        self.last_ok_ist = ts_ist
        self.last_error = None

    def _mark_err(self, err: str) -> None:
        self.last_error = err[:160]

    def upsert_rows(self, table: str, rows: List[Dict[str, Any]], *, on_conflict: str, ts_ist: str = "") -> bool:
        if not self.enabled or not rows:
            return False
        qs = urlencode({"on_conflict": on_conflict})
        endpoint = f"{self.url}/rest/v1/{table}?{qs}"
        try:
            ok = _post_json(
                endpoint,
                rows,
                service_key=self.service_key,
                prefer="resolution=merge-duplicates,return=minimal",
            )
            if ok and ts_ist:
                self._mark_ok(ts_ist)
            return ok
        except Exception as exc:
            self._mark_err(str(exc))
            raise

    def upsert_daily(self, row: Dict[str, Any], *, ts_ist: str = "") -> bool:
        return self.upsert_rows("flight_recorder_daily", [row], on_conflict="session", ts_ist=ts_ist)

    def upsert_paper_trade(self, row: Dict[str, Any], *, ts_ist: str = "") -> bool:
        return self.upsert_rows("paper_trades", [row], on_conflict="trade_id", ts_ist=ts_ist)

    def upsert_options_trade(self, row: Dict[str, Any], *, ts_ist: str = "") -> bool:
        return self.upsert_rows("options_shadow_trades", [row], on_conflict="trade_id", ts_ist=ts_ist)

    def insert_events(self, rows: List[Dict[str, Any]], *, ts_ist: str = "") -> bool:
        if not self.enabled or not rows:
            return False
        endpoint = f"{self.url}/rest/v1/paper_events"
        try:
            ok = _post_json(endpoint, rows, service_key=self.service_key, prefer="return=minimal")
            if ok and ts_ist:
                self._mark_ok(ts_ist)
            return ok
        except Exception as exc:
            self._mark_err(str(exc))
            raise
