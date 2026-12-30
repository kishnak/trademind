"""CLI runner for TradeMind read-only broad Flight-Recorder (capture-once, replay-backtest, report, scoreboard, run-day)."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, time as walltime
import gzip
import json
import os
from pathlib import Path
import time
from typing import Dict, List, Optional, Tuple
from urllib import request
from urllib.parse import quote

from intraday.market import BENCH, IST
from intraday.upstox import APIClient, NoRedirect, USER_AGENT, _tls_context

from .intraday_paper import (
    DEFAULT_SLIP_BP,
    SLOT_CAPITAL_RS,
    CashPosition,
    build_scanner_snapshot,
    check_oco_trigger,
    check_pdh_pdl_sweep,
    compute_vwap,
    make_fill_price,
    simulate_cash_day,
)
from .options_paper import OptionsShadowLedger, compact_chain_snapshot
from .store import DEFAULT_DIR, FlightRecorder, build_scoreboard, load_swing_readonly
from .supabase_sync import SupabaseSync, build_daily_row

VIX_KEY = "NSE_INDEX|India VIX"
NSE_ALL_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
DEFAULT_NIFTY50 = (
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK",
    "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BEL", "BHARTIARTL",
    "CIPLA", "COALINDIA", "DRREDDY", "EICHERMOT", "ETERNAL",
    "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE", "HEROMOTOCO",
    "HINDALCO", "HINDUNILVR", "ICICIBANK", "INDUSINDBK", "INFY",
    "ITC", "JIOFIN", "JSWSTEEL", "KOTAKBANK", "LT",
    "M&M", "MARUTI", "NESTLEIND", "NTPC", "ONGC",
    "POWERGRID", "RELIANCE", "SBILIFE", "SHRIRAMFIN", "SBIN",
    "SUNPHARMA", "TCS", "TATACONSUM", "TMCV", "TMPV",
    "TECHM", "TITAN", "TRENT", "ULTRACEMCO", "WIPRO",
)


def load_env_safe() -> Dict[str, str]:
    """Load credentials from environment or ~/.config/trademind/.env without printing values."""
    env = dict(os.environ)
    cfg = Path.home() / ".config" / "trademind" / ".env"
    if cfg.exists():
        for line in cfg.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env


def make_readonly_api(env: Dict[str, str]) -> APIClient:
    token = env.get("UPSTOX_ANALYTICS_TOKEN", "")
    if not token:
        raise RuntimeError("Missing UPSTOX_ANALYTICS_TOKEN in env or ~/.config/trademind/.env")
    return APIClient(token, trading=False)


def send_telegram(env: Dict[str, str], text: str) -> bool:
    bt = env.get("TELEGRAM_BOT_TOKEN", "")
    cid = env.get("TELEGRAM_CHAT_ID", "")
    if not bt or not cid:
        return False
    url = f"https://api.telegram.org/bot{bt}/sendMessage"
    body = json.dumps({"chat_id": cid, "text": text[:3900]}).encode("utf-8")
    req = request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    opener = request.build_opener(NoRedirect(), request.HTTPSHandler(context=_tls_context()))
    try:
        with opener.open(req, timeout=10) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def fetch_nearest_nifty_expiry(api: APIClient) -> str:
    rows = api.get(f"/v2/option/contract?instrument_key={quote(BENCH, safe='')}")
    today_iso = datetime.now(IST).date().isoformat()
    exps = sorted({r["expiry"] for r in rows if r.get("expiry") and r["expiry"] >= today_iso})
    if not exps:
        raise RuntimeError("No active NIFTY expiry returned")
    return exps[0]


def fetch_live_option_snapshot(api: APIClient, expiry: str, india_vix: Optional[float]) -> Dict:
    rows = api.get(f"/v2/option/chain?instrument_key={quote(BENCH, safe='')}&expiry_date={expiry}")
    return compact_chain_snapshot(rows, india_vix=india_vix, expiry=expiry, window_pts=500)


def fetch_live_quote_depth(api: APIClient, instrument_key: str) -> Dict:
    """Read-only L1-L5 bid/ask depth snapshot for a single equity instrument."""
    data = api.get(f"/v2/market-quote/quotes?instrument_key={quote(instrument_key, safe='')}")
    if not data:
        return {}
    entry = next(iter(data.values()))
    depth = entry.get("depth", {})
    buys = depth.get("buy", [])[:5]
    sells = depth.get("sell", [])[:5]
    best_bid = float(buys[0]["price"]) if buys and buys[0].get("price") else None
    best_ask = float(sells[0]["price"]) if sells and sells[0].get("price") else None
    ltp = float(entry.get("last_price") or 0.0)
    spread_bp = ((best_ask - best_bid) / ltp * 10000.0) if (best_bid and best_ask and ltp > 0) else None
    return {
        "ltp": ltp,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread_bp": round(spread_bp, 2) if spread_bp is not None else None,
        "buy_qty_top5": sum(int(x.get("quantity") or 0) for x in buys),
        "sell_qty_top5": sum(int(x.get("quantity") or 0) for x in sells),
        "depth_buy": buys,
        "depth_sell": sells,
    }


def fetch_nifty50_keymap() -> Dict[str, str]:
    req = request.Request(NSE_ALL_URL, headers={"User-Agent": USER_AGENT})
    opener = request.build_opener(NoRedirect(), request.HTTPSHandler(context=_tls_context()))
    with opener.open(req, timeout=20) as r:
        rows = json.loads(gzip.decompress(r.read()))
    by_sym = {
        row["trading_symbol"]: row["instrument_key"]
        for row in rows
        if row.get("segment") == "NSE_EQ" and row.get("instrument_type") == "EQ"
    }
    cache_p = Path("local/daily_cache_2022_2026.json")
    if cache_p.exists():
        n50_syms = json.loads(cache_p.read_text(encoding="utf-8"))["meta"]["stocks"]
    else:
        n50_syms = list(DEFAULT_NIFTY50)
    return {s: by_sym[s] for s in n50_syms if s in by_sym}


def _fetch_vix_last(api: APIClient, dates: Optional[Tuple[date, date]] = None) -> Optional[float]:
    """Fetch latest India VIX close via api.get() (Bar.parse restricts segment to EQ/BENCH)."""
    esc = quote(VIX_KEY, safe="")
    if dates is None:
        path = f"/v3/historical-candle/intraday/{esc}/minutes/5"
    else:
        first, last = dates
        path = f"/v3/historical-candle/{esc}/minutes/5/{last}/{first}"
    rows = api.get(path).get("candles", [])
    valid = []
    for r in rows:
        dt = datetime.fromisoformat(r[0]).astimezone(IST)
        if dt.weekday() < 5 and walltime(9, 15) <= dt.time() < walltime(15, 30):
            valid.append((dt, float(r[4])))
    if not valid:
        return None
    valid.sort(key=lambda x: x[0])
    return valid[-1][1]


def _last_vix_and_spot(api: APIClient) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    today = datetime.now(IST).date()
    start = today - timedelta(days=10)
    nf_bars = api.candles(BENCH, (start, today - timedelta(days=1)))
    nf_prev = nf_bars[-1].close / 100.0 if nf_bars else None
    vx_prev = None
    try:
        vx_prev = _fetch_vix_last(api, (start, today - timedelta(days=1)))
    except Exception:
        pass
    nf_spot = nf_prev
    vx_now = vx_prev
    try:
        ni = api.candles(BENCH)
        if ni:
            nf_spot = ni[-1].close / 100.0
    except Exception:
        pass
    try:
        vi = _fetch_vix_last(api)
        if vi is not None:
            vx_now = vi
    except Exception:
        pass
    return nf_spot, nf_prev, vx_now, vx_prev


def cmd_capture_once(args: argparse.Namespace) -> int:
    env = load_env_safe()
    api = make_readonly_api(env)
    today_iso = datetime.now(IST).date().isoformat()
    rec = FlightRecorder(today_iso, base_dir=Path(args.out_dir))
    swing_snap = load_swing_readonly()

    try:
        mkt = api.get("/v2/market/status/NSE")
        mkt_status = f"{mkt.get('exchange')}:{mkt.get('status')}"
    except Exception as exc:
        mkt_status = f"error:{exc}"
        rec.log("error", {"msg": str(exc)}, sleeve="system")

    nf_spot, nf_prev, vx_now, _vx_prev = _last_vix_and_spot(api)
    rec.log("session_open", {
        "mode": "CAPTURE_ONCE_READONLY",
        "market_status": mkt_status,
        "nifty_spot": nf_spot,
        "nifty_prev_close": nf_prev,
        "india_vix": vx_now,
        "active_sleeves": [
            "p1_oco", "p1_chase_open", "b1_d3_d2", "d3_gapup_fade", "orb15_all50_blind",
            "vwap_pullback_inplay", "pdh_pdl_sweep", "options_shadow_8", "swing_readonly",
        ],
        "swing_readonly": swing_snap,
    })

    try:
        expiry = fetch_nearest_nifty_expiry(api)
        opt_snap = fetch_live_option_snapshot(api, expiry, vx_now)
        rec.log("options_snapshot", opt_snap, sleeve="options_shadow")
    except Exception as exc:
        rec.log("error", {"msg": f"option_chain: {exc}"}, sleeve="options_shadow")

    try:
        qd = fetch_live_quote_depth(api, "NSE_EQ|INE062A01020")
        rec.log("quote_depth", {"sym": "SBIN", **qd}, sleeve="p1_oco")
    except Exception as exc:
        rec.log("error", {"msg": f"quote_depth: {exc}"}, sleeve="p1_oco")

    report_path = rec.write_report()
    print(f"Captured NDJSON: {rec.path}")
    print(f"Generated report: {report_path}")
    return 0


def _load_hist_year_data(target_date: str):
    yr = target_date[:4]
    if yr == "2026":
        paths = [Path("local/nifty50_5m_h1_2026.json"), Path("local/nifty50_5m_6m.json")]
    else:
        paths = [Path(f"local/nifty50_5m_{yr}.json")]
    merged: Dict[str, Dict[str, Dict[str, List[float]]]] = {}
    for p in paths:
        if not p.exists():
            raise FileNotFoundError(f"Missing cached file {p}")
        for sym, days_map in json.loads(p.read_text(encoding="utf-8"))["days_data"].items():
            merged.setdefault(sym, {}).update(days_map)
    nf_days = sorted(d for d in merged["NIFTY50"] if len(merged["NIFTY50"][d]) >= 60)
    if target_date not in nf_days:
        raise ValueError(f"Date {target_date} not found in cached data")
    idx = nf_days.index(target_date)
    if idx < 10:
        raise ValueError(f"Need >=10 prior days before {target_date} for RVOL15m")
    prev_day = nf_days[idx - 1]
    prior_10 = nf_days[idx - 10 : idx]

    universe_bars: Dict[str, Dict[str, List[float]]] = {}
    prev_closes: Dict[str, float] = {}
    prev_highs: Dict[str, float] = {}
    prev_lows: Dict[str, float] = {}
    hist_vol15: Dict[str, List[float]] = {}
    for sym in sorted(s for s in merged if s != "NIFTY50"):
        if target_date in merged[sym]:
            universe_bars[sym] = merged[sym][target_date]
        pb = merged[sym].get(prev_day, {})
        if pb:
            prev_closes[sym] = float(pb.get("15:10", pb[max(pb)])[3])
            prev_highs[sym] = float(max(v[1] for v in pb.values()))
            prev_lows[sym] = float(min(v[2] for v in pb.values()))
        pvs = []
        for pd in prior_10:
            db = merged[sym].get(pd, {})
            if all(t in db for t in ("09:15", "09:20", "09:25")):
                pvs.append(sum(float(db[t][4]) for t in ("09:15", "09:20", "09:25")))
        hist_vol15[sym] = pvs
    return universe_bars, prev_closes, prev_highs, prev_lows, hist_vol15, merged["NIFTY50"][target_date]


def cmd_replay_backtest(args: argparse.Namespace) -> int:
    target = args.date
    universe_bars, prev_closes, prev_highs, prev_lows, hist_vol15, nifty_bars = _load_hist_year_data(target)
    rec = FlightRecorder(target, base_dir=Path(args.out_dir), run_id=f"replay_{target}")
    if rec.path.exists():
        rec.path.unlink()

    vx_map = {}
    vx_p = Path("local/india_vix_daily_2022_2026.json")
    if vx_p.exists():
        vx_map = {r[0][:10]: float(r[4]) for r in json.loads(vx_p.read_text(encoding="utf-8"))}

    rec.log("session_open", {
        "mode": "HISTORICAL_REPLAY_DRYRUN",
        "market_status": "REPLAY",
        "nifty_spot": float(nifty_bars["09:15"][0]) if "09:15" in nifty_bars else None,
        "nifty_prev_close": None,
        "india_vix": vx_map.get(target),
        "active_sleeves": [
            "p1_oco", "p1_chase_open", "b1_d3_d2", "d3_gapup_fade",
            "orb15_all50_blind", "vwap_pullback_inplay", "pdh_pdl_sweep", "swing_readonly",
        ],
        "swing_readonly": load_swing_readonly(),
    })

    snap, positions = simulate_cash_day(
        universe_bars, prev_closes, hist_vol15, nifty_bars,
        prev_highs=prev_highs, prev_lows=prev_lows, slip_bp=args.slip_bp,
    )
    rec.log("scanner_snapshot", snap, sleeve="scanner")
    for pos in positions:
        rec.log("paper_fill", pos.to_fill_dict(), sleeve=pos.sleeve)
        rec.log("paper_exit", pos.to_exit_dict(), sleeve=pos.sleeve)
        rec.log("bar_window", {"sym": pos.sym, "bars": pos.bar_window}, sleeve=pos.sleeve)

    totals: Dict[str, float] = {}
    for p in positions:
        totals[p.sleeve] = round(totals.get(p.sleeve, 0.0) + p.net_rs, 2)
    rec.log("eod_summary", {"trades": len(positions), "net_by_sleeve": totals, "slip_bp_assumed": args.slip_bp})
    report_path = rec.write_report()
    print(f"Replayed {target}: {len(positions)} trades across sleeves | net_by_sleeve={totals}")
    print(f"NDJSON: {rec.path}")
    print(f"Report: {report_path}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    rec = FlightRecorder(args.date, base_dir=Path(args.out_dir))
    if not rec.path.exists():
        print(f"No NDJSON found at {rec.path}")
        return 1
    report_path = rec.write_report()
    print(f"Report rebuilt: {report_path}")
    return 0


def cmd_scoreboard(args: argparse.Namespace) -> int:
    sb = build_scoreboard(Path(args.out_dir), include_replay=args.include_replay)
    print(f"Sessions included ({len(sb['sessions'])}): {sb['sessions']}")
    if not sb["rows"]:
        print("No closed trades yet.")
        return 0
    print(f"{'Strategy':<28} {'Tier':<19} {'Tr':>3} {'WR%':>5} {'PF':>5} {'SlipBp':>6} {'Fees':>8} {'Net₹':>9} {'MaxDD':>8} {'GDay':>6} {'Status'}")
    for r in sb["rows"]:
        sl = f"{r['avg_slip_bp']:+.1f}" if r["avg_slip_bp"] is not None else "n/a"
        print(
            f"{r['strategy']:<28} {r['tier']:<19} {r['trades']:>3} {r['wr_pct']:>5.1f} {r['pf']:>5.2f} "
            f"{sl:>6} {r['fees_rs']:>8.0f} {r['net_rs']:>+9.0f} {r['max_dd_rs']:>8.0f} {r['green_days']:>6} {r['status']}"
        )
    return 0


def _bars_from_candles(api: APIClient, key: str, dates: Optional[Tuple[date, date]] = None) -> Dict[str, List[float]]:
    out: Dict[str, List[float]] = {}
    for b in api.candles(key, dates):
        t = b.start.astimezone(IST).strftime("%H:%M")
        out[t] = [b.open / 100.0, b.high / 100.0, b.low / 100.0, b.close / 100.0, int(b.volume)]
    return out


def cmd_run_day(args: argparse.Namespace) -> int:
    """Live READ-ONLY market-hours loop (09:15..15:25 IST) running 7 cash + 8 options shadow sleeves."""
    env = load_env_safe()
    api = make_readonly_api(env)
    now = datetime.now(IST)
    today = now.date()
    today_iso = today.isoformat()
    rec = FlightRecorder(today_iso, base_dir=Path(args.out_dir))
    opt_ledger = OptionsShadowLedger(Path(args.out_dir) / "options_state.json")
    keymap = fetch_nifty50_keymap()

    nf_spot, nf_prev, vx_now, _ = _last_vix_and_spot(api)
    expiry = fetch_nearest_nifty_expiry(api)
    rec.log("session_open", {
        "mode": "LIVE_PAPER_READONLY_BROAD",
        "market_status": "PENDING_OPEN",
        "nifty_spot": nf_spot,
        "nifty_prev_close": nf_prev,
        "india_vix": vx_now,
        "nearest_expiry": expiry,
        "universe_loaded": len(keymap),
        "active_sleeves": [
            "p1_oco", "p1_chase_open", "b1_d3_d2", "d3_gapup_fade", "orb15_all50_blind",
            "vwap_pullback_inplay", "pdh_pdl_sweep",
            "opt_short_straddle_sl25", "opt_short_straddle_sl50", "opt_short_strangle_150_sl30",
            "opt_iron_fly_200_sl30", "opt_long_straddle_nosl", "opt_orb15_buy_atm",
            "opt_weekly_ic_300_500_sl2x", "opt_weekly_bps_150_350",
            "swing_readonly",
        ],
        "swing_readonly": load_swing_readonly(),
    })

    prev_closes: Dict[str, float] = {}
    prev_highs: Dict[str, float] = {}
    prev_lows: Dict[str, float] = {}
    hist_vol15: Dict[str, List[float]] = {}
    start_hist = today - timedelta(days=20)
    end_hist = today - timedelta(days=1)
    for sym, key in keymap.items():
        try:
            by_d: Dict[str, Dict[str, List[float]]] = {}
            for b in api.candles(key, (start_hist, end_hist)):
                dt = b.start.astimezone(IST)
                by_d.setdefault(dt.strftime("%Y-%m-%d"), {})[dt.strftime("%H:%M")] = [
                    b.open / 100.0, b.high / 100.0, b.low / 100.0, b.close / 100.0, int(b.volume)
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
            rec.log("error", {"msg": f"preload {sym}: {exc}"}, sleeve="scanner")

    rec.log("heartbeat", {"stage": "preload_done", "syms_with_hist": len(prev_closes)})

    scanned = False
    wls: Dict[str, list] = {}
    triggered: Dict[str, set] = {k: set() for k in ("p1_oco", "p1_chase_open", "vwap_pullback_inplay", "pdh_pdl_sweep")}
    active_pos: List[CashPosition] = []
    orb_opt_done = False
    last_opt_log = 0.0
    poll_s = max(int(args.poll_seconds), 30)

    def _open_cash(sleeve: str, sym: str, side: int, t_str: str, trig: float, stop: float) -> None:
        qd = fetch_live_quote_depth(api, keymap[sym])
        rec.log("quote_depth", {"sym": sym, "stage": "entry", **qd}, sleeve=sleeve)
        fill, sb = make_fill_price(trig, side, bid=qd.get("best_bid"), ask=qd.get("best_ask"))
        qty = int(SLOT_CAPITAL_RS // fill)
        if qty >= 1:
            pos = CashPosition(sleeve, sym, side, qty, t_str, trig, fill, stop, sb, qd.get("best_bid"), qd.get("best_ask"))
            active_pos.append(pos)
            rec.log("paper_fill", pos.to_fill_dict(), sleeve=sleeve)

    while True:
        now = datetime.now(IST)
        hm = now.strftime("%H:%M")
        if hm >= "15:25":
            break
        if hm < "09:15":
            time.sleep(min(poll_s, 30))
            continue

        # 1. Options shadow suite (ALL 8 strategies from 1 chain call)
        opt_snap: Optional[Dict] = None
        try:
            vx_live = vx_now
            try:
                vi = _fetch_vix_last(api)
                if vi is not None:
                    vx_live = vi
            except Exception:
                pass
            opt_snap = fetch_live_option_snapshot(api, expiry, vx_live)
            if time.time() - last_opt_log >= 900 or hm in ("09:20", "09:30", "15:10", "15:15"):
                rec.log("options_snapshot", opt_snap, sleeve="options_shadow")
                last_opt_log = time.time()
            if "09:20" <= hm < "15:05":
                for p in opt_ledger.open_intraday_suite(opt_snap, now.isoformat(timespec="seconds")):
                    rec.log("options_fill", p, sleeve=p["strategy"])
            if "09:30" <= hm < "15:05":
                for p in opt_ledger.open_weekly_suite(opt_snap, now.isoformat(timespec="seconds")):
                    rec.log("options_fill", p, sleeve=p["strategy"])
            for c_opt in opt_ledger.update_all(
                opt_snap, now.isoformat(timespec="seconds"),
                force_intraday=(hm >= "15:15"),
                force_weekly=(expiry == today_iso and hm >= "15:15"),
            ):
                rec.log("options_exit", c_opt, sleeve=c_opt["strategy"])
        except Exception as exc:
            rec.log("error", {"msg": f"options_loop: {exc}"}, sleeve="options_shadow")

        # 2. 09:30 broad scanner + blind sleeves
        if hm >= "09:30" and not scanned:
            try:
                nf_today = _bars_from_candles(api, BENCH)
                univ_today: Dict[str, Dict[str, List[float]]] = {}
                for sym, key in keymap.items():
                    try:
                        univ_today[sym] = _bars_from_candles(api, key)
                    except Exception:
                        pass
                snap, wls = build_scanner_snapshot(
                    univ_today, prev_closes, hist_vol15, nf_today,
                    prev_highs=prev_highs, prev_lows=prev_lows,
                )
                rec.log("scanner_snapshot", snap, sleeve="scanner")
                for sl_name in ("b1_d3_d2", "d3_gapup_fade", "orb15_all50_blind"):
                    for c in wls[sl_name]:
                        trig = float(univ_today.get(c.sym, {}).get("09:30", [c.c25])[0])
                        _open_cash(sl_name, c.sym, c.dir15, hm, trig, c.l15 if c.dir15 == 1 else c.h15)
                scanned = True
            except Exception as exc:
                rec.log("error", {"msg": f"scanner: {exc}"}, sleeve="scanner")

        # 3. Nifty ORB-15m option buyer control (09:30..11:00)
        if scanned and not orb_opt_done and opt_snap and "09:30" <= hm <= "11:00":
            try:
                nf_bars = _bars_from_candles(api, BENCH)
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
                            rec.log("options_fill", opened_orb, sleeve="opt_orb15_buy_atm")
                        orb_opt_done = True
                        break
            except Exception as exc:
                rec.log("error", {"msg": f"orb_opt: {exc}"}, sleeve="opt_orb15_buy_atm")

        # 4. Dynamic intraday cash watchers (P1 OCO, P1 Chase, VWAP Pullback, PDH/PDL Sweep)
        if scanned and "09:30" <= hm <= "12:00":
            # P1 OCO & P1 Chase
            if hm <= "11:00":
                for c in wls.get("p1_oco", []):
                    if c.sym in triggered["p1_oco"]:
                        continue
                    try:
                        bars = _bars_from_candles(api, keymap[c.sym])
                        cand_times = [t for t in sorted(bars) if "09:30" <= t <= "11:00"]
                        for ti, bt in enumerate(cand_times):
                            side, trig, stop = check_oco_trigger(bars[bt], c.h15, c.l15)
                            if side == 0:
                                if bars[bt][1] >= c.h15 and bars[bt][2] <= c.l15:
                                    triggered["p1_oco"].add(c.sym)
                                    triggered["p1_chase_open"].add(c.sym)
                                    rec.log("order_skip", {"sym": c.sym, "reason": "ambiguous_both_sides_bar", "t": bt}, sleeve="p1_oco")
                                    break
                                continue
                            triggered["p1_oco"].add(c.sym)
                            _open_cash("p1_oco", c.sym, side, bt, trig, stop)
                            # Chase control on next 5m bar open once it exists
                            if ti + 1 < len(cand_times):
                                nt = cand_times[ti + 1]
                                triggered["p1_chase_open"].add(c.sym)
                                _open_cash("p1_chase_open", c.sym, side, nt, float(bars[nt][0]), stop)
                            break
                    except Exception as exc:
                        rec.log("error", {"msg": f"p1_watch {c.sym}: {exc}"}, sleeve="p1_oco")

            # VWAP pullback in-play
            for c in wls.get("vwap_pullback_inplay", []):
                if c.sym in triggered["vwap_pullback_inplay"]:
                    continue
                try:
                    bars = _bars_from_candles(api, keymap[c.sym])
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
                    rec.log("error", {"msg": f"vwap_watch {c.sym}: {exc}"}, sleeve="vwap_pullback_inplay")

            # PDH/PDL liquidity sweep (max 2)
            if len(triggered["pdh_pdl_sweep"]) < 2:
                for c in wls.get("pdh_pdl_sweep", []):
                    if len(triggered["pdh_pdl_sweep"]) >= 2:
                        break
                    if c.sym in triggered["pdh_pdl_sweep"]:
                        continue
                    try:
                        bars = _bars_from_candles(api, keymap[c.sym])
                        ts = [t for t in sorted(bars) if "09:20" <= t <= "12:00"]
                        for ti in range(len(ts) - 1):
                            sd, stop = check_pdh_pdl_sweep(bars[ts[ti]], c.pdh, c.pdl)
                            if sd != 0:
                                nt = ts[ti + 1]
                                triggered["pdh_pdl_sweep"].add(c.sym)
                                _open_cash("pdh_pdl_sweep", c.sym, sd, nt, float(bars[nt][0]), stop)
                                break
                    except Exception as exc:
                        rec.log("error", {"msg": f"sweep_watch {c.sym}: {exc}"}, sleeve="pdh_pdl_sweep")

        # 5. Manage open cash positions with live quote depth
        for pos in active_pos:
            if pos.closed:
                continue
            try:
                qd = fetch_live_quote_depth(api, keymap[pos.sym])
                ltp = qd.get("ltp") or 0.0
                if ltp <= 0:
                    continue
                pos.update_excursion(ltp, ltp)
                hit_stop = (pos.side == 1 and ltp <= pos.stop_px) or (pos.side == -1 and ltp >= pos.stop_px)
                if hit_stop or hm >= "15:10":
                    exit_fill, _ = make_fill_price(ltp, -pos.side, bid=qd.get("best_bid"), ask=qd.get("best_ask"))
                    rec.log("quote_depth", {"sym": pos.sym, "stage": "exit", **qd}, sleeve=pos.sleeve)
                    rec.log("paper_exit", pos.close(hm, exit_fill, "stop" if hit_stop else "eod_1510"), sleeve=pos.sleeve)
                    bars = _bars_from_candles(api, keymap[pos.sym])
                    bw = [{"t": t, "o": v[0], "h": v[1], "l": v[2], "c": v[3], "v": v[4]} for t, v in sorted(bars.items())]
                    rec.log("bar_window", {"sym": pos.sym, "bars": bw}, sleeve=pos.sleeve)
            except Exception as exc:
                rec.log("error", {"msg": f"manage {pos.sym}: {exc}"}, sleeve=pos.sleeve)

        time.sleep(poll_s)

    totals: Dict[str, float] = {}
    for p in active_pos:
        if p.closed:
            totals[p.sleeve] = round(totals.get(p.sleeve, 0.0) + p.net_rs, 2)
    summary = {
        "session": today_iso,
        "trades_closed": sum(1 for p in active_pos if p.closed),
        "net_by_sleeve": totals,
        "swing_readonly": load_swing_readonly(),
    }
    rec.log("eod_summary", summary)
    report_path = rec.write_report()
    sb_sync = SupabaseSync.from_env(env)
    if sb_sync.enabled:
        try:
            row = build_daily_row(
                session=today_iso,
                run_id=rec.run_id,
                nifty_spot=nf_spot,
                nifty_prev_close=nf_prev,
                india_vix=vx_now,
                trades_closed=summary["trades_closed"],
                net_by_sleeve=totals,
                swing_readonly=summary["swing_readonly"],
                feed_status="EOD_COMPLETE",
                last_tick_ist=datetime.now(IST).isoformat(timespec="seconds"),
                is_replay=False,
            )
            sb_sync.upsert_daily(row, ts_ist=datetime.now(IST).isoformat(timespec="seconds"))
        except Exception as exc:
            rec.log("error", {"msg": f"supabase_push: {exc}"}, sleeve="system")
    if args.telegram:
        send_telegram(env, f"TradeMind Broad Flight-Recorder {today_iso}\nClosed: {summary['trades_closed']}\nNet: {totals}")
    print(f"Day complete. NDJSON: {rec.path} | Report: {report_path}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import run_serve

    env = load_env_safe()
    out_dir = Path(args.out_dir or env.get("PAPER_OUT_DIR") or str(DEFAULT_DIR))
    port = int(args.port or env.get("PORT") or 10000)
    poll_seconds = int(args.poll_seconds or env.get("POLL_SECONDS") or 60)
    helpers = {
        "telegram_fn": send_telegram,
        "api_factory": make_readonly_api,
        "keymap_fn": fetch_nifty50_keymap,
        "vix_spot_fn": _last_vix_and_spot,
        "vix_last_fn": _fetch_vix_last,
        "expiry_fn": fetch_nearest_nifty_expiry,
        "opt_snap_fn": fetch_live_option_snapshot,
        "quote_fn": fetch_live_quote_depth,
        "bars_fn": _bars_from_candles,
    }
    return run_serve(env=env, out_dir=out_dir, port=port, poll_seconds=poll_seconds, helpers=helpers)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="TradeMind broad read-only Flight-Recorder")
    sub = p.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("capture-once", help="Take one immediate live read-only snapshot")
    p1.add_argument("--out-dir", default=str(DEFAULT_DIR))
    p1.set_defaults(fn=cmd_capture_once)

    p2 = sub.add_parser("replay-backtest", help="Replay one cached historical day across all 7 cash sleeves")
    p2.add_argument("--date", required=True)
    p2.add_argument("--slip-bp", type=float, default=DEFAULT_SLIP_BP)
    p2.add_argument("--out-dir", default=str(DEFAULT_DIR))
    p2.set_defaults(fn=cmd_replay_backtest)

    p3 = sub.add_parser("report", help="Rebuild Markdown replay report from NDJSON")
    p3.add_argument("--date", required=True)
    p3.add_argument("--out-dir", default=str(DEFAULT_DIR))
    p3.set_defaults(fn=cmd_report)

    p4 = sub.add_parser("scoreboard", help="Print cumulative multi-day strategy scoreboard")
    p4.add_argument("--out-dir", default=str(DEFAULT_DIR))
    p4.add_argument("--include-replay", action="store_true")
    p4.set_defaults(fn=cmd_scoreboard)

    p5 = sub.add_parser("run-day", help="Run full live 09:15-15:25 IST read-only paper loop (7 cash + 8 options)")
    p5.add_argument("--poll-seconds", type=int, default=60)
    p5.add_argument("--out-dir", default=str(DEFAULT_DIR))
    p5.add_argument("--telegram", action="store_true")
    p5.set_defaults(fn=cmd_run_day)

    p6 = sub.add_parser("serve", help="Run Render Free HTTP server (/health, /status, /export.csv) + Mon-Fri scheduler")
    p6.add_argument("--port", type=int, default=0)
    p6.add_argument("--poll-seconds", type=int, default=0)
    p6.add_argument("--out-dir", default="")
    p6.set_defaults(fn=cmd_serve)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.fn(args))
