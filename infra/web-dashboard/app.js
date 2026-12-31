(() => {
  "use strict";

  // Public read-only data endpoint (publishable key protected by row-level security).
  const DB_URL = "https://vjqhoyqirpmldgeqnwhp.supabase.co";
  const DB_ANON = "sb_publishable_Ag7_W6XIeGODd-dSn-tBRA_P1V0vamA";

  const state = {
    mode: "bt",
    cat: "intraday",
    bt: null,
    live: { loaded: false, error: null, scoreboard: [], daily: [], trades: [], options: [] },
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

  function fmtRs(n, decimals = 0) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    const num = Number(n);
    const sign = num > 0 ? "+" : num < 0 ? "−" : "";
    return `${sign}₹${Math.abs(num).toLocaleString("en-IN", { minimumFractionDigits: decimals, maximumFractionDigits: decimals })}`;
  }

  function fmtPlainRs(n, decimals = 0) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    return `₹${Math.abs(Number(n)).toLocaleString("en-IN", { minimumFractionDigits: decimals, maximumFractionDigits: decimals })}`;
  }

  function fmtNum(n, d = 1) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    return Number(n).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  function cls(n) {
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

  async function dbGet(path) {
    const res = await fetch(`${DB_URL}/rest/v1/${path}`, {
      headers: { apikey: DB_ANON, Authorization: `Bearer ${DB_ANON}` },
    });
    if (!res.ok) throw new Error(`Feed HTTP ${res.status}`);
    return res.json();
  }

  async function loadAll() {
    try {
      const r = await fetch("/data/backtest_1l_5y.json");
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      state.bt = await r.json();
    } catch (e) {
      state.bt = { error: String(e) };
    }

    try {
      const [sb, daily, trades, opts] = await Promise.all([
        dbGet("v_strategy_scoreboard?select=*&order=net_rs.desc"),
        dbGet("flight_recorder_daily?select=*&is_replay=eq.false&order=session.desc&limit=60"),
        dbGet("paper_trades?select=*&is_replay=eq.false&order=session.desc,entry_t.desc&limit=250"),
        dbGet("options_shadow_trades?select=*&is_replay=eq.false&order=session.desc,exit_ts.desc&limit=100"),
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

    draw();
  }

  function drawBarChart(containerId, items, labelKey, valKey) {
    const el = document.getElementById(containerId);
    if (!el) return;
    if (!items.length) {
      el.innerHTML = `<p class="muted small" style="margin:0">No closed rows in this view yet.</p>`;
      return;
    }
    const maxAbs = Math.max(1000, ...items.map((r) => Math.abs(Number(r[valKey] || 0))));
    const barW = 240;
    const rowH = 26;
    const labelW = 240;
    const valW = 108;
    const totalW = labelW + barW * 2 + valW;
    const midX = labelW + barW;
    const h = items.length * rowH + 18;

    const svgRows = items.map((r, i) => {
      const y = 8 + i * rowH;
      const v = Number(r[valKey] || 0);
      const len = Math.max(2, (Math.abs(v) / maxAbs) * (barW - 10));
      const x = v >= 0 ? midX : midX - len;
      const color = v >= 0 ? "#10B981" : "#EF4444";
      return `
        <text x="${labelW - 10}" y="${y + 15}" text-anchor="end" fill="#cbd5e1" font-size="11" font-family="JetBrains Mono, monospace">${esc(r[labelKey])}</text>
        <rect x="${x.toFixed(1)}" y="${y + 4}" width="${len.toFixed(1)}" height="15" rx="3" fill="${color}" fill-opacity="0.88"></rect>
        <text x="${totalW - 6}" y="${y + 15}" text-anchor="end" fill="${color}" font-size="11" font-family="JetBrains Mono, monospace">${esc(fmtRs(v, 0))}</text>
      `;
    }).join("");

    el.innerHTML = `
      <svg viewBox="0 0 ${totalW} ${h}" width="100%" style="min-width:600px;max-width:${totalW}px;display:block;margin:0 auto" role="img" aria-label="Net P&L comparison chart">
        <line x1="${midX}" y1="2" x2="${midX}" y2="${h - 6}" stroke="#3a4556" stroke-width="1"/>
        ${svgRows}
      </svg>
    `;
  }

  function yrCells(byYr, years) {
    return years.map((y) => {
      const v = byYr ? byYr[y] : undefined;
      return `<td class="num ${cls(v)}">${v === undefined ? "—" : esc(fmtRs(v, 0))}</td>`;
    }).join("");
  }

  function drawBacktest() {
    const bt = state.bt;
    if (!bt || bt.error) {
      document.getElementById("bt-table-wrap").innerHTML = `<p class="empty-cell">Could not load backtest dataset (${esc(bt?.error || "missing")}).</p>`;
      return;
    }

    document.querySelectorAll(".subtab").forEach((b) => {
      b.classList.toggle("active", b.dataset.cat === state.cat);
    });

    const wrap = document.getElementById("bt-table-wrap");
    const note = document.getElementById("bt-cat-note");

    if (state.cat === "intraday") {
      const rows = bt.intraday || [];
      drawBarChart("bt-chart", rows, "name", "net_rs");
      wrap.innerHTML = `
        <table class="data-table">
          <thead>
            <tr>
              <th class="sticky-col">Strategy</th>
              <th class="num">Trades</th>
              <th class="num">WR%</th>
              <th class="num">PF</th>
              <th class="num">Fees ₹</th>
              <th class="num">Net ₹</th>
              <th class="num">Ret%</th>
              <th class="num">DD%</th>
              <th class="num">t</th>
              <th class="num">Yr+</th>
              <th class="num">Mo+</th>
              <th class="num">2022</th>
              <th class="num">2023</th>
              <th class="num">2024</th>
              <th class="num">2025</th>
              <th class="num">2026</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map((r) => `
              <tr>
                <td class="sticky-col mono"><strong>${esc(r.name)}</strong></td>
                <td class="num">${Number(r.trades).toLocaleString("en-IN")}</td>
                <td class="num">${fmtNum(r.wr_pct, 1)}%</td>
                <td class="num">${fmtNum(r.pf, 2)}</td>
                <td class="num">${fmtPlainRs(r.fees_rs, 0)}</td>
                <td class="num ${cls(r.net_rs)}"><strong>${esc(fmtRs(r.net_rs, 0))}</strong></td>
                <td class="num ${cls(r.ret_pct)}">${r.ret_pct >= 0 ? "+" : ""}${fmtNum(r.ret_pct, 1)}%</td>
                <td class="num">${fmtNum(r.max_dd_pct, 1)}%</td>
                <td class="num">${fmtNum(r.t_stat, 2)}</td>
                <td class="num">${esc(r.yrs_green)}</td>
                <td class="num">${esc(r.mos_green)}</td>
                ${yrCells(r.by_yr, ["2022", "2023", "2024", "2025", "2026"])}
              </tr>
            `).join("")}
          </tbody>
        </table>
      `;
      note.textContent = "Base: ₹1,00,000 capital (₹50k/slot for 1× Top-2 runs, 1 bp/side assumed slip, realistic broker fees deducted). 1,227 trading sessions.";
    } else if (state.cat === "swing") {
      const rows = bt.swing || [];
      drawBarChart("bt-chart", rows, "name", "net_rs");
      wrap.innerHTML = `
        <table class="data-table">
          <thead>
            <tr>
              <th class="sticky-col">Strategy</th>
              <th>Period</th>
              <th class="num">Trades</th>
              <th class="num">Fees ₹</th>
              <th class="num">Net ₹</th>
              <th class="num">Ret%</th>
              <th class="num">CAGR%</th>
              <th class="num">DD%</th>
              <th class="num">2022</th>
              <th class="num">2023</th>
              <th class="num">2024</th>
              <th class="num">2025</th>
              <th class="num">2026</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map((r) => `
              <tr>
                <td class="sticky-col mono"><strong>${esc(r.name)}</strong></td>
                <td class="mono muted small">${esc(r.period)}</td>
                <td class="num">${esc(r.trades)}</td>
                <td class="num">${fmtPlainRs(r.fees_rs, 0)}</td>
                <td class="num ${cls(r.net_rs)}"><strong>${esc(fmtRs(r.net_rs, 0))}</strong></td>
                <td class="num ${cls(r.ret_pct)}">${r.ret_pct >= 0 ? "+" : ""}${fmtNum(r.ret_pct, 1)}%</td>
                <td class="num">${fmtNum(r.cagr_pct, 1)}%</td>
                <td class="num">${fmtNum(r.max_dd_pct, 1)}%</td>
                ${yrCells(r.by_yr, ["2022", "2023", "2024", "2025", "2026"])}
              </tr>
            `).join("")}
          </tbody>
        </table>
      `;
      note.textContent = "Low turnover keeps fees tiny (~₹1.3k–₹2.1k vs ₹88.7k intraday). Broad8 benefited from strong Gold & Silver moves; NIFTYBEES benchmark shown for context.";
    } else if (state.cat === "options_091x" || state.cat === "options_10x") {
      const rows = bt[state.cat] || [];
      drawBarChart("bt-chart", rows, "name", "net_base_rs");
      wrap.innerHTML = `
        <table class="data-table">
          <thead>
            <tr>
              <th class="sticky-col">Strategy</th>
              <th>Capital Tier</th>
              <th class="num">Trades</th>
              <th class="num">WR%</th>
              <th class="num">Fees ₹</th>
              <th class="num">Net Base ₹</th>
              <th class="num">Net Stress ₹</th>
              <th class="num">DD% (1L)</th>
              <th class="num">t</th>
              <th class="num">Yr+</th>
              <th class="num">2022</th>
              <th class="num">2023</th>
              <th class="num">2024</th>
              <th class="num">2025</th>
              <th class="num">2026</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map((r) => `
              <tr>
                <td class="sticky-col mono"><strong>${esc(r.name)}</strong></td>
                <td><span class="pill ${String(r.tier).startsWith("FITS") ? "pill-emerald" : "pill-muted"}">${esc(r.tier)}</span></td>
                <td class="num">${esc(r.trades)}</td>
                <td class="num">${fmtNum(r.wr_pct, 1)}%</td>
                <td class="num">${fmtPlainRs(r.fees_rs, 0)}</td>
                <td class="num ${cls(r.net_base_rs)}"><strong>${esc(fmtRs(r.net_base_rs, 0))}</strong></td>
                <td class="num ${cls(r.net_stress_rs)}">${esc(fmtRs(r.net_stress_rs, 0))}</td>
                <td class="num">${fmtNum(r.max_dd_pct_1L, 1)}%</td>
                <td class="num">${fmtNum(r.t_stat, 2)}</td>
                <td class="num">${esc(r.yrs_green)}</td>
                ${yrCells(r.by_yr, ["2022", "2023", "2024", "2025", "2026"])}
              </tr>
            `).join("")}
          </tbody>
        </table>
      `;
      note.textContent = state.cat === "options_091x"
        ? "Calibrated 0.91× VIX stress mode — more realistic than synthetic 1.0× VIX. Do not deploy real money before live chain bid/ask forward logs confirm."
        : "Reference synthetic 1.0× VIX mode — tends to overstate option-selling profits. Compare against Options 0.91× VIX tab before drawing conclusions.";
    } else if (state.cat === "blends") {
      const rows = bt.blends || [];
      drawBarChart("bt-chart", rows, "name", "net_rs");
      wrap.innerHTML = `
        <table class="data-table">
          <thead>
            <tr>
              <th class="sticky-col">Combined Portfolio Blend</th>
              <th class="num">Net ₹ (23–26)</th>
              <th class="num">Ret%</th>
              <th class="num">2023</th>
              <th class="num">2024</th>
              <th class="num">2025</th>
              <th class="num">2026</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map((r) => `
              <tr>
                <td class="sticky-col mono"><strong>${esc(r.name)}</strong></td>
                <td class="num ${cls(r.net_rs)}"><strong>${esc(fmtRs(r.net_rs, 0))}</strong></td>
                <td class="num ${cls(r.ret_pct)}">${r.ret_pct >= 0 ? "+" : ""}${fmtNum(r.ret_pct, 1)}%</td>
                ${yrCells(r.by_yr, ["2023", "2024", "2025", "2026"])}
              </tr>
            `).join("")}
          </tbody>
        </table>
      `;
      note.textContent = "BlendA_50Swing_50P1OCO delivered 4/4 green years — Swing carried 2025 while P1 OCO carried 2026.";
    }

    // Slippage stress table
    const slipBody = document.getElementById("slip-stress-body");
    const slipMap = bt.intraday_slip_stress || {};
    const slipRows = Object.entries(slipMap).sort((a, b) => Number(b[1]["3bp"]) - Number(a[1]["3bp"]));
    slipBody.innerHTML = slipRows.map(([name, s]) => `
      <tr>
        <td class="sticky-col mono"><strong>${esc(name)}</strong></td>
        <td class="num ${cls(s["1bp"])}">${esc(fmtRs(s["1bp"], 0))}</td>
        <td class="num ${cls(s["3bp"])}"><strong>${esc(fmtRs(s["3bp"], 0))}</strong></td>
        <td class="num ${cls(s["5bp"])}">${esc(fmtRs(s["5bp"], 0))}</td>
        <td class="num">${fmtNum(s.t_3bp, 2)}</td>
        <td class="num">${fmtNum(s.dd_3bp, 1)}%</td>
      </tr>
    `).join("");
  }

  function drawLive() {
    const live = state.live;
    const tradesCount = live.trades.length + live.options.length;
    const totalFees = live.scoreboard.reduce((a, r) => a + Number(r.fees_rs || 0), 0);
    const totalNet = live.scoreboard.reduce((a, r) => a + Number(r.net_rs || 0), 0);
    const slips = live.trades.map((t) => Number(t.entry_slip_bp)).filter((x) => Number.isFinite(x));
    const avgSlip = slips.length ? slips.reduce((a, b) => a + b, 0) / slips.length : null;

    document.getElementById("kpi-sessions").textContent = String(live.daily.length);
    document.getElementById("kpi-sessions-meta").textContent = live.daily.length
      ? `${live.daily[live.daily.length - 1].session} → ${live.daily[0].session}`
      : "Mon–Fri 09:00–15:25 IST";
    document.getElementById("kpi-trades").textContent = String(tradesCount);
    document.getElementById("kpi-trades-meta").textContent = `${live.trades.length} cash · ${live.options.length} options`;
    const netEl = document.getElementById("kpi-net");
    netEl.textContent = fmtRs(totalNet, 2);
    netEl.className = `kpi-value mono ${cls(totalNet)}`;
    document.getElementById("kpi-fees-meta").textContent = `Fees deducted: ${fmtPlainRs(totalFees, 2)}`;
    document.getElementById("kpi-slip").textContent = avgSlip !== null ? `${avgSlip >= 0 ? "+" : ""}${avgSlip.toFixed(2)} bp` : "—";
    document.getElementById("data-updated").textContent = live.daily[0]?.last_tick_ist ? `Last tick: ${live.daily[0].last_tick_ist}` : "Awaiting trades";

    drawBarChart("live-chart", live.scoreboard, "strategy", "net_rs");

    const sbBody = document.getElementById("scoreboard-body");
    sbBody.innerHTML = live.scoreboard.length
      ? live.scoreboard.map((r) => `
          <tr>
            <td class="sticky-col mono"><strong>${esc(r.strategy)}</strong></td>
            <td><span class="pill pill-muted">${esc(r.tier)}</span></td>
            <td class="num">${esc(r.trades)}</td>
            <td class="num">${fmtNum(r.wr_pct, 1)}%</td>
            <td class="num">${fmtNum(r.pf, 2)}</td>
            <td class="num">${r.avg_slip_bp === null || r.avg_slip_bp === undefined ? "n/a" : `${Number(r.avg_slip_bp) >= 0 ? "+" : ""}${fmtNum(r.avg_slip_bp, 2)}`}</td>
            <td class="num">${fmtPlainRs(r.fees_rs, 2)}</td>
            <td class="num ${cls(r.net_rs)}"><strong>${esc(fmtRs(r.net_rs, 2))}</strong></td>
            <td class="num">${esc(r.green_days)}/${esc(r.total_days)}</td>
            <td>${statusPill(r.status)}</td>
          </tr>
        `).join("")
      : `<tr><td colspan="10" class="empty-cell">No closed live forward-test trades yet (open positions close at SL or 15:10–15:15 IST).</td></tr>`;

    const dBody = document.getElementById("daily-body");
    dBody.innerHTML = live.daily.length
      ? live.daily.map((d) => {
          const top = Array.isArray(d.scanner_top) && d.scanner_top[0] ? d.scanner_top[0] : null;
          const topTxt = top ? `${top.sym} (${Number(top.gap_pct) >= 0 ? "+" : ""}${fmtNum(top.gap_pct, 2)}% · ${fmtNum(top.rvol15, 2)}×)` : "—";
          const skips = d.skip_reason_counts && Object.keys(d.skip_reason_counts).length
            ? Object.entries(d.skip_reason_counts).map(([k, v]) => `${k}:${v}`).join(", ")
            : "—";
          const dayNet = d.net_by_sleeve ? Object.values(d.net_by_sleeve).reduce((a, b) => a + Number(b || 0), 0) : 0;
          return `
            <tr>
              <td class="sticky-col mono"><strong>${esc(d.session)}</strong></td>
              <td class="num">${fmtNum(d.nifty_spot, 2)}</td>
              <td class="num ${cls(d.nifty_15m_pct)}">${d.nifty_15m_pct !== null && d.nifty_15m_pct !== undefined ? `${Number(d.nifty_15m_pct) >= 0 ? "+" : ""}${fmtNum(d.nifty_15m_pct, 3)}%` : "—"}</td>
              <td class="num">${fmtNum(d.india_vix, 2)}</td>
              <td class="mono">${d.adv ?? "—"} / ${d.dec ?? "—"}</td>
              <td class="num">${d.median_abs_gap_pct !== null && d.median_abs_gap_pct !== undefined ? `${fmtNum(d.median_abs_gap_pct, 2)}%` : "—"}</td>
              <td class="num">${d.median_rvol15 !== null && d.median_rvol15 !== undefined ? `${fmtNum(d.median_rvol15, 2)}×` : "—"}</td>
              <td class="num">${esc(d.trades_closed ?? 0)}</td>
              <td class="mono small">${esc(topTxt)}</td>
              <td class="muted small mono">${esc(skips)}</td>
              <td class="num ${cls(dayNet)}"><strong>${esc(fmtRs(dayNet, 2))}</strong></td>
            </tr>
          `;
        }).join("")
      : `<tr><td colspan="11" class="empty-cell">No live sessions logged yet.</td></tr>`;

    const sel = document.getElementById("filter-strategy");
    const uniqueStrats = [...new Set(live.trades.map((t) => t.sleeve || t.strategy))].sort();
    sel.innerHTML = `<option value="">All strategies (${uniqueStrats.length})</option>` +
      uniqueStrats.map((s) => `<option value="${esc(s)}"${s === state.filterStrategy ? " selected" : ""}>${esc(s)}</option>`).join("");

    const q = state.filterSearch.trim().toLowerCase();
    const filtered = live.trades.filter((t) => {
      const strat = t.sleeve || t.strategy || "";
      if (state.filterStrategy && strat !== state.filterStrategy) return false;
      if (q && !String(t.sym || "").toLowerCase().includes(q) && !strat.toLowerCase().includes(q)) return false;
      return true;
    });
    const tBody = document.getElementById("trades-body");
    tBody.innerHTML = filtered.length
      ? filtered.map((t) => {
          const ba = t.bid_at_entry != null && t.ask_at_entry != null ? `${fmtNum(t.bid_at_entry, 2)}/${fmtNum(t.ask_at_entry, 2)}` : "—";
          return `
            <tr>
              <td class="sticky-col mono">${esc(t.session)}</td>
              <td class="mono small">${esc(t.sleeve || t.strategy)}</td>
              <td class="mono"><strong>${esc(t.sym)}</strong></td>
              <td><span class="pill ${t.side === "LONG" ? "pill-emerald" : "pill-crimson"}">${esc(t.side)}</span></td>
              <td class="num">${esc(t.qty)}</td>
              <td class="mono">${esc(t.entry_t)}</td>
              <td class="num">${fmtNum(t.trigger_px, 2)}</td>
              <td class="mono muted small">${esc(ba)}</td>
              <td class="num">${fmtNum(t.entry_fill_px, 2)}</td>
              <td class="num">${Number(t.entry_slip_bp) >= 0 ? "+" : ""}${fmtNum(t.entry_slip_bp, 2)}</td>
              <td class="mono">${esc(t.exit_t)}</td>
              <td class="num">${fmtNum(t.exit_fill_px, 2)}</td>
              <td><span class="pill pill-muted">${esc(t.exit_reason)}</span></td>
              <td class="num">${fmtPlainRs(t.fee_rs, 2)}</td>
              <td class="num ${cls(t.net_rs)}"><strong>${esc(fmtRs(t.net_rs, 2))}</strong></td>
              <td class="mono small">${fmtNum(t.mae_bp, 0)} / +${fmtNum(t.mfe_bp, 0)}</td>
            </tr>
          `;
        }).join("")
      : `<tr><td colspan="16" class="empty-cell">No closed live trades yet.</td></tr>`;
    document.getElementById("trades-count-note").textContent = `Showing ${filtered.length} of ${live.trades.length} closed cash trades.`;
  }

  function draw() {
    const btBtn = document.getElementById("tab-bt");
    const liveBtn = document.getElementById("tab-live");
    btBtn.classList.toggle("active", state.mode === "bt");
    liveBtn.classList.toggle("active", state.mode === "live");
    btBtn.setAttribute("aria-selected", String(state.mode === "bt"));
    liveBtn.setAttribute("aria-selected", String(state.mode === "live"));

    document.getElementById("view-bt").hidden = state.mode !== "bt";
    document.getElementById("view-live").hidden = state.mode !== "live";
    document.getElementById("live-count-badge").textContent = String(state.live.daily.length);

    const banner = document.getElementById("mode-banner");
    if (state.mode === "bt") {
      banner.className = "mode-banner banner-bt";
      banner.innerHTML = `<strong>5-YEAR HISTORICAL BACKTEST (₹1,00,000 BASE · 2022–2026):</strong> 1,227 NSE trading sessions, realistic broker fees deducted. Aggregated stats &amp; yearly breakdown only (no individual historical trade rows). Check the <strong>4 Honest Findings</strong> section below before interpreting headline returns.`;
      drawBacktest();
    } else if (state.live.error) {
      banner.className = "mode-banner banner-waiting";
      banner.textContent = `Could not reach live feed (${state.live.error}). Switch to 5Y Backtest (₹1L) to inspect historical research.`;
    } else if (state.live.daily.length === 0) {
      banner.className = "mode-banner banner-waiting";
      banner.innerHTML = `<strong>Live Forward Test awaiting session:</strong> Automated paper engine runs Mon–Fri 09:00–15:25 IST (zero real orders).`;
      drawLive();
    } else {
      banner.className = "mode-banner banner-live";
      banner.innerHTML = `<strong>LIVE FORWARD PAPER TEST</strong> — Showing live non-replay records (<code>is_replay = false</code>). Latest session: <strong>${esc(state.live.daily[0].session)}</strong> (${esc(state.live.daily[0].feed_status || "LIVE")}). <em>Live paper engine currently tracks fixed 2-slot cash sizing separately from the ₹1,00,000 historical backtest.</em>`;
      drawLive();
    }
  }

  document.getElementById("tab-bt").addEventListener("click", () => { state.mode = "bt"; draw(); });
  document.getElementById("tab-live").addEventListener("click", () => { state.mode = "live"; draw(); });
  document.querySelectorAll(".subtab").forEach((btn) => {
    btn.addEventListener("click", () => { state.cat = btn.dataset.cat; drawBacktest(); });
  });
  document.getElementById("filter-strategy").addEventListener("change", (e) => { state.filterStrategy = e.target.value; drawLive(); });
  document.getElementById("filter-search").addEventListener("input", (e) => { state.filterSearch = e.target.value; drawLive(); });

  loadAll();
})();
