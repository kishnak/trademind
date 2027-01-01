(() => {
  "use strict";

  // Read-only public data feed config (publishable key only — protected by RLS).
  // NEVER put service_role or broker tokens in browser code.
  const SUPABASE_URL = "https://vjqhoyqirpmldgeqnwhp.supabase.co";
  const SUPABASE_PUBLISHABLE_KEY = "sb_publishable_Ag7_W6XIeGODd-dSn-tBRA_P1V0vamA";

  const state = {
    mode: "bt", // "bt" | "live" | "replay"
    optIv: "091", // "091" (live-calibrated 0.91x VIX) | "100" (raw 1.0x VIX)
    bt: { loaded: false, error: null, data: null },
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

  function fmtInr(n, digits = 2) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    const num = Number(n);
    const sign = num > 0 ? "+" : num < 0 ? "−" : "";
    return `${sign}₹${Math.abs(num).toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
  }

  function fmtInr0(n) {
    return fmtInr(n, 0);
  }

  function fmtNum(n, d = 2) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    return Number(n).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  function pnlClass(n) {
    const v = Number(n || 0);
    return v > 0 ? "pos" : v < 0 ? "neg" : "muted";
  }

  function yrCell(val) {
    if (val === null || val === undefined) return `<td class="num muted">warmup</td>`;
    return `<td class="num ${pnlClass(val)}">${esc(fmtInr0(val))}</td>`;
  }

  function statusPill(status) {
    const s = String(status || "COLLECTING").toUpperCase();
    if (s === "PROMISING") return `<span class="pill pill-emerald">${esc(s)}</span>`;
    if (s === "LOSING") return `<span class="pill pill-crimson">${esc(s)}</span>`;
    if (s === "MARGIN_OVER_1L" || s === "SLIP_FRAGILE") return `<span class="pill pill-orange">${esc(s)}</span>`;
    if (s === "MIXED_WATCH" || s === "BENCHMARK") return `<span class="pill pill-blue">${esc(s)}</span>`;
    return `<span class="pill pill-amber">${esc(s)}</span>`;
  }

  async function sbGet(path) {
    const res = await fetch(`${SUPABASE_URL}/rest/v1/${path}`, {
      headers: {
        apikey: SUPABASE_PUBLISHABLE_KEY,
        Authorization: `Bearer ${SUPABASE_PUBLISHABLE_KEY}`,
      },
    });
    if (!res.ok) throw new Error(`Live feed HTTP ${res.status}`);
    return res.json();
  }

  async function loadAll() {
    const [btRes, repRes] = await Promise.allSettled([
      fetch("/data/backtest_16_1l_5y.json").then((r) => {
        if (!r.ok) throw new Error(`Backtest HTTP ${r.status}`);
        return r.json();
      }),
      fetch("/data/replay_5d.json").then((r) => {
        if (!r.ok) throw new Error(`Replay HTTP ${r.status}`);
        return r.json();
      }),
    ]);

    if (btRes.status === "fulfilled") {
      state.bt = { loaded: true, error: null, data: btRes.value };
    } else {
      state.bt.error = String(btRes.reason);
    }

    if (repRes.status === "fulfilled") {
      const d = repRes.value;
      state.replay = {
        loaded: true,
        error: null,
        scoreboard: d.scoreboard || [],
        daily: d.daily || [],
        trades: d.trades || [],
        note: d.note || "",
        generatedAt: d.generated_at_ist || "",
      };
    } else {
      state.replay.error = String(repRes.reason);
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

    render();
  }

  function renderBarChart(elId, items, labelWidth = 210) {
    const el = document.getElementById(elId);
    if (!el) return;
    if (!items.length) {
      el.innerHTML = `<p class="muted small" style="margin:0">No data to plot yet.</p>`;
      return;
    }
    const maxAbs = Math.max(1000, ...items.map((r) => Math.abs(Number(r.val || 0))));
    const barW = 240;
    const rowH = 28;
    const valW = 115;
    const totalW = labelWidth + barW * 2 + valW;
    const midX = labelWidth + barW;
    const h = items.length * rowH + 22;

    const bars = items.map((r, i) => {
      const y = 10 + i * rowH;
      const val = Number(r.val || 0);
      const len = Math.max(2, (Math.abs(val) / maxAbs) * (barW - 10));
      const x = val >= 0 ? midX : midX - len;
      const color = r.color ? r.color : (val >= 0 ? "#10B981" : "#EF4444");
      return `
        <text x="${labelWidth - 10}" y="${y + 15}" text-anchor="end" fill="#cbd5e1" font-size="11.5" font-family="JetBrains Mono, monospace">${esc(r.label)}</text>
        <rect x="${x.toFixed(1)}" y="${y + 4}" width="${len.toFixed(1)}" height="16" rx="3" fill="${color}" fill-opacity="0.88"></rect>
        <text x="${totalW - 6}" y="${y + 15}" text-anchor="end" fill="${color}" font-size="11.5" font-family="JetBrains Mono, monospace">${esc(r.text)}</text>
      `;
    }).join("");

    el.innerHTML = `
      <svg viewBox="0 0 ${totalW} ${h}" width="100%" style="min-width:560px;max-width:${totalW}px;display:block;margin:0 auto" role="img" aria-label="Net P&L after fees comparison">
        <line x1="${midX}" y1="4" x2="${midX}" y2="${h - 8}" stroke="#3a4556" stroke-width="1"/>
        ${bars}
      </svg>
    `;
  }

  function renderBacktest() {
    const bt = state.bt.data;
    const banner = document.getElementById("mode-banner");
    if (!bt) {
      banner.className = "mode-banner banner-waiting";
      banner.textContent = state.bt.error
        ? `Could not load 5Y backtest dataset (${state.bt.error}).`
        : "Loading 5-year ₹1,00,000 backtest dataset…";
      return;
    }

    const ivTag = state.optIv === "091" ? "0.91× VIX (live-calibrated)" : "1.0× VIX (raw)";
    banner.className = "mode-banner banner-live";
    banner.innerHTML = `<strong>5-YEAR BACKTEST (₹1,00,000 BASIS · ${esc(bt.meta?.period_intraday_options || "2022–2026")})</strong> — All 3 groups side by side: 7 intraday cash sleeves, frozen Core-3 ETF swing (2023–2026 active), and 8 Nifty 50 options shadow sleeves (${esc(ivTag)}, modeled Black-76). Historical research only — live paper logs are under <strong>Live Forward Test</strong>.`;

    document.getElementById("bt-updated").textContent = `Generated: ${bt.meta?.generated_at_ist || "—"}`;

    const cash = bt.intraday_cash_7 || [];
    const swing = bt.swing_1_plus_modes || [];
    const opts = bt.options_8 || [];
    const bench = bt.benchmarks || [];

    // KPIs
    const bestCash = [...cash].sort((a, b) => Number(b.net_1bp_rs) - Number(a.net_1bp_rs))[0];
    const swDef = swing.find((s) => s.is_live_default) || swing[0];
    const fitOpts = opts.filter((o) => o.fits_1L);
    const bestOpt = [...fitOpts].sort((a, b) => {
      const av = state.optIv === "091" ? a.net_091x_base : a.net_10x_base;
      const bv = state.optIv === "091" ? b.net_091x_base : b.net_10x_base;
      return Number(bv) - Number(av);
    })[0];

    document.getElementById("bt-kpi-cash").textContent = bestCash ? fmtInr0(bestCash.net_1bp_rs) : "—";
    document.getElementById("bt-kpi-cash-meta").textContent = bestCash ? `${bestCash.sleeve} · 3bp: ${fmtInr0(bestCash.net_3bp_rs)}` : "—";
    document.getElementById("bt-kpi-swing").textContent = swDef ? fmtInr0(swDef.net_0cash_rs) : "—";
    document.getElementById("bt-kpi-swing-meta").textContent = swDef ? `vol_capped · DD ${fmtNum(swDef.max_dd_pct, 1)}% · +${fmtInr0(swDef.net_65cash_rs).replace("+", "")} w/6.5%` : "—";
    if (bestOpt) {
      const optVal = state.optIv === "091" ? bestOpt.net_091x_base : bestOpt.net_10x_base;
      const optEl = document.getElementById("bt-kpi-opt");
      optEl.textContent = fmtInr0(optVal);
      optEl.className = `kpi-value mono ${pnlClass(optVal)}`;
      document.getElementById("bt-kpi-opt-meta").textContent = `${bestOpt.sleeve} (${state.optIv === "091" ? "0.91×" : "1.0×"} VIX)`;
    }
    document.getElementById("bt-kpi-span-meta").textContent = `${bt.meta?.intraday_days || 1227} NSE trading days`;

    // Group 1: Cash chart + table
    const cashSorted = [...cash].sort((a, b) => Number(b.net_1bp_rs) - Number(a.net_1bp_rs));
    renderBarChart(
      "bt-cash-chart",
      cashSorted.map((r) => ({ label: r.sleeve, val: r.net_1bp_rs, text: fmtInr0(r.net_1bp_rs) })),
      195
    );
    document.getElementById("bt-cash-body").innerHTML = cashSorted.map((r) => `
      <tr>
        <td class="sticky-col mono" title="${esc(r.description || "")}"><strong>${esc(r.sleeve)}</strong></td>
        <td class="num">${esc(r.trades)}</td>
        <td class="num">${fmtNum(r.wr_pct, 1)}%</td>
        <td class="num">${fmtNum(r.pf, 2)}</td>
        <td class="num">₹${fmtNum(r.fees_rs, 0)}</td>
        <td class="num ${pnlClass(r.net_1bp_rs)}"><strong>${esc(fmtInr0(r.net_1bp_rs))}</strong></td>
        <td class="num ${r.net_3bp_rs !== null && r.net_3bp_rs !== undefined ? pnlClass(r.net_3bp_rs) : "muted"}">${r.net_3bp_rs !== null && r.net_3bp_rs !== undefined ? esc(fmtInr0(r.net_3bp_rs)) : "—"}</td>
        <td class="num">${fmtNum(r.max_dd_pct, 1)}%</td>
        <td class="num">${fmtNum(r.t_stat, 2)}</td>
        <td class="num">${esc(r.yrs_green)}</td>
        ${yrCell(r.by_yr?.["2022"])}
        ${yrCell(r.by_yr?.["2023"])}
        ${yrCell(r.by_yr?.["2024"])}
        ${yrCell(r.by_yr?.["2025"])}
        ${yrCell(r.by_yr?.["2026"])}
        <td>${statusPill(r.status)}</td>
      </tr>
    `).join("");

    // Group 2: Swing chart + table (plus NIFTYBEES benchmark)
    const swRows = [...swing];
    const nb23 = bench.find((b) => b.name === "B_BuyHold_NIFTYBEES_23_26");
    const swChartItems = swRows.map((r) => ({
      label: r.is_live_default ? `${r.sleeve} ★` : r.sleeve,
      val: r.net_0cash_rs,
      text: fmtInr0(r.net_0cash_rs),
    }));
    if (nb23) swChartItems.push({ label: "NIFTYBEES B&H (bench)", val: nb23.net_rs, text: fmtInr0(nb23.net_rs), color: "#60a5fa" });
    renderBarChart("bt-swing-chart", swChartItems, 210);

    let swHtml = swRows.map((r) => `
      <tr>
        <td class="sticky-col mono"><strong>${esc(r.sleeve)}</strong>${r.is_live_default ? ` <span class="pill pill-emerald">LIVE DEFAULT</span>` : ""}</td>
        <td class="num">${esc(r.round_trips)}</td>
        <td class="num">₹${fmtNum(r.fees_rs, 0)}</td>
        <td class="num ${pnlClass(r.net_0cash_rs)}"><strong>${esc(fmtInr0(r.net_0cash_rs))}</strong></td>
        <td class="num ${pnlClass(r.ret_0cash_pct)}">${Number(r.ret_0cash_pct) >= 0 ? "+" : ""}${fmtNum(r.ret_0cash_pct, 1)}%</td>
        <td class="num ${pnlClass(r.net_65cash_rs)}">${esc(fmtInr0(r.net_65cash_rs))}</td>
        <td class="num">${fmtNum(r.max_dd_pct, 1)}%</td>
        <td class="num ${pnlClass(r.vs_nifty_pct)}">${Number(r.vs_nifty_pct) >= 0 ? "+" : ""}${fmtNum(r.vs_nifty_pct, 1)}%</td>
        <td class="num">${esc(r.yrs_green)}</td>
        ${yrCell(r.by_yr?.["2022"])}
        ${yrCell(r.by_yr?.["2023"])}
        ${yrCell(r.by_yr?.["2024"])}
        ${yrCell(r.by_yr?.["2025"])}
        ${yrCell(r.by_yr?.["2026"])}
        <td>${statusPill(r.status)}</td>
      </tr>
    `).join("");

    if (nb23) {
      swHtml += `
        <tr>
          <td class="sticky-col mono">NIFTYBEES B&amp;H (2023–26)</td>
          <td class="num">1</td>
          <td class="num">₹${fmtNum(nb23.fees_rs, 0)}</td>
          <td class="num ${pnlClass(nb23.net_rs)}">${esc(fmtInr0(nb23.net_rs))}</td>
          <td class="num">${Number(nb23.ret_pct) >= 0 ? "+" : ""}${fmtNum(nb23.ret_pct, 1)}%</td>
          <td class="num muted">—</td>
          <td class="num">${fmtNum(nb23.max_dd_pct, 1)}%</td>
          <td class="num muted">bench</td>
          <td class="num">3/4</td>
          ${yrCell(null)}
          ${yrCell(nb23.by_yr?.["2023"])}
          ${yrCell(nb23.by_yr?.["2024"])}
          ${yrCell(nb23.by_yr?.["2025"])}
          ${yrCell(nb23.by_yr?.["2026"])}
          <td>${statusPill("BENCHMARK")}</td>
        </tr>
      `;
    }
    document.getElementById("bt-swing-body").innerHTML = swHtml;

    // Group 3: Options (8) with 0.91x vs 1.0x VIX toggle
    const is091 = state.optIv === "091";
    document.getElementById("iv-091").classList.toggle("active", is091);
    document.getElementById("iv-100").classList.toggle("active", !is091);

    const optMapped = opts.map((o) => ({
      ...o,
      wr: is091 ? o.wr_091x : o.wr_10x,
      pf: is091 ? o.pf_091x : o.pf_10x,
      fees: is091 ? o.fees_091x : o.fees_10x,
      net_base: is091 ? o.net_091x_base : o.net_10x_base,
      net_stress: is091 ? o.net_091x_stress : o.net_10x_stress,
      max_dd: is091 ? o.max_dd_091x : o.max_dd_10x,
      t: is091 ? o.t_091x : o.t_10x,
      yrs: is091 ? o.yrs_091x : o.yrs_10x,
      by_yr: is091 ? o.by_yr_091x : o.by_yr_10x,
    })).sort((a, b) => Number(b.net_base) - Number(a.net_base));

    renderBarChart(
      "bt-opt-chart",
      optMapped.map((o) => ({
        label: o.fits_1L ? o.sleeve : `${o.sleeve} (>1L)`,
        val: o.net_base,
        text: fmtInr0(o.net_base),
        color: !o.fits_1L && o.net_base > 0 ? "#f59e0b" : undefined,
      })),
      260
    );

    document.getElementById("bt-opt-body").innerHTML = optMapped.map((o) => `
      <tr>
        <td class="sticky-col mono"><strong>${esc(o.sleeve)}</strong></td>
        <td>${o.fits_1L ? `<span class="pill pill-emerald">YES</span>` : `<span class="pill pill-orange">NO (&gt;₹1L)</span>`}</td>
        <td class="mono small">${esc(o.est_margin)}</td>
        <td class="num">${esc(o.trades)}</td>
        <td class="num">${fmtNum(o.wr, 1)}%</td>
        <td class="num">${fmtNum(o.pf, 2)}</td>
        <td class="num">₹${fmtNum(o.fees, 0)}</td>
        <td class="num ${pnlClass(o.net_base)}"><strong>${esc(fmtInr0(o.net_base))}</strong></td>
        <td class="num ${pnlClass(o.net_stress)}">${esc(fmtInr0(o.net_stress))}</td>
        <td class="num">₹${fmtNum(o.max_dd, 0)}</td>
        <td class="num">${fmtNum(o.t, 2)}</td>
        <td class="num">${esc(o.yrs)}</td>
        ${yrCell(o.by_yr?.["2022"])}
        ${yrCell(o.by_yr?.["2023"])}
        ${yrCell(o.by_yr?.["2024"])}
        ${yrCell(o.by_yr?.["2025"])}
        ${yrCell(o.by_yr?.["2026"])}
        <td>${statusPill(o.status)}</td>
      </tr>
    `).join("");

    document.getElementById("bt-opt-note").textContent = bt.meta?.options_model_notice || "";
  }

  function renderSessionView() {
    const ds = state.mode === "live" ? state.live : state.replay;
    const banner = document.getElementById("mode-banner");

    if (state.mode === "live") {
      if (state.live.error) {
        banner.className = "mode-banner banner-waiting";
        banner.textContent = `Could not reach live feed (${state.live.error}). Switch to 5Y Backtest (₹1L) or Dry-Test Replay (5d).`;
      } else if (state.live.daily.length === 0 && (state.live.trades.length + state.live.options.length) === 0) {
        banner.className = "mode-banner banner-waiting";
        banner.innerHTML = `<strong>Live Forward Test awaiting next NSE session:</strong> Automated paper engine runs Mon–Fri 08:50–15:25 IST (zero real orders).`;
      } else {
        banner.className = "mode-banner banner-live";
        banner.innerHTML = `<strong>LIVE FORWARD PAPER TEST</strong> — Showing live non-replay records (<code>is_replay = false</code>). Last session: <strong>${esc(state.live.daily[0]?.session || "—")}</strong>. Note: pre-2027-01-04 cash rows used ₹30k (₹15k/slot); options are fixed 1-lot (65 qty).`;
      }
    } else {
      banner.className = "mode-banner banner-replay";
      banner.innerHTML = `<strong>DRY-TEST REPLAY (HISTORICAL — NOT LIVE FORWARD TEST):</strong> ${esc(state.replay.note || "Real NSE Nifty 50 5m candle replay across 5 recent trading days (₹30k replay snapshot).")}`;
    }

    // Separate Cash vs Options sums — NEVER combine into one fake total!
    const cashRows = ds.scoreboard.filter((r) => !String(r.strategy || "").startsWith("opt_"));
    const optRows = ds.scoreboard.filter((r) => String(r.strategy || "").startsWith("opt_"));
    const cashNet = cashRows.reduce((a, r) => a + Number(r.net_rs || 0), 0);
    const cashFees = cashRows.reduce((a, r) => a + Number(r.fees_rs || 0), 0);
    const optNet = optRows.reduce((a, r) => a + Number(r.net_rs || 0), 0);
    const optFees = optRows.reduce((a, r) => a + Number(r.fees_rs || 0), 0);

    const slips = ds.trades.map((t) => Number(t.entry_slip_bp)).filter((x) => Number.isFinite(x));
    const avgSlip = slips.length ? slips.reduce((a, b) => a + b, 0) / slips.length : null;
    const tradesCount = ds.trades.length + (state.mode === "live" ? state.live.options.length : 0);

    document.getElementById("kpi-sessions").textContent = String(ds.daily.length);
    document.getElementById("kpi-sessions-meta").textContent = ds.daily.length
      ? `${ds.daily[ds.daily.length - 1].session} → ${ds.daily[0].session}`
      : "Awaiting session start";
    document.getElementById("kpi-trades").textContent = String(tradesCount);
    document.getElementById("kpi-trades-meta").textContent = state.mode === "live"
      ? `${state.live.trades.length} cash · ${state.live.options.length} options`
      : `${ds.trades.length} cash · options live-only`;

    const cNetEl = document.getElementById("kpi-cash-net");
    cNetEl.textContent = fmtInr(cashNet);
    cNetEl.className = `kpi-value mono ${pnlClass(cashNet)}`;
    document.getElementById("kpi-cash-fees-meta").textContent = `Fees: ₹${fmtNum(cashFees, 2)} (7 overlapping sleeves)`;

    const oNetEl = document.getElementById("kpi-opt-net");
    oNetEl.textContent = optRows.length ? fmtInr(optNet) : "live-only";
    oNetEl.className = `kpi-value mono ${optRows.length ? pnlClass(optNet) : "muted"}`;
    document.getElementById("kpi-opt-fees-meta").textContent = optRows.length
      ? `Fees: ₹${fmtNum(optFees, 2)} (1-lot, ₹1.5L–₹4L+ margin)`
      : "Omitted in historical replay";

    document.getElementById("kpi-slip").textContent = avgSlip !== null ? `${avgSlip >= 0 ? "+" : ""}${avgSlip.toFixed(2)} bp` : "—";
    document.getElementById("kpi-slip-meta").textContent = state.mode === "replay"
      ? "1.0 bp/side assumed in replay"
      : "Real live bid/ask vs trigger";
    document.getElementById("data-updated").textContent = state.mode === "replay"
      ? `Replay built: ${state.replay.generatedAt || "—"}`
      : `Last DB tick: ${state.live.daily[0]?.last_tick_ist || "awaiting open"}`;

    renderBarChart(
      "pnl-chart",
      ds.scoreboard.map((r) => ({ label: r.strategy, val: r.net_rs, text: fmtInr(r.net_rs) })),
      215
    );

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

    // Swing read-only snapshot from latest daily row
    const swWrap = document.getElementById("swing-live-body");
    const swLatest = ds.daily[0]?.swing_readonly;
    if (swLatest && swLatest.present) {
      const holdings = swLatest.holdings && Object.keys(swLatest.holdings).length
        ? Object.entries(swLatest.holdings).map(([k, v]) => `${k}: ${v.qty} @ ₹${fmtNum(v.avg_px, 2)}`).join(", ")
        : "100% Cash";
      swWrap.innerHTML = `
        <div class="swing-kv"><span>Strategy</span><strong>${esc(swLatest.strategy || "vol_capped")}</strong></div>
        <div class="swing-kv"><span>Snapshot Capital</span><strong>₹${fmtNum(swLatest.capital, 0)}</strong></div>
        <div class="swing-kv"><span>Cash Balance</span><strong>₹${fmtNum(swLatest.cash, 2)}</strong></div>
        <div class="swing-kv"><span>Last Rebalance</span><strong>${esc(swLatest.last_date || "—")}</strong></div>
        <div class="swing-kv"><span>Holdings</span><strong class="small">${esc(holdings)}</strong></div>
      `;
    } else {
      swWrap.innerHTML = `<div class="swing-kv"><span>Status</span><strong>No snapshot logged in this view (check 5Y Backtest tab)</strong></div>`;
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
        const dayCashSum = d.net_by_sleeve
          ? Object.entries(d.net_by_sleeve)
              .filter(([k]) => !k.startsWith("opt_"))
              .reduce((a, [, v]) => a + Number(v || 0), 0)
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
            <td class="num ${pnlClass(dayCashSum)}"><strong>${esc(fmtInr(dayCashSum))}</strong></td>
          </tr>
        `;
      }).join("");
    }

    // Strategy dropdown & trade ledger
    const sel = document.getElementById("filter-strategy");
    const uniqueStrats = [...new Set(ds.trades.map((t) => t.sleeve || t.strategy))].sort();
    const prevVal = state.filterStrategy;
    sel.innerHTML = `<option value="">All strategies (${uniqueStrats.length})</option>` +
      uniqueStrats.map((s) => `<option value="${esc(s)}"${s === prevVal ? " selected" : ""}>${esc(s)}</option>`).join("");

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

    // Live options shadow trades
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

  function render() {
    const btBtn = document.getElementById("tab-bt");
    const liveBtn = document.getElementById("tab-live");
    const repBtn = document.getElementById("tab-replay");

    btBtn.classList.toggle("active", state.mode === "bt");
    liveBtn.classList.toggle("active", state.mode === "live");
    repBtn.classList.toggle("active", state.mode === "replay");

    btBtn.setAttribute("aria-selected", String(state.mode === "bt"));
    liveBtn.setAttribute("aria-selected", String(state.mode === "live"));
    repBtn.setAttribute("aria-selected", String(state.mode === "replay"));

    const liveTotal = state.live.trades.length + state.live.options.length;
    document.getElementById("live-count-badge").textContent = String(liveTotal);
    document.getElementById("replay-count-badge").textContent = String(state.replay.trades.length);

    document.getElementById("view-bt").hidden = state.mode !== "bt";
    document.getElementById("view-session").hidden = state.mode === "bt";

    if (state.mode === "bt") {
      renderBacktest();
    } else {
      renderSessionView();
    }
  }

  document.getElementById("tab-bt").addEventListener("click", () => { state.mode = "bt"; render(); });
  document.getElementById("tab-live").addEventListener("click", () => { state.mode = "live"; render(); });
  document.getElementById("tab-replay").addEventListener("click", () => { state.mode = "replay"; render(); });
  document.getElementById("iv-091").addEventListener("click", () => { state.optIv = "091"; renderBacktest(); });
  document.getElementById("iv-100").addEventListener("click", () => { state.optIv = "100"; renderBacktest(); });
  document.getElementById("filter-strategy").addEventListener("change", (e) => { state.filterStrategy = e.target.value; renderSessionView(); });
  document.getElementById("filter-search").addEventListener("input", (e) => { state.filterSearch = e.target.value; renderSessionView(); });

  loadAll();
})();
