"""Broad deterministic intraday cash paper strategies (1x cash, no leverage) for side-by-side live comparison."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from statistics import fmean, median
from typing import Dict, List, Optional, Tuple

SLOT_CAPITAL_RS = 50000.0  # Rs 1,00,000 total across 2 unleveraged 1x cash slots
DEFAULT_SLIP_BP = 1.0  # fallback only when live bid/ask quote unavailable


def upstox_intraday_fee(buy_rs: float, sell_rs: float) -> float:
    """Realistic Upstox equity intraday charges (Rs)."""
    brok = min(20.0, buy_rs * 0.0003) + min(20.0, sell_rs * 0.0003)
    stt = sell_rs * 0.00025
    txn = (buy_rs + sell_rs) * 0.0000297
    sebi = (buy_rs + sell_rs) * 0.000001
    stamp = buy_rs * 0.00003
    gst = (brok + txn + sebi) * 0.18
    return brok + stt + txn + sebi + stamp + gst


@dataclass
class StockCandidate:
    sym: str
    gap_pct: float
    rvol15: float
    score: float
    dir15: int  # +1 if c25 > o15, -1 if c25 < o15
    o15: float
    c25: float
    h15: float
    l15: float
    body_ratio: float
    pdh: Optional[float] = None
    pdl: Optional[float] = None
    vwap15: Optional[float] = None
    tags: str = ""

    def to_dict(self) -> Dict:
        return {
            "sym": self.sym,
            "gap_pct": round(self.gap_pct, 3),
            "rvol15": round(self.rvol15, 3),
            "score": round(self.score, 3),
            "dir15": self.dir15,
            "o15": round(self.o15, 2),
            "c25": round(self.c25, 2),
            "h15": round(self.h15, 2),
            "l15": round(self.l15, 2),
            "body_ratio": round(self.body_ratio, 3),
            "pdh": round(self.pdh, 2) if self.pdh is not None else None,
            "pdl": round(self.pdl, 2) if self.pdl is not None else None,
            "vwap15": round(self.vwap15, 2) if self.vwap15 is not None else None,
            "tags": self.tags,
        }


@dataclass
class CashPosition:
    sleeve: str
    sym: str
    side: int  # +1 LONG, -1 SHORT
    qty: int
    entry_t: str
    trigger_px: float
    entry_fill_px: float
    stop_px: float
    entry_slip_bp: float
    bid_at_entry: Optional[float] = None
    ask_at_entry: Optional[float] = None
    mae_bp: float = 0.0
    mfe_bp: float = 0.0
    closed: bool = False
    exit_t: str = ""
    exit_fill_px: float = 0.0
    exit_reason: str = ""
    fee_rs: float = 0.0
    net_rs: float = 0.0
    bar_window: List[Dict] = field(default_factory=list)

    def update_excursion(self, high: float, low: float) -> None:
        if self.closed or self.entry_fill_px <= 0:
            return
        if self.side == 1:
            fav = (high / self.entry_fill_px - 1.0) * 10000.0
            adv = (low / self.entry_fill_px - 1.0) * 10000.0
        else:
            fav = (1.0 - low / self.entry_fill_px) * 10000.0
            adv = (1.0 - high / self.entry_fill_px) * 10000.0
        self.mfe_bp = max(self.mfe_bp, fav)
        self.mae_bp = min(self.mae_bp, adv)

    def close(self, exit_t: str, fill_px: float, reason: str) -> Dict:
        self.closed = True
        self.exit_t = exit_t
        self.exit_fill_px = round(fill_px, 4)
        self.exit_reason = reason
        buy_rs = self.entry_fill_px * self.qty if self.side == 1 else fill_px * self.qty
        sell_rs = fill_px * self.qty if self.side == 1 else self.entry_fill_px * self.qty
        self.fee_rs = round(upstox_intraday_fee(buy_rs, sell_rs), 2)
        self.net_rs = round(self.side * (fill_px - self.entry_fill_px) * self.qty - self.fee_rs, 2)
        return self.to_exit_dict()

    def to_fill_dict(self) -> Dict:
        return {
            "sym": self.sym,
            "side": "LONG" if self.side == 1 else "SHORT",
            "qty": self.qty,
            "entry_t": self.entry_t,
            "trigger_px": round(self.trigger_px, 2),
            "fill_px": round(self.entry_fill_px, 2),
            "stop_px": round(self.stop_px, 2),
            "slip_bp": round(self.entry_slip_bp, 2),
            "bid": self.bid_at_entry,
            "ask": self.ask_at_entry,
            "notional_rs": round(self.entry_fill_px * self.qty, 2),
        }

    def to_exit_dict(self) -> Dict:
        return {
            "sym": self.sym,
            "side": "LONG" if self.side == 1 else "SHORT",
            "qty": self.qty,
            "entry_t": self.entry_t,
            "trigger_px": round(self.trigger_px, 2),
            "entry_fill_px": round(self.entry_fill_px, 2),
            "entry_slip_bp": round(self.entry_slip_bp, 2),
            "bid_at_entry": self.bid_at_entry,
            "ask_at_entry": self.ask_at_entry,
            "exit_t": self.exit_t,
            "exit_fill_px": round(self.exit_fill_px, 2),
            "exit_reason": self.exit_reason,
            "fee_rs": self.fee_rs,
            "net_rs": self.net_rs,
            "mae_bp": round(self.mae_bp, 1),
            "mfe_bp": round(self.mfe_bp, 1),
        }


def build_scanner_snapshot(
    universe_bars: Dict[str, Dict[str, List[float]]],
    prev_closes: Dict[str, float],
    hist_vol15: Dict[str, List[float]],
    nifty_bars: Dict[str, List[float]],
    *,
    prev_highs: Optional[Dict[str, float]] = None,
    prev_lows: Optional[Dict[str, float]] = None,
    min_gap_pct: float = 0.75,
    min_rvol: float = 1.5,
) -> Tuple[Dict, Dict[str, List[StockCandidate]]]:
    """
    Build full 09:30 scanner snapshot + market breadth + watchlists for ALL 7 cash sleeves:
      - p1_oco / p1_chase_open (same top-2 in-play watchlist)
      - b1_d3_d2
      - d3_gapup_fade
      - orb15_all50_blind (top-2 by RVOL, ignoring gap filter)
      - vwap_pullback_inplay (top-2 in-play)
      - pdh_pdl_sweep (top-4 by RVOL with valid PDH/PDL)
    """
    prev_highs = prev_highs or {}
    prev_lows = prev_lows or {}
    nm15 = 0.0
    if "09:15" in nifty_bars and "09:25" in nifty_bars:
        nm15 = (nifty_bars["09:25"][3] / nifty_bars["09:15"][0] - 1.0) * 100.0

    skip_counts: Counter = Counter()
    skipped_samples: List[Dict] = []
    all_cands: List[StockCandidate] = []
    advancers = 0
    decliners = 0

    for sym in sorted(universe_bars):
        b = universe_bars[sym]
        if not all(t in b for t in ("09:15", "09:20", "09:25")):
            skip_counts["missing_open_bars"] += 1
            continue
        pc = prev_closes.get(sym)
        if not pc or pc <= 0:
            skip_counts["missing_prev_close"] += 1
            continue
        pvs = hist_vol15.get(sym, [])
        if len(pvs) < 8 or fmean(pvs) <= 0:
            skip_counts["insufficient_vol_history"] += 1
            continue
        vol15 = sum(b[t][4] for t in ("09:15", "09:20", "09:25"))
        rvol = vol15 / fmean(pvs)
        o15 = float(b["09:15"][0])
        c25 = float(b["09:25"][3])
        h15 = float(max(b[t][1] for t in ("09:15", "09:20", "09:25")))
        l15 = float(min(b[t][2] for t in ("09:15", "09:20", "09:25")))
        if c25 > pc:
            advancers += 1
        elif c25 < pc:
            decliners += 1
        if h15 <= l15 or c25 == o15:
            skip_counts["flat_15m_range"] += 1
            continue
        vwap15 = (
            sum((float(b[t][1]) + float(b[t][2]) + float(b[t][3])) * float(b[t][4]) for t in ("09:15", "09:20", "09:25"))
            / (3.0 * vol15)
            if vol15 > 0
            else c25
        )
        gap = (o15 / pc - 1.0) * 100.0
        dir15 = 1 if c25 > o15 else -1
        body_ratio = abs(c25 - o15) / (h15 - l15)
        cand = StockCandidate(
            sym, gap, rvol, abs(gap) * rvol, dir15, o15, c25, h15, l15, body_ratio,
            pdh=prev_highs.get(sym), pdl=prev_lows.get(sym), vwap15=vwap15,
        )
        all_cands.append(cand)

        if abs(gap) < min_gap_pct:
            skip_counts["low_gap"] += 1
            if len(skipped_samples) < 8:
                skipped_samples.append({"sym": sym, "reason": "low_gap", "gap_pct": round(gap, 2), "rvol15": round(rvol, 2)})
        elif rvol < min_rvol:
            skip_counts["low_rvol"] += 1
            if len(skipped_samples) < 8:
                skipped_samples.append({"sym": sym, "reason": "low_rvol", "gap_pct": round(gap, 2), "rvol15": round(rvol, 2)})

    all_cands.sort(key=lambda c: c.score, reverse=True)
    inplay = [c for c in all_cands if abs(c.gap_pct) >= min_gap_pct and c.rvol15 >= min_rvol]
    p1_watch = inplay[:2]

    b1 = [c for c in inplay if (c.dir15 == 1 and nm15 > 0.1) or (c.dir15 == -1 and nm15 < -0.1)]
    d23 = [c for c in all_cands if (c.gap_pct >= 1.5 and c.dir15 == -1) or (c.gap_pct <= -1.5 and c.dir15 == 1)]
    seen = set()
    b1d3d2: List[StockCandidate] = []
    for c in sorted(b1 + d23, key=lambda x: x.score, reverse=True):
        if len(b1d3d2) >= 2:
            break
        if c.sym not in seen:
            seen.add(c.sym)
            b1d3d2.append(c)

    d3_fade = [c for c in all_cands if c.gap_pct >= 1.5 and c.dir15 == -1][:2]
    orb_all = sorted(all_cands, key=lambda c: c.rvol15, reverse=True)[:2]
    sweep_watch = [c for c in sorted(all_cands, key=lambda x: x.rvol15, reverse=True) if c.pdh and c.pdl][:6]

    watchlists = {
        "p1_oco": p1_watch,
        "p1_chase_open": p1_watch,
        "b1_d3_d2": b1d3d2,
        "d3_gapup_fade": d3_fade,
        "orb15_all50_blind": orb_all,
        "vwap_pullback_inplay": p1_watch,
        "pdh_pdl_sweep": sweep_watch,
    }

    tag_map: Dict[str, List[str]] = {}
    for label, lst in (
        ("P1", p1_watch),
        ("B1D3D2", b1d3d2),
        ("D3", d3_fade),
        ("ORB50", orb_all),
    ):
        for c in lst:
            tag_map.setdefault(c.sym, []).append(label)
    for c in all_cands[:15]:
        c.tags = ",".join(tag_map.get(c.sym, []))

    med_gap = round(median([abs(c.gap_pct) for c in all_cands]), 3) if all_cands else 0.0
    med_rvol = round(median([c.rvol15 for c in all_cands]), 3) if all_cands else 0.0
    snap = {
        "nifty_15m_pct": round(nm15, 3),
        "universe_count": len(universe_bars),
        "eligible_count": len(all_cands),
        "inplay_count": len(inplay),
        "breadth": {"adv": advancers, "dec": decliners, "median_abs_gap_pct": med_gap, "median_rvol15": med_rvol},
        "skip_reason_counts": dict(skip_counts),
        "skipped_samples": skipped_samples,
        "top_candidates": [c.to_dict() for c in all_cands[:15]],
        "p1_watchlist": [c.sym for c in p1_watch],
        "b1d3d2_picks": [c.sym for c in b1d3d2],
        "d3_picks": [c.sym for c in d3_fade],
        "orb50_picks": [c.sym for c in orb_all],
        "sweep_watchlist": [c.sym for c in sweep_watch],
    }
    return snap, watchlists


def make_fill_price(trigger_px: float, side: int, bid: Optional[float] = None, ask: Optional[float] = None, slip_bp: float = DEFAULT_SLIP_BP) -> Tuple[float, float]:
    """Compute realistic entry fill price & slippage bps vs trigger."""
    if side == 1 and ask and ask > 0:
        fill = float(ask)
    elif side == -1 and bid and bid > 0:
        fill = float(bid)
    else:
        fill = trigger_px * (1.0 + side * slip_bp / 10000.0)
    realized_slip_bp = side * (fill / trigger_px - 1.0) * 10000.0
    return fill, realized_slip_bp


def check_oco_trigger(bar: List[float], h15: float, l15: float) -> Tuple[int, float, float]:
    """P1 OCO breakout check. Returns (0, 0, 0) on no trigger or ambiguous both-sides bar."""
    o, h, l = float(bar[0]), float(bar[1]), float(bar[2])
    hit_h = h >= h15
    hit_l = l <= l15
    if hit_h and hit_l:
        return 0, 0.0, 0.0
    if hit_h:
        return 1, max(o, h15), l15
    if hit_l:
        return -1, min(o, l15), h15
    return 0, 0.0, 0.0


def compute_vwap(bars: Dict[str, List[float]], upto_exclusive: str) -> Optional[float]:
    pv = 0.0
    tpv = 0.0
    for t, v in bars.items():
        if t < upto_exclusive:
            vol = float(v[4])
            pv += vol
            tpv += (float(v[1]) + float(v[2]) + float(v[3])) * vol / 3.0
    return (tpv / pv) if pv > 0 else None


def check_pdh_pdl_sweep(bar: List[float], pdh: Optional[float], pdl: Optional[float]) -> Tuple[int, float]:
    """Returns (side, stop_px) if candle sweeps PDH/PDL and reclaims inside with <=1.5% risk."""
    if not pdh or not pdl:
        return 0, 0.0
    o, h, l, c = float(bar[0]), float(bar[1]), float(bar[2]), float(bar[3])
    if l < pdl and c > pdl and c > o:
        stop = l * 0.999
        if (c - stop) / c <= 0.015:
            return 1, stop
    if h > pdh and c < pdh and c < o:
        stop = h * 1.001
        if (stop - c) / c <= 0.015:
            return -1, stop
    return 0, 0.0


def simulate_cash_day(
    universe_bars: Dict[str, Dict[str, List[float]]],
    prev_closes: Dict[str, float],
    hist_vol15: Dict[str, List[float]],
    nifty_bars: Dict[str, List[float]],
    *,
    prev_highs: Optional[Dict[str, float]] = None,
    prev_lows: Optional[Dict[str, float]] = None,
    slip_bp: float = DEFAULT_SLIP_BP,
) -> Tuple[Dict, List[CashPosition]]:
    """Replay one complete day of 5m bars across ALL 7 cash equity paper strategies."""
    snap, wls = build_scanner_snapshot(
        universe_bars, prev_closes, hist_vol15, nifty_bars,
        prev_highs=prev_highs, prev_lows=prev_lows,
    )
    times = sorted(t for t in nifty_bars if "09:15" <= t <= "15:10")
    t_after_930 = [t for t in times if t >= "09:30"]
    positions: List[CashPosition] = []

    def enter_blind_0930(sleeve: str, cands: List[StockCandidate]) -> None:
        for c in cands:
            b = universe_bars[c.sym]
            if "09:30" not in b:
                continue
            trig = float(b["09:30"][0])
            fill, sb = make_fill_price(trig, c.dir15, slip_bp=slip_bp)
            qty = int(SLOT_CAPITAL_RS // fill)
            if qty < 1:
                continue
            stop = c.l15 if c.dir15 == 1 else c.h15
            pos = CashPosition(sleeve, c.sym, c.dir15, qty, "09:30", trig, fill, stop, sb)
            positions.append(_run_bar_exits(pos, b, t_after_930, slip_bp=slip_bp))

    # 1-3. Blind 09:30 sleeves
    enter_blind_0930("b1_d3_d2", wls["b1_d3_d2"])
    enter_blind_0930("d3_gapup_fade", wls["d3_gapup_fade"])
    enter_blind_0930("orb15_all50_blind", wls["orb15_all50_blind"])

    # 4-5. P1 OCO exact trigger + P1 Chase (next 5m bar open control!)
    for c in wls["p1_oco"]:
        b = universe_bars[c.sym]
        for ti, t in enumerate(t_after_930):
            if t > "11:00":
                break
            if t not in b:
                continue
            side, trig, stop = check_oco_trigger(b[t], c.h15, c.l15)
            if side == 0:
                if float(b[t][1]) >= c.h15 and float(b[t][2]) <= c.l15:
                    break
                continue
            # Exact P1 OCO
            fill, sb = make_fill_price(trig, side, slip_bp=slip_bp)
            qty = int(SLOT_CAPITAL_RS // fill)
            if qty >= 1:
                pos = CashPosition("p1_oco", c.sym, side, qty, t, trig, fill, stop, sb)
                positions.append(_run_bar_exits(pos, b, t_after_930[ti + 1 :], slip_bp=slip_bp))
            # Late-chase control: enter at NEXT 5m bar open
            if ti + 1 < len(t_after_930) and t_after_930[ti + 1] in b:
                nt = t_after_930[ti + 1]
                ch_trig = float(b[nt][0])
                ch_fill, ch_sb = make_fill_price(ch_trig, side, slip_bp=slip_bp)
                ch_qty = int(SLOT_CAPITAL_RS // ch_fill)
                if ch_qty >= 1:
                    cpos = CashPosition("p1_chase_open", c.sym, side, ch_qty, nt, ch_trig, ch_fill, stop, ch_sb)
                    positions.append(_run_bar_exits(cpos, b, t_after_930[ti + 1 :], slip_bp=slip_bp))
            break

    # 6. VWAP pullback on in-play (09:30..12:00)
    for c in wls["vwap_pullback_inplay"]:
        b = universe_bars[c.sym]
        for ti, t in enumerate(t_after_930):
            if t > "12:00" or t not in b or ti == 0:
                continue
            prev_t = t_after_930[ti - 1]
            if prev_t not in b:
                continue
            vwap = compute_vwap(b, t)
            if not vwap:
                continue
            _, _ph, pl, pc = float(b[prev_t][0]), float(b[prev_t][1]), float(b[prev_t][2]), float(b[prev_t][3])
            if (c.dir15 == 1 and pl <= vwap <= pc) or (c.dir15 == -1 and _ph >= vwap >= pc):
                trig = float(b[t][0])
                fill, sb = make_fill_price(trig, c.dir15, slip_bp=slip_bp)
                qty = int(SLOT_CAPITAL_RS // fill)
                if qty >= 1:
                    stop = fill * (1.0 - c.dir15 * 0.01)
                    pos = CashPosition("vwap_pullback_inplay", c.sym, c.dir15, qty, t, trig, fill, stop, sb)
                    positions.append(_run_bar_exits(pos, b, t_after_930[ti + 1 :], slip_bp=slip_bp))
                break

    # 7. PDH/PDL liquidity sweep (09:20..12:00, max 2 trades)
    sw_taken = 0
    t_from_920 = [t for t in times if "09:20" <= t <= "15:10"]
    for c in wls["pdh_pdl_sweep"]:
        if sw_taken >= 2:
            break
        b = universe_bars[c.sym]
        for ti, t in enumerate(t_from_920):
            if t > "12:00" or t not in b or ti + 1 >= len(t_from_920):
                continue
            side, stop = check_pdh_pdl_sweep(b[t], c.pdh, c.pdl)
            if side == 0:
                continue
            nt = t_from_920[ti + 1]
            if nt not in b:
                break
            trig = float(b[nt][0])
            fill, sb = make_fill_price(trig, side, slip_bp=slip_bp)
            qty = int(SLOT_CAPITAL_RS // fill)
            if qty >= 1:
                pos = CashPosition("pdh_pdl_sweep", c.sym, side, qty, nt, trig, fill, stop, sb)
                positions.append(_run_bar_exits(pos, b, t_from_920[ti + 1 :], slip_bp=slip_bp))
                sw_taken += 1
            break

    return snap, positions


def _run_bar_exits(pos: CashPosition, bars: Dict[str, List[float]], times: List[str], *, slip_bp: float) -> CashPosition:
    for t in times:
        if t not in bars:
            continue
        o, h, l = float(bars[t][0]), float(bars[t][1]), float(bars[t][2])
        if t >= "15:10":
            xpx = o * (1.0 - pos.side * slip_bp / 10000.0)
            pos.close(t, xpx, "eod_1510")
            break
        if pos.side == 1 and l <= pos.stop_px:
            raw_x = min(pos.stop_px, o)
            pos.update_excursion(h, raw_x)
            pos.close(t, raw_x * (1.0 - slip_bp / 10000.0), "stop")
            break
        if pos.side == -1 and h >= pos.stop_px:
            raw_x = max(pos.stop_px, o)
            pos.update_excursion(raw_x, l)
            pos.close(t, raw_x * (1.0 + slip_bp / 10000.0), "stop")
            break
        pos.update_excursion(h, l)
    if not pos.closed and times:
        last_t = next((t for t in reversed(times) if t in bars), None)
        if last_t:
            xpx = float(bars[last_t][3]) * (1.0 - pos.side * slip_bp / 10000.0)
            pos.close(last_t, xpx, "eod_last")
    pos.bar_window = [
        {"t": t, "o": round(float(v[0]), 2), "h": round(float(v[1]), 2), "l": round(float(v[2]), 2), "c": round(float(v[3]), 2), "v": int(v[4])}
        for t, v in sorted(bars.items())
        if "09:15" <= t <= "15:15"
    ]
    return pos
