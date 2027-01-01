"""Broad read-only Nifty 50 options shadow tracker using REAL live /v2/option/chain bid/ask quotes."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

LOT_SIZE = 65


def option_order_fee(premium_rs: float, is_sell: bool) -> float:
    """Upstox 2026 forward F&O fee (Budget 2026 STT 0.15% on sell premium)."""
    brok = 20.0
    exch = premium_rs * 0.0003553
    sebi = premium_rs * 0.000001
    stt = premium_rs * 0.0015 if is_sell else 0.0
    stamp = premium_rs * 0.00003 if not is_sell else 0.0
    gst = 0.18 * (brok + exch + sebi)
    return brok + exch + sebi + stt + stamp + gst


def compact_chain_snapshot(rows: List[Dict], *, india_vix: Optional[float] = None, expiry: str = "", window_pts: int = 500) -> Dict:
    """Extract compact ATM +/- window_pts chain snapshot with real bid/ask, IV, delta, OI."""
    if not rows:
        return {"present": False}
    spot = float(rows[0].get("underlying_spot_price") or 0.0)
    atm_row = min(rows, key=lambda r: abs(float(r["strike_price"]) - spot))
    atm_k = float(atm_row["strike_price"])
    strikes = []
    for r in rows:
        k = float(r["strike_price"])
        if abs(k - atm_k) > window_pts:
            continue
        ce_m = r.get("call_options", {}).get("market_data", {})
        ce_g = r.get("call_options", {}).get("option_greeks", {})
        pe_m = r.get("put_options", {}).get("market_data", {})
        pe_g = r.get("put_options", {}).get("option_greeks", {})
        strikes.append({
            "k": k,
            "ce": {"ltp": ce_m.get("ltp"), "bid": ce_m.get("bid_price"), "ask": ce_m.get("ask_price"),
                   "oi": ce_m.get("oi"), "vol": ce_m.get("volume"), "iv": ce_g.get("iv"), "delta": ce_g.get("delta")},
            "pe": {"ltp": pe_m.get("ltp"), "bid": pe_m.get("bid_price"), "ask": pe_m.get("ask_price"),
                   "oi": pe_m.get("oi"), "vol": pe_m.get("volume"), "iv": pe_g.get("iv"), "delta": pe_g.get("delta")},
        })
    strikes.sort(key=lambda x: x["k"])
    atm_ce = atm_row.get("call_options", {})
    atm_pe = atm_row.get("put_options", {})
    return {
        "present": True,
        "spot": round(spot, 2),
        "expiry": expiry,
        "india_vix": round(india_vix, 2) if india_vix is not None else None,
        "atm_strike": atm_k,
        "atm_ce_bid": atm_ce.get("market_data", {}).get("bid_price"),
        "atm_ce_ask": atm_ce.get("market_data", {}).get("ask_price"),
        "atm_ce_iv": atm_ce.get("option_greeks", {}).get("iv"),
        "atm_pe_bid": atm_pe.get("market_data", {}).get("bid_price"),
        "atm_pe_ask": atm_pe.get("market_data", {}).get("ask_price"),
        "atm_pe_iv": atm_pe.get("option_greeks", {}).get("iv"),
        "strikes": strikes,
    }


def _find_leg_quote(snap: Dict, strike: float, opt_type: str) -> Optional[Dict]:
    for row in snap.get("strikes", []):
        if abs(row["k"] - strike) < 1e-6:
            return row.get(opt_type)
    return None


def _fill_px(q: Dict, is_buy: bool) -> Optional[float]:
    px = q.get("ask" if is_buy else "bid")
    if px is None or px <= 0:
        px = q.get("ltp")
    return float(px) if px and px > 0 else None


class OptionsShadowLedger:
    """
    Broad shadow Nifty options ledger using REAL live bid/ask fills (sell@bid, buy@ask):
      Intraday (09:20 -> 15:15, or ORB 09:30 -> 15:10):
        1. opt_short_straddle_sl25    (SHADOW_1.5L_MARGIN)
        2. opt_short_straddle_sl50    (SHADOW_1.5L_MARGIN)
        3. opt_short_strangle_150_sl30 (SHADOW_1.2L_MARGIN)
        4. opt_iron_fly_200_sl30      (SHADOW_50K_MARGIN)
        5. opt_long_straddle_nosl     (FITS_1L_LOW_DTE — buyer VRP/theta control)
        6. opt_orb15_buy_atm          (FITS_1L_BUYER — directional buyer control)
      Weekly (carried across days via JSON state):
        7. opt_weekly_ic_300_500_sl2x (SHADOW_50K_MARGIN)
        8. opt_weekly_bps_150_350     (SHADOW_45K_MARGIN)
    """

    def __init__(self, state_path: Path = Path("local/flight_recorder/options_state.json")):
        self.state_path = Path(state_path)
        self.state = self._load()

    def _load(self) -> Dict:
        if self.state_path.exists():
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if "positions" in data:
                return data
        return {"positions": {}}

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def _open_spec(self, key: str, strategy: str, margin_tier: str, snap: Dict, ts_ist: str, spec: List, *, sl_mode: str = "none", sl_pct: float = 0.25, extra: Optional[Dict] = None) -> Optional[Dict]:
        pos_map = self.state["positions"]
        if key in pos_map and pos_map[key] is not None:
            return None
        legs = []
        net_credit = 0.0
        for strike, tp, qty in spec:
            q = _find_leg_quote(snap, strike, tp)
            if not q:
                return None
            px = _fill_px(q, is_buy=(qty > 0))
            if not px:
                return None
            legs.append({"strike": strike, "type": tp, "qty": qty, "entry_px": px, "exit_px": None, "stopped": False})
            net_credit += (-qty) * LOT_SIZE * px
        pos = {
            "key": key,
            "strategy": strategy,
            "margin_tier": margin_tier,
            "expiry": snap.get("expiry"),
            "entry_ts": ts_ist,
            "entry_credit_rs": round(net_credit, 2),
            "sl_mode": sl_mode,
            "sl_pct": sl_pct,
            "legs": legs,
            **(extra or {}),
        }
        pos_map[key] = pos
        self.save()
        return pos

    def open_intraday_suite(self, snap: Dict, ts_ist: str) -> List[Dict]:
        atm = snap.get("atm_strike")
        if not atm:
            return []
        opened = []
        defs = [
            ("ss25", "opt_short_straddle_sl25", "SHADOW_1.5L_MARGIN", [(atm, "ce", -1), (atm, "pe", -1)], "leg_short", 0.25),
            ("ss50", "opt_short_straddle_sl50", "SHADOW_1.5L_MARGIN", [(atm, "ce", -1), (atm, "pe", -1)], "leg_short", 0.50),
            ("strg150", "opt_short_strangle_150_sl30", "SHADOW_1.2L_MARGIN", [(atm + 150, "ce", -1), (atm - 150, "pe", -1)], "leg_short", 0.30),
            ("ifly200", "opt_iron_fly_200_sl30", "SHADOW_50K_MARGIN", [(atm, "ce", -1), (atm, "pe", -1), (atm + 200, "ce", 1), (atm - 200, "pe", 1)], "leg_short", 0.30),
            ("lstraddle", "opt_long_straddle_nosl", "FITS_1L_LOW_DTE", [(atm, "ce", 1), (atm, "pe", 1)], "none", 0.0),
        ]
        for k, nm, tier, spec, sm, sp in defs:
            p = self._open_spec(k, nm, tier, snap, ts_ist, spec, sl_mode=sm, sl_pct=sp)
            if p:
                opened.append(p)
        return opened

    def open_weekly_suite(self, snap: Dict, ts_ist: str) -> List[Dict]:
        atm = snap.get("atm_strike")
        if not atm:
            return []
        opened = []
        defs = [
            ("wk_ic", "opt_weekly_ic_300_500_sl2x", "SHADOW_50K_MARGIN", [(atm + 300, "ce", -1), (atm + 500, "ce", 1), (atm - 300, "pe", -1), (atm - 500, "pe", 1)], "comb_2x", 0.0),
            ("wk_bps", "opt_weekly_bps_150_350", "SHADOW_45K_MARGIN", [(atm - 150, "pe", -1), (atm - 350, "pe", 1)], "none", 0.0),
        ]
        for k, nm, tier, spec, sm, sp in defs:
            p = self._open_spec(k, nm, tier, snap, ts_ist, spec, sl_mode=sm, sl_pct=sp)
            if p:
                opened.append(p)
        return opened

    def open_orb_option(self, snap: Dict, ts_ist: str, direction: int, sl_spot: float) -> Optional[Dict]:
        atm = snap.get("atm_strike")
        if not atm or direction not in (1, -1):
            return None
        tp = "ce" if direction == 1 else "pe"
        return self._open_spec(
            "orb_buy", "opt_orb15_buy_atm", "FITS_1L_BUYER", snap, ts_ist, [(atm, tp, 1)],
            sl_mode="spot", extra={"direction": direction, "sl_spot": sl_spot},
        )

    def update_all(self, snap: Dict, ts_ist: str, *, force_intraday: bool = False, force_weekly: bool = False) -> List[Dict]:
        closed: List[Dict] = []
        pos_map = self.state["positions"]
        spot = float(snap.get("spot") or 0.0)
        for key in list(pos_map):
            pos = pos_map[key]
            if not pos:
                continue
            is_weekly = key.startswith("wk_")
            force_exit = force_weekly if is_weekly else force_intraday
            sm = pos.get("sl_mode", "none")

            if sm == "leg_short":
                changed = False
                for lg in pos["legs"]:
                    if lg["stopped"] or lg["qty"] >= 0:
                        continue
                    q = _find_leg_quote(snap, lg["strike"], lg["type"])
                    ask = _fill_px(q, is_buy=True) if q else None
                    if ask and (force_exit or ask >= lg["entry_px"] * (1.0 + pos.get("sl_pct", 0.25))):
                        lg["exit_px"] = ask
                        lg["stopped"] = True
                        changed = True
                # Close protective long wings whenever forced or all short legs stopped
                shorts_done = all(lg["stopped"] for lg in pos["legs"] if lg["qty"] < 0)
                if force_exit or shorts_done:
                    ready = True
                    for lg in pos["legs"]:
                        if lg["stopped"]:
                            continue
                        q = _find_leg_quote(snap, lg["strike"], lg["type"])
                        px = _fill_px(q, is_buy=(lg["qty"] < 0)) if q else None
                        if px:
                            lg["exit_px"] = px
                            lg["stopped"] = True
                        else:
                            ready = False
                    if ready:
                        reason = "eod_1515" if force_exit else f"sl_{int(pos.get('sl_pct',0.25)*100)}_legs"
                        closed.append(_settle_legs(pos, ts_ist, reason))
                        pos_map[key] = None
                        self.save()
                        continue
                if changed:
                    self.save()

            elif sm == "comb_2x":
                cur_pxs = []
                close_cost = 0.0
                for lg in pos["legs"]:
                    q = _find_leg_quote(snap, lg["strike"], lg["type"])
                    px = _fill_px(q, is_buy=(lg["qty"] < 0)) if q else None
                    if not px:
                        cur_pxs = []
                        break
                    cur_pxs.append(px)
                    close_cost += (-lg["qty"]) * LOT_SIZE * px
                if cur_pxs and (force_exit or (pos["entry_credit_rs"] > 0 and close_cost >= 2.0 * pos["entry_credit_rs"])):
                    for lg, px in zip(pos["legs"], cur_pxs):
                        lg["exit_px"] = px
                        lg["stopped"] = True
                    closed.append(_settle_legs(pos, ts_ist, "expiry_1515" if force_exit else "sl_2x_credit"))
                    pos_map[key] = None
                    self.save()

            elif sm == "spot":
                d = pos.get("direction", 1)
                sl_s = pos.get("sl_spot", 0.0)
                hit = spot > 0 and ((d == 1 and spot <= sl_s) or (d == -1 and spot >= sl_s))
                if force_exit or hit:
                    lg = pos["legs"][0]
                    q = _find_leg_quote(snap, lg["strike"], lg["type"])
                    px = _fill_px(q, is_buy=False) if q else None
                    if px:
                        lg["exit_px"] = px
                        lg["stopped"] = True
                        closed.append(_settle_legs(pos, ts_ist, "spot_sl" if hit else "eod_1510"))
                        pos_map[key] = None
                        self.save()

            elif force_exit:
                ready = True
                for lg in pos["legs"]:
                    if lg["stopped"]:
                        continue
                    q = _find_leg_quote(snap, lg["strike"], lg["type"])
                    px = _fill_px(q, is_buy=(lg["qty"] < 0)) if q else None
                    if px:
                        lg["exit_px"] = px
                        lg["stopped"] = True
                    else:
                        ready = False
                if ready:
                    closed.append(_settle_legs(pos, ts_ist, "expiry_1515" if is_weekly else "eod_1515"))
                    pos_map[key] = None
                    self.save()

        return closed


def _settle_legs(pos: Dict, exit_ts: str, reason: str) -> Dict:
    gross = 0.0
    fees = 0.0
    for lg in pos["legs"]:
        gross += lg["qty"] * LOT_SIZE * (lg["exit_px"] - lg["entry_px"])
        fees += option_order_fee(lg["entry_px"] * LOT_SIZE, is_sell=(lg["qty"] < 0))
        fees += option_order_fee(lg["exit_px"] * LOT_SIZE, is_sell=(lg["qty"] > 0))
    return {
        "strategy": pos["strategy"],
        "margin_tier": pos["margin_tier"],
        "expiry": pos.get("expiry"),
        "entry_ts": pos["entry_ts"],
        "exit_ts": exit_ts,
        "reason": reason,
        "gross_rs": round(gross, 2),
        "fee_rs": round(fees, 2),
        "net_rs": round(gross - fees, 2),
        "legs": pos["legs"],
    }
