(() => {
  "use strict";

  // Read-only public Supabase config (publishable key only — protected by RLS).
  // NEVER put service_role or broker tokens in browser code.
  const SUPABASE_URL = "https://vjqhoyqirpmldgeqnwhp.supabase.co";
  const SUPABASE_PUBLISHABLE_KEY = "sb_publishable_Ag7_W6XIeGODd-dSn-tBRA_P1V0vamA";

  const state = {
    mode: "replay",
    live: { loaded: false, error: null, scoreboard: [], daily: [], trades: [], options: [] },
    replay: { loaded: false, error: null, scoreboard: [], daily: [], trades: [], note: "", generatedAt: "" },
    filterStrategy: "",
    filterSearch: "",
  };

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtInr(n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    const num = Number(n);
    const sign = num > 0 ? "+" : num < 0 ? "−" : "";
    return `${sign}₹${Math.abs(num).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  function fmtNum(n, d = 2) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    return Number(n).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  function pnlClass(n) {
    const v = Number(n || 0);
    return v > 0 ? "pos" : v < 0 ? "neg" : "muted";
  }

  function statusPill(status) {
    const s = String(status || "COLLECTING").toUpperCase();
    if (s === "PROMISING") return `<span class="pill pill-emerald">${esc(s)}</span>`;
    if (s === "LOSING") return `<span class="pill pill-crimson">${esc(s)}</span>`;
    if (s === "MIXED_WATCH") return `<span class="pill pill-blue">${esc(s)}</span>`;
    return `<span class="pill pill-amber">${esc(s)}</span>`;
  }

  async function sbGet(path) {
    const res = await fetch(`${SUPABASE_URL}/rest/v1/${path}`, {
      headers: {
        apikey: SUPABASE_PUBLISHABLE_KEY,
        Authorization: `Bearer ${SUPABASE_PUBLISHABLE_KEY}`,
      },
    });
    if (!res.ok) throw new Error(`Supabase HTTP ${res.status}`);
    return res.json();
  }

  async function loadAll() {
    try {
      const r = await fetch("/data/replay_5d.json");
      if (!r.ok) throw new Error(`Replay HTTP ${r.status}`);
      const d = await r.json();
      state.replay = {
        loaded: true,
        error: null,
        scoreboard: d.scoreboard || [],
        daily: d.daily || [],
        trades: d.trades || [],
        note: d.note || "",
        generatedAt: d.generated_at_ist || "",
      };
    } catch (e) {
      state.replay.error = String(e);
    }

    try {
      const [sb, daily, trades, opts] = await Promise.all([
        sbGet("v_strategy_scoreboard?select=*&order=net_rs.desc"),
        sbGet("flight_recorder_daily?select=*&is_replay=eq.false&order=session.desc&limit=60"),
        sbGet("paper_trades?select=*&is_replay=eq.false&order=session.desc,entry_t.desc&limit=250"),
        sbGet("options_shadow_trades?select=*&is_replay=eq.false&order=session.desc,exit_ts.desc&limit=100"),
      ]);
      state.live = {
        loaded: true,
        error: null,
        scoreboard: Array.isArray(sb) ? sb : [],
        daily: Array.isArray(daily) ? daily : [],
        trades: Array.isArray(trades) ? trades : [],
        options: Array.isArray(opts) ? opts : [],
      };
    } catch (e) {
      state.live.error = String(e);
    }

    // Automatically show Live Forward Test once real live sessions exist; otherwise show 5-day dry-test replay
    if (state.live.daily.length > 0 || state.live.trades.length > 0) {
      state.mode = "live";
    } else {
      state.mode = "replay";
    }
    render();
  }

  function currentDataset() {
    return state.mode === "live" ? state.live : state.replay;
  }

  function renderChart(rows) {
    const el = document.getElementById("pnl-chart");
    if (!rows.length) {
      el.innerHTML = `<p class="muted small" style="margin:0">No closed trades yet in this dataset.</p>`;
      return;
    }
    const maxAbs = Math.max(100, ...rows.map((r) => Math.abs(Number(r.net_rs || 0))));
    const barW = 240;
    const rowH = 28;
    const labelW = 195;
    const valW = 110;
    const totalW = labelW + barW * 2 + valW;
    const midX = labelW + barW;
    const h = rows.length * rowH + 22;

    const bars = rows.map((r, i) => {
      const y = 10 + i * rowH;
      const val = Number(r.net_rs || 0);
      const len = Math.max(2, (Math.abs(val) / maxAbs) * (barW - 10));
      const x = val >= 0 ? midX : midX - len;
      const color = val >= 0 ? "#10B981" : "#EF4444";
      return `
        <text x="${labelW - 10}" y="${y + 15}" text-anchor="end" fill="#cbd5e1" font-size="11.5" font-family="JetBrains Mono, monospace">${esc(r.strategy)}</text>
        <rect x="${x.toFixed(1)}" y="${y + 4}" width="${len.toFixed(1)}" height="16" rx="3" fill="${color}" fill-opacity="0.88"></rect>
        <text x="${totalW - 6}" y="${y + 15}" text-anchor="end" fill="${color}" font-size="11.5" font-family="JetBrains Mono, monospace">${esc(fmtInr(val))}</text>
      `;
    }).join("");

    el.innerHTML = `
      <svg viewBox="0 0 ${totalW} ${h}" width="100%" style="min-width:560px;max-width:${totalW}px;display:block;margin:0 auto" role="img" aria-label="Net P&L after fees comparison">
        <line x1="${midX}" y1="4" x2="${midX}" y2="${h - 8}" stroke="#3a4556" stroke-width="1"/>
        ${bars}
      </svg>
    `;
  }

  function render() {
    const liveBtn = document.getElementById("tab-live");
    const repBtn = document.getElementById("tab-replay");
    liveBtn.classList.toggle("active", state.mode === "live");
    repBtn.classList.toggle("active", state.mode === "replay");
    liveBtn.setAttribute("aria-selected", String(state.mode === "live"));
    repBtn.setAttribute("aria-selected", String(state.mode === "replay"));

    const liveTotal = state.live.trades.length + state.live.options.length;
    document.getElementById("live-count-badge").textContent = String(liveTotal);
    document.getElementById("replay-count-badge").textContent = String(state.replay.trades.length);

    const ds = currentDataset();
    const banner = document.getElementById("mode-banner");
    if (state.mode === "live") {
      if (state.live.error) {
        banner.className = "mode-banner banner-waiting";
        banner.textContent = `Could not reach Supabase live feed (${state.live.error}). Switch to Dry-Test Replay (5 Days) to inspect sample runs.`;
      } else if (state.live.daily.length === 0 && liveTotal === 0) {
        banner.className = "mode-banner banner-waiting";
        banner.innerHTML = `<strong>Live Forward Test awaiting first NSE session:</strong> Render bot is deployed and armed for Mon–Fri 09:10–15:25 IST (zero real orders). Switch to <strong>Dry-Test Replay (5 Days)</strong> to inspect the latest 5 real NSE replay sessions.`;
      } else {
        banner.className = "mode-banner banner-live";
        banner.innerHTML = `<strong>LIVE FORWARD PAPER TEST</strong> — Reading real non-replay rows directly from Supabase (<code>is_replay = false</code>). Last session: <strong>${esc(state.live.daily[0]?.session || "—")}</strong>.`;
      }
    } else {
      banner.className = "mode-banner banner-replay";
      banner.innerHTML = `<strong>DRY-TEST REPLAY (HISTORICAL — NOT LIVE FORWARD TEST):</strong> ${esc(state.replay.note || "Real NSE Nifty 50 5m candle replay across 5 recent trading days.")}`;
    }

    // KPIs
    const tradesCount = ds.trades.length + (state.mode === "live" ? state.live.options.length : 0);
    const totalFees = ds.scoreboard.reduce((a, r) => a + Number(r.fees_rs || 0), 0);
    const totalNet = ds.scoreboard.reduce((a, r) => a + Number(r.net_rs || 0), 0);
    const slips = ds.trades.map((t) => Number(t.entry_slip_bp)).filter((x) => Number.isFinite(x));
    const avgSlip = slips.length ? slips.reduce((a, b) => a + b, 0) / slips.length : null;
    const best = ds.scoreboard[0];

    document.getElementById("kpi-sessions").textContent = String(ds.daily.length);
    document.getElementById("kpi-sessions-meta").textContent = ds.daily.length
      ? `${ds.daily[ds.daily.length - 1].session} → ${ds.daily[0].session}`
      : "Awaiting 09:10 IST market open";
    document.getElementById("kpi-trades").textContent = String(tradesCount);
    document.getElementById("kpi-trades-meta").textContent = state.mode === "live"
      ? `${state.live.trades.length} cash · ${state.live.options.length} options`
      : `${ds.trades.length} cash · options live-only`;
    const netEl = document.getElementById("kpi-net");
    netEl.textContent = fmtInr(totalNet);
    netEl.className = `kpi-value mono ${pnlClass(totalNet)}`;
    document.getElementById("kpi-fees-meta").textContent = `Fees deducted: ${fmtInr(totalFees).replace("+", "")}`;
    document.getElementById("kpi-best").textContent = best ? fmtInr(best.net_rs) : "—";
    document.getElementById("kpi-best-meta").textContent = best ? `${best.strategy} (${best.trades} tr)` : "No closed trades yet";
    document.getElementById("kpi-slip").textContent = avgSlip !== null ? `${avgSlip >= 0 ? "+" : ""}${avgSlip.toFixed(2)} bp` : "—";
    document.getElementById("kpi-slip-meta").textContent = state.mode === "replay"
      ? "1.0 bp/side assumed in replay"
      : "Real live bid/ask vs trigger";
    document.getElementById("data-updated").textContent = state.mode === "replay"
      ? `Replay built: ${state.replay.generatedAt || "—"}`
      : `Last DB tick: ${state.live.daily[0]?.last_tick_ist || "awaiting open"}`;

    // Chart + Scoreboard
    renderChart(ds.scoreboard);
    const sbBody = document.getElementById("scoreboard-body");
    if (!ds.scoreboard.length) {
      sbBody.innerHTML = `<tr><td colspan="10" class="empty-cell">No closed trades recorded yet in this view.</td></tr>`;
    } else {
      sbBody.innerHTML = ds.scoreboard.map((r) => {
        const gdays = r.green_days !== undefined ? r.green_days : `${r.green_days ?? 0}/${r.total_days ?? 0}`;
        const slipTxt = r.avg_slip_bp === null || r.avg_slip_bp === undefined ? "n/a" : `${Number(r.avg_slip_bp) >= 0 ? "+" : ""}${Number(r.avg_slip_bp).toFixed(2)}`;
        return `
          <tr>
            <td class="sticky-col mono"><strong>${esc(r.strategy)}</strong></td>
            <td><span class="pill pill-muted">${esc(r.tier)}</span></td>
            <td class="num">${esc(r.trades)}</td>
            <td class="num">${fmtNum(r.wr_pct, 1)}%</td>
            <td class="num">${fmtNum(r.pf, 2)}</td>
            <td class="num">${esc(slipTxt)}</td>
            <td class="num">₹${fmtNum(r.fees_rs, 2)}</td>
            <td class="num ${pnlClass(r.net_rs)}"><strong>${esc(fmtInr(r.net_rs))}</strong></td>
            <td class="num">${esc(gdays)}</td>
            <td>${statusPill(r.status)}</td>
          </tr>
        `;
      }).join("");
    }

    // Daily snapshots
    const dBody = document.getElementById("daily-body");
    if (!ds.daily.length) {
      dBody.innerHTML = `<tr><td colspan="11" class="empty-cell">No daily session rows yet.</td></tr>`;
    } else {
      dBody.innerHTML = ds.daily.map((d) => {
        const top = Array.isArray(d.scanner_top) && d.scanner_top[0] ? d.scanner_top[0] : null;
        const topTxt = top ? `${top.sym} (${Number(top.gap_pct) >= 0 ? "+" : ""}${fmtNum(top.gap_pct, 2)}% · ${fmtNum(top.rvol15, 2)}×)` : "—";
        const skips = d.skip_reason_counts && Object.keys(d.skip_reason_counts).length
          ? Object.entries(d.skip_reason_counts).map(([k, v]) => `${k}:${v}`).join(", ")
          : "—";
        const dayNet = d.net_by_sleeve
          ? Object.values(d.net_by_sleeve).reduce((a, b) => a + Number(b || 0), 0)
          : 0;
        return `
          <tr>
            <td class="sticky-col mono"><strong>${esc(d.session)}</strong></td>
            <td class="num">${fmtNum(d.nifty_spot, 2)}</td>
            <td class="num ${pnlClass(d.nifty_15m_pct)}">${d.nifty_15m_pct !== null && d.nifty_15m_pct !== undefined ? `${Number(d.nifty_15m_pct) >= 0 ? "+" : ""}${fmtNum(d.nifty_15m_pct, 3)}%` : "—"}</td>
            <td class="num">${fmtNum(d.india_vix, 2)}</td>
            <td class="mono">${d.adv ?? "—"} / ${d.dec ?? "—"}</td>
            <td class="num">${d.median_abs_gap_pct !== null && d.median_abs_gap_pct !== undefined ? `${fmtNum(d.median_abs_gap_pct, 2)}%` : "—"}</td>
            <td class="num">${d.median_rvol15 !== null && d.median_rvol15 !== undefined ? `${fmtNum(d.median_rvol15, 2)}×` : "—"}</td>
            <td class="num">${esc(d.trades_closed ?? 0)}</td>
            <td class="mono small">${esc(topTxt)}</td>
            <td class="muted small mono">${esc(skips)}</td>
            <td class="num ${pnlClass(dayNet)}"><strong>${esc(fmtInr(dayNet))}</strong></td>
          </tr>
        `;
      }).join("");
    }

    // Populate strategy filter dropdown
    const sel = document.getElementById("filter-strategy");
    const uniqueStrats = [...new Set(ds.trades.map((t) => t.sleeve || t.strategy))].sort();
    const prevVal = state.filterStrategy;
    sel.innerHTML = `<option value="">All strategies (${uniqueStrats.length})</option>` +
      uniqueStrats.map((s) => `<option value="${esc(s)}"${s === prevVal ? " selected" : ""}>${esc(s)}</option>`).join("");

    // Trades ledger
    const q = state.filterSearch.trim().toLowerCase();
    const filtered = ds.trades.filter((t) => {
      const strat = t.sleeve || t.strategy || "";
      if (state.filterStrategy && strat !== state.filterStrategy) return false;
      if (q && !String(t.sym || "").toLowerCase().includes(q) && !strat.toLowerCase().includes(q)) return false;
      return true;
    });

    const tBody = document.getElementById("trades-body");
    if (!filtered.length) {
      tBody.innerHTML = `<tr><td colspan="16" class="empty-cell">No matching trades.</td></tr>`;
    } else {
      tBody.innerHTML = filtered.map((t) => {
        const strat = t.sleeve || t.strategy || "";
        const ba = t.bid_at_entry !== null && t.bid_at_entry !== undefined && t.ask_at_entry !== null && t.ask_at_entry !== undefined
          ? `${fmtNum(t.bid_at_entry, 2)}/${fmtNum(t.ask_at_entry, 2)}`
          : "n/a (replay)";
        const sidePill = t.side === "LONG"
          ? `<span class="pill pill-emerald">LONG</span>`
          : `<span class="pill pill-crimson">SHORT</span>`;
        return `
          <tr>
            <td class="sticky-col mono">${esc(t.session)}</td>
            <td class="mono small">${esc(strat)}</td>
            <td class="mono"><strong>${esc(t.sym)}</strong></td>
            <td>${sidePill}</td>
            <td class="num">${esc(t.qty)}</td>
            <td class="mono">${esc(t.entry_t)}</td>
            <td class="num">${fmtNum(t.trigger_px, 2)}</td>
            <td class="mono muted small">${esc(ba)}</td>
            <td class="num">${fmtNum(t.entry_fill_px, 2)}</td>
            <td class="num">${Number(t.entry_slip_bp) >= 0 ? "+" : ""}${fmtNum(t.entry_slip_bp, 2)}</td>
            <td class="mono">${esc(t.exit_t)}</td>
            <td class="num">${fmtNum(t.exit_fill_px, 2)}</td>
            <td><span class="pill pill-muted">${esc(t.exit_reason)}</span></td>
            <td class="num">₹${fmtNum(t.fee_rs, 2)}</td>
            <td class="num ${pnlClass(t.net_rs)}"><strong>${esc(fmtInr(t.net_rs))}</strong></td>
            <td class="mono small">${fmtNum(t.mae_bp, 0)} / +${fmtNum(t.mfe_bp, 0)}</td>
          </tr>
        `;
      }).join("");
    }
    document.getElementById("trades-count-note").textContent = `Showing ${filtered.length} of ${ds.trades.length} closed cash trades.`;

    // Live options shadow trades (if any)
    const optWrap = document.getElementById("live-options-trades");
    if (state.mode === "live" && state.live.options.length > 0) {
      optWrap.hidden = false;
      optWrap.innerHTML = `
        <table class="data-table" style="margin-top:14px">
          <thead><tr><th>Session</th><th>Strategy</th><th>Tier</th><th>Expiry</th><th>Reason</th><th class="num">Fee ₹</th><th class="num">Net ₹</th></tr></thead>
          <tbody>
            ${state.live.options.map((o) => `
              <tr>
                <td class="mono">${esc(o.session)}</td>
                <td class="mono small"><strong>${esc(o.strategy)}</strong></td>
                <td><span class="pill pill-muted">${esc(o.margin_tier)}</span></td>
                <td class="mono">${esc(o.expiry || "—")}</td>
                <td>${esc(o.reason || "—")}</td>
                <td class="num">₹${fmtNum(o.fee_rs, 2)}</td>
                <td class="num ${pnlClass(o.net_rs)}"><strong>${esc(fmtInr(o.net_rs))}</strong></td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      `;
    } else {
      optWrap.hidden = true;
    }
  }

  document.getElementById("tab-live").addEventListener("click", () => { state.mode = "live"; render(); });
  document.getElementById("tab-replay").addEventListener("click", () => { state.mode = "replay"; render(); });
  document.getElementById("filter-strategy").addEventListener("change", (e) => { state.filterStrategy = e.target.value; render(); });
  document.getElementById("filter-search").addEventListener("input", (e) => { state.filterSearch = e.target.value; render(); });

  loadAll();
})();
