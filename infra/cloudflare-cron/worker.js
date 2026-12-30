/**
 * Cloudflare Worker Cron keep-alive for TradeMind read-only paper server on Render Free.
 * Schedule (IST Mon-Fri 09:10-15:20 every 10 min -> UTC):
 *   - "40,50 3 * * 1-5"          (09:10, 09:20 IST)
 *   - "*\/10 4-8 * * 1-5"        (09:30 .. 14:20 IST)
 *   - "0,10,20,30,40,50 9 * * 1-5" (14:30 .. 15:20 IST)
 *
 * Set RENDER_HEALTH_URL (e.g. https://trademind-flight-recorder.onrender.com/health)
 * as a Worker environment variable once Render creates the service URL.
 */
export default {
  async scheduled(event, env, ctx) {
    const url = (env.RENDER_HEALTH_URL || "").trim();
    if (!url) {
      console.log("RENDER_HEALTH_URL not set yet — skipping ping", event.cron);
      return;
    }
    if (!url.startsWith("https://")) {
      console.error("Refusing non-HTTPS RENDER_HEALTH_URL");
      return;
    }
    ctx.waitUntil((async () => {
      const started = Date.now();
      try {
        const res = await fetch(url, {
          method: "GET",
          headers: { "User-Agent": "TradeMind-CF-Cron/1" },
          redirect: "error",
        });
        const ms = Date.now() - started;
        const body = await res.text();
        console.log(`ping status=${res.status} ms=${ms} cron="${event.cron}" body=${body.slice(0, 240)}`);
      } catch (err) {
        console.error(`ping error cron="${event.cron}":`, String(err));
      }
    })());
  },

  async fetch(request, env) {
    const configured = Boolean((env.RENDER_HEALTH_URL || "").trim());
    return new Response(
      JSON.stringify({ ok: true, worker: "trademind-paper-cron", target_configured: configured }),
      { headers: { "content-type": "application/json; charset=utf-8" } }
    );
  },
};
