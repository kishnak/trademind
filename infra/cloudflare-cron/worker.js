/**
 * Cloudflare Worker Cron keep-alive for TradeMind read-only paper server on Render Free.
 * Schedule (IST Mon-Fri 08:50 pre-warm, 09:00-15:20 every 10 min -> UTC):
 *   - "20,30,40,50 3 * * 1-5"      (08:50 pre-warm, 09:00, 09:10, 09:20 IST)
 *   - "*\/10 4-8 * * 1-5"          (09:30 .. 14:20 IST)
 *   - "0,10,20,30,40,50 9 * * 1-5" (14:30 .. 15:20 IST)
 */
export default {
  async scheduled(event, env, ctx) {
    const url = String(env.RENDER_HEALTH_URL || "").trim();
    if (!url || !url.startsWith("https://")) {
      console.error("Invalid or missing RENDER_HEALTH_URL", event.cron);
      return;
    }
    const task = fetch(url, {
      method: "GET",
      headers: { "User-Agent": "TradeMind-CF-Cron/2" },
    }).then(async (res) => {
      const text = await res.text();
      console.log(`cron="${event.cron}" status=${res.status} body=${text.slice(0, 200)}`);
      return res.status;
    }).catch((err) => {
      console.error(`cron="${event.cron}" fetch_err=${String(err)}`);
      return -1;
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
