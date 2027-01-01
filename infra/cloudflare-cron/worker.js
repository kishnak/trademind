/**
 * Cloudflare Worker Cron keep-alive for TradeMind read-only paper server on Render Free.
 * Uses ONE simple cron trigger ("*\/10 3-9 * * *") instead of 3 weekday-range triggers
 * to stay well under the Free plan 5-trigger account limit and avoid API/range quirks.
 * Filters strictly to Mon-Fri 08:50-15:25 IST inside JS, with timeout + 1 retry on 502/503/504.
 */
function istClock(date = new Date()) {
  const ist = new Date(date.getTime() + 330 * 60 * 1000); // UTC+05:30 (India has no DST)
  const dow = ist.getUTCDay(); // 0=Sun, 1=Mon..5=Fri, 6=Sat
  const mins = ist.getUTCHours() * 60 + ist.getUTCMinutes();
  return { dow, mins, hhmm: `${String(ist.getUTCHours()).padStart(2, "0")}:${String(ist.getUTCMinutes()).padStart(2, "0")}` };
}

async function pingWithRetry(url) {
  for (let attempt = 1; attempt <= 2; attempt++) {
    try {
      const res = await fetch(url, {
        method: "GET",
        headers: { "User-Agent": "TradeMind-CF-Cron/3" },
        signal: AbortSignal.timeout(55000),
      });
      const text = await res.text();
      console.log(`attempt=${attempt} status=${res.status} body=${text.slice(0, 180)}`);
      if (res.status < 500 || attempt === 2) {
        return res.status;
      }
      await new Promise((r) => setTimeout(r, 3000));
    } catch (err) {
      console.error(`attempt=${attempt} fetch_err=${String(err)}`);
      if (attempt === 2) return -1;
      await new Promise((r) => setTimeout(r, 3000));
    }
  }
  return -1;
}

export default {
  async scheduled(event, env, ctx) {
    const url = String(env.RENDER_HEALTH_URL || "").trim();
    if (!url || !url.startsWith("https://")) {
      console.error("Invalid or missing RENDER_HEALTH_URL", event.cron);
      return;
    }
    const { dow, mins, hhmm } = istClock(new Date(event.scheduledTime || Date.now()));
    const isWeekday = dow >= 1 && dow <= 5;
    const inWindow = mins >= 8 * 60 + 50 && mins <= 15 * 60 + 25;
    if (!isWeekday || !inWindow) {
      console.log(`skip cron="${event.cron}" ist=${hhmm} dow=${dow}`);
      return;
    }
    const task = pingWithRetry(url).then((code) => {
      console.log(`done cron="${event.cron}" ist=${hhmm} final_status=${code}`);
    });
    ctx.waitUntil(task);
    await task;
  },

  async fetch(_request, env) {
    const url = String(env.RENDER_HEALTH_URL || "").trim();
    return new Response(
      JSON.stringify({ ok: true, worker: "trademind-paper-cron", target_configured: Boolean(url) }),
      { headers: { "content-type": "application/json; charset=utf-8" } }
    );
  },
};
