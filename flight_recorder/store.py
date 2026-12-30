"""Structured NDJSON Flight-Recorder store, EOD replay report, and multi-day scoreboard."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib import request
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_DIR = Path("local/flight_recorder")


class FlightRecorder:
    """Append-only NDJSON recorder storing full market context around every decision."""

    def __init__(self, session_date: str, base_dir: Path = DEFAULT_DIR, run_id: str = ""):
        self.session_date = session_date
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id or datetime.now(IST).strftime("%Y%m%dT%H%M%S")
        self.path = self.base_dir / f"{session_date}.ndjson"
        self.report_path = self.base_dir / f"{session_date}_report.md"

    def log(self, event_type: str, payload: Dict[str, Any], *, sleeve: str = "system") -> Dict[str, Any]:
        now = datetime.now(IST)
        rec = {
            "ts_ist": now.isoformat(timespec="milliseconds"),
            "session": self.session_date,
            "run_id": self.run_id,
            "sleeve": sleeve,
            "event": event_type,
            "data": payload,
        }
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
        return rec

    def read_events(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        events: List[Dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                events.append(json.loads(line))
        return events

    def write_report(self) -> Path:
        events = self.read_events()
        md = build_markdown_report(self.session_date, events)
        self.report_path.write_text(md, encoding="utf-8")
        return self.report_path


def load_swing_readonly(path: Path = Path("local/swing_paper.json")) -> Dict[str, Any]:
    """Read-only snapshot of frozen swing paper ledger. Never modifies swing/."""
    if not path.exists():
        return {"present": False}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {
            "present": True,
            "mode_type": raw.get("mode_type"),
            "strategy": raw.get("strategy"),
            "capital": raw.get("capital"),
            "cash": raw.get("cash"),
            "last_date": raw.get("last_date"),
            "holdings": raw.get("holdings"),
            "orders_count": len(raw.get("orders", [])) if isinstance(raw.get("orders"), list) else None,
        }
    except Exception as exc:
        return {"present": True, "error": str(exc)[:120]}


def push_eod_supabase(summary: Dict[str, Any], *, url: str, service_key: str, table: str = "flight_recorder_daily") -> bool:
    """Optional remote backup for ephemeral hosts (e.g. Render Free). No-op if unconfigured."""
    if not url or not service_key:
        return False
    endpoint = url.rstrip("/") + f"/rest/v1/{table}"
    body = json.dumps(summary, ensure_ascii=False, default=str).encode("utf-8")
    req = request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        },
    )
    with request.urlopen(req, timeout=10) as resp:
        return 200 <= resp.status < 300


def _fmt_inr(val: Optional[float]) -> str:
    if val is None:
        return "-"
    return f"₹{val:+,.2f}" if val != 0 else "₹0.00"


def build_scoreboard(base_dir: Path = DEFAULT_DIR, *, include_replay: bool = False) -> Dict[str, Any]:
    """Aggregate all NDJSON logs into a data-driven side-by-side scoreboard."""
    stats: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
        "trades": 0, "wins": 0, "gross": 0.0, "fees": 0.0, "net": 0.0,
        "slips": [], "win_sum": 0.0, "loss_sum": 0.0, "eq": 0.0, "pk": 0.0, "max_dd": 0.0,
        "by_day": defaultdict(float), "tier": "CASH_30K",
    })
    sessions_seen = set()
    for p in sorted(Path(base_dir).glob("*.ndjson")):
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            ev = json.loads(line)
            if not include_replay and str(ev.get("run_id", "")).startswith("replay_"):
                continue
            etype = ev.get("event")
            sess = ev.get("session", p.stem)
            if etype == "paper_exit":
                sessions_seen.add(sess)
                d = ev["data"]
                sl = ev.get("sleeve", "?")
                st = stats[sl]
                net = float(d.get("net_rs", 0.0))
                fee = float(d.get("fee_rs", 0.0))
                st["trades"] += 1
                st["fees"] += fee
                st["net"] += net
                st["gross"] += net + fee
                st["slips"].append(float(d.get("entry_slip_bp", 0.0)))
                st["by_day"][sess] += net
                if net > 0:
                    st["wins"] += 1
                    st["win_sum"] += net
                else:
                    st["loss_sum"] += abs(net)
                st["eq"] += net
                st["pk"] = max(st["pk"], st["eq"])
                st["max_dd"] = max(st["max_dd"], st["pk"] - st["eq"])
            elif etype == "options_exit":
                sessions_seen.add(sess)
                d = ev["data"]
                sl = d.get("strategy", ev.get("sleeve", "?"))
                st = stats[sl]
                net = float(d.get("net_rs", 0.0))
                fee = float(d.get("fee_rs", 0.0))
                st["tier"] = d.get("margin_tier", "OPTIONS")
                st["trades"] += 1
                st["fees"] += fee
                st["net"] += net
                st["gross"] += float(d.get("gross_rs", net + fee))
                st["by_day"][sess] += net
                if net > 0:
                    st["wins"] += 1
                    st["win_sum"] += net
                else:
                    st["loss_sum"] += abs(net)
                st["eq"] += net
                st["pk"] = max(st["pk"], st["eq"])
                st["max_dd"] = max(st["max_dd"], st["pk"] - st["eq"])

    rows = []
    for name, st in stats.items():
        n = st["trades"]
        wr = 100.0 * st["wins"] / n if n else 0.0
        pf = (st["win_sum"] / st["loss_sum"]) if st["loss_sum"] > 0 else (99.0 if st["win_sum"] > 0 else 0.0)
        avg_slip = sum(st["slips"]) / len(st["slips"]) if st["slips"] else None
        gdays = sum(1 for v in st["by_day"].values() if v > 0)
        tdays = len(st["by_day"])
        # Data-driven status label (not rigid arbitrary block!)
        if n < 15:
            status = "COLLECTING"
        elif st["net"] <= 0:
            status = "LOSING"
        elif pf >= 1.2 and (avg_slip is None or avg_slip <= 4.0):
            status = "PROMISING"
        else:
            status = "MIXED_WATCH"
        rows.append({
            "strategy": name,
            "tier": st["tier"],
            "trades": n,
            "wr_pct": round(wr, 1),
            "pf": round(pf, 2),
            "avg_slip_bp": round(avg_slip, 2) if avg_slip is not None else None,
            "fees_rs": round(st["fees"], 2),
            "net_rs": round(st["net"], 2),
            "max_dd_rs": round(st["max_dd"], 2),
            "green_days": f"{gdays}/{tdays}",
            "status": status,
        })
    rows.sort(key=lambda r: r["net_rs"], reverse=True)
    return {"sessions": sorted(sessions_seen), "rows": rows}


def build_markdown_report(session_date: str, events: Iterable[Dict[str, Any]]) -> str:
    evs = list(events)
    counts = Counter(e.get("event", "?") for e in evs)
    opens = [e for e in evs if e.get("event") == "session_open"]
    scanners = [e for e in evs if e.get("event") == "scanner_snapshot"]
    exits = [e for e in evs if e.get("event") == "paper_exit"]
    fills = [e for e in evs if e.get("event") == "paper_fill"]
    opt_snaps = [e for e in evs if e.get("event") == "options_snapshot"]
    opt_exits = [e for e in evs if e.get("event") == "options_exit"]
    errs = [e for e in evs if e.get("event") == "error"]

    lines: List[str] = [
        f"# Flight-Recorder Replay Report — {session_date}",
        "",
        f"- **Total events logged:** {len(evs)}",
        f"- **Breakdown:** " + ", ".join(f"`{k}`={v}" for k, v in sorted(counts.items())),
        f"- **Errors:** {len(errs)}",
        "",
    ]

    if opens:
        o = opens[-1]["data"]
        sw = o.get("swing_readonly", {})
        lines += [
            "## Market & Sleeve Context",
            f"- Nifty spot / prev close: `{o.get('nifty_spot', '-')}` / `{o.get('nifty_prev_close', '-')}`",
            f"- India VIX: `{o.get('india_vix', '-')}`",
            f"- Market status: `{o.get('market_status', '-')}`",
            f"- Active sleeves: `{', '.join(o.get('active_sleeves', []))}`",
            f"- Frozen `swing/` (read-only): strategy=`{sw.get('strategy', '-')}`, cash=`{sw.get('cash', '-')}`, last_date=`{sw.get('last_date', '-')}`, holdings=`{sw.get('holdings', '-')}`",
            "",
        ]

    if scanners:
        sc = scanners[-1]["data"]
        br = sc.get("breadth", {})
        lines += [
            "## 09:30 Scanner Snapshot & Market Breadth",
            f"- Nifty 15m move: `{sc.get('nifty_15m_pct', 0):+.3f}%` | Eligible: `{sc.get('eligible_count', 0)}` / `{sc.get('universe_count', 0)}` | In-Play: `{sc.get('inplay_count', 0)}`",
            f"- Breadth: Adv `{br.get('adv', '-')}` / Dec `{br.get('dec', '-')}` | Median |Gap| `{br.get('median_abs_gap_pct', '-')}%` | Median RVOL15m `{br.get('median_rvol15', '-')}×`",
            f"- Skip reasons: `{sc.get('skip_reason_counts', {})}`",
            "",
            "| # | Sym | Gap% | RVOL15m | Score | 15m Dir | H15 | L15 | O15 | C25 | Picked |",
            "|---:|---|---:|---:|---:|---|---:|---:|---:|---:|---|",
        ]
        for idx, c in enumerate(sc.get("top_candidates", []), 1):
            lines.append(
                f"| {idx} | {c.get('sym')} | {c.get('gap_pct', 0):+.2f} | {c.get('rvol15', 0):.2f} | "
                f"{c.get('score', 0):.2f} | {'UP' if c.get('dir15') == 1 else 'DN'} | "
                f"{c.get('h15', 0):.2f} | {c.get('l15', 0):.2f} | {c.get('o15', 0):.2f} | "
                f"{c.get('c25', 0):.2f} | {c.get('tags', '')} |"
            )
        lines.append("")

    if fills or exits:
        lines += [
            "## Broad Intraday Cash Trades & Slippage Audit (7 Sleeves)",
            "| Sleeve | Sym | Side | Entry T | Trigger | Bid/Ask@Trig | Fill | Slip(bp) | Exit T | Exit Px | Reason | Fee | Net | MAE/MFE(bp) |",
            "|---|---|---|---|---:|---|---:|---:|---|---:|---|---:|---:|---|",
        ]
        if exits:
            for e in exits:
                d = e["data"]
                ba = f"{d.get('bid_at_entry', '-')}/{d.get('ask_at_entry', '-')}"
                mm = f"{d.get('mae_bp', 0):+.0f}/{d.get('mfe_bp', 0):+.0f}"
                lines.append(
                    f"| {e.get('sleeve')} | {d.get('sym')} | {d.get('side')} | {d.get('entry_t')} | "
                    f"{d.get('trigger_px', 0):.2f} | {ba} | {d.get('entry_fill_px', 0):.2f} | "
                    f"{d.get('entry_slip_bp', 0):+.2f} | {d.get('exit_t')} | {d.get('exit_fill_px', 0):.2f} | "
                    f"{d.get('exit_reason')} | ₹{d.get('fee_rs', 0):.2f} | {_fmt_inr(d.get('net_rs'))} | {mm} |"
                )
        else:
            for e in fills:
                d = e["data"]
                ba = f"{d.get('bid', '-')}/{d.get('ask', '-')}"
                lines.append(
                    f"| {e.get('sleeve')} | {d.get('sym')} | {d.get('side')} | {d.get('entry_t')} | "
                    f"{d.get('trigger_px', 0):.2f} | {ba} | {d.get('fill_px', 0):.2f} | "
                    f"{d.get('slip_bp', 0):+.2f} | OPEN | - | - | - | - | - |"
                )
        tot_by_sleeve: Dict[str, float] = {}
        for e in exits:
            sl = e.get("sleeve", "?")
            tot_by_sleeve[sl] = tot_by_sleeve.get(sl, 0.0) + float(e["data"].get("net_rs", 0.0))
        lines += [
            "",
            "- **Intraday net after-fee totals:** " + (", ".join(f"`{k}`: {_fmt_inr(v)}" for k, v in sorted(tot_by_sleeve.items())) or "none closed"),
            "",
        ]

    if opt_snaps or opt_exits:
        lines += ["## Nifty Options Shadow (REAL Live Option Chain Bid/Ask — 8 Sleeves)", ""]
        if opt_snaps:
            osn = opt_snaps[-1]["data"]
            lines += [
                f"- Latest chain snapshot: spot=`{osn.get('spot')}`, expiry=`{osn.get('expiry')}`, VIX=`{osn.get('india_vix')}`, ATM=`{osn.get('atm_strike')}`",
                f"- ATM quotes: CE bid/ask=`{osn.get('atm_ce_bid')}/{osn.get('atm_ce_ask')}` (IV `{osn.get('atm_ce_iv')}`%), PE bid/ask=`{osn.get('atm_pe_bid')}/{osn.get('atm_pe_ask')}` (IV `{osn.get('atm_pe_iv')}`%)",
                "",
            ]
        if opt_exits:
            lines += [
                "| Strategy | MarginTier | Entry | Exit | Reason | Fee | Net (real bid/ask) |",
                "|---|---|---|---|---|---:|---:|",
            ]
            for oe in opt_exits:
                d = oe["data"]
                lines.append(
                    f"| {d.get('strategy')} | {d.get('margin_tier')} | {d.get('entry_ts')} | "
                    f"{d.get('exit_ts')} | {d.get('reason')} | ₹{d.get('fee_rs', 0):.2f} | {_fmt_inr(d.get('net_rs'))} |"
                )
            lines.append("")

    if errs:
        lines += ["## Errors Logged"]
        for er in errs[-10:]:
            lines.append(f"- `{er['ts_ist']}` ({er.get('sleeve')}): {er['data'].get('msg')}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
