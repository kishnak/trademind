"""Unit tests for Flight-Recorder HTTP server, auth guards, Supabase payloads, and Nifty50 fallback."""
from pathlib import Path
import json
import tempfile
import threading
import unittest
from urllib import error, request

from flight_recorder.runner import DEFAULT_NIFTY50
from flight_recorder.server import AlertLimiter, RuntimeState, _in_entry_window, _is_rate_limit_err, start_http_server
from flight_recorder.store import FlightRecorder
from flight_recorder.supabase_sync import (
    SupabaseSync,
    build_daily_row,
    build_options_trade_row,
    build_paper_trade_row,
    deterministic_trade_id,
    spread_bp_from_quote,
)


class FlightServerAndSyncTests(unittest.TestCase):
    def test_default_nifty50_has_50_unique_symbols(self):
        self.assertEqual(len(DEFAULT_NIFTY50), 50)
        self.assertEqual(len(set(DEFAULT_NIFTY50)), 50)

    def test_alert_limiter_rate_limits(self):
        lim = AlertLimiter(cooldown_sec=900.0)
        self.assertTrue(lim.allow("stale", now_mono=100.0))
        self.assertFalse(lim.allow("stale", now_mono=200.0))
        self.assertTrue(lim.allow("other", now_mono=200.0))
        self.assertTrue(lim.allow("stale", now_mono=1001.0))

    def test_late_boot_window_and_429_helpers(self):
        self.assertTrue(_in_entry_window("09:30", "09:30", "09:40"))
        self.assertTrue(_in_entry_window("09:40", "09:30", "09:40"))
        self.assertFalse(_in_entry_window("12:46", "09:30", "09:40"))
        self.assertFalse(_in_entry_window("12:46", "09:20", "09:35"))
        self.assertTrue(_is_rate_limit_err(RuntimeError("Broker GET failed (429)")))
        self.assertFalse(_is_rate_limit_err(RuntimeError("timeout")))

    def test_supabase_payload_builders_and_noop(self):
        self.assertAlmostEqual(spread_bp_from_quote(99.9, 100.1, 100.0), 20.0, places=2)
        self.assertIsNone(spread_bp_from_quote(None, 100.1, 100.0))
        id1 = deterministic_trade_id("cash", "2026-12-30", "r1", "p1_oco", "SBIN", "09:35")
        id2 = deterministic_trade_id("cash", "2026-12-30", "r1", "p1_oco", "SBIN", "09:35")
        self.assertEqual(id1, id2)

        daily = build_daily_row(
            session="2026-12-30",
            run_id="r1",
            nifty_spot=25100.5,
            scanner_snap={"nifty_15m_pct": 0.25, "breadth": {"adv": 30, "dec": 20}},
            trades_closed=1,
            net_by_sleeve={"p1_oco": 120.5},
        )
        self.assertEqual(daily["adv"], 30)
        self.assertEqual(daily["net_by_sleeve"]["p1_oco"], 120.5)

        cash_row = build_paper_trade_row(
            session="2026-12-30",
            run_id="r1",
            sleeve="p1_oco",
            data={
                "sym": "SBIN",
                "side": "LONG",
                "qty": 10,
                "entry_t": "09:35",
                "trigger_px": 1000.0,
                "bid_at_entry": 999.8,
                "ask_at_entry": 1000.2,
                "entry_fill_px": 1000.2,
                "entry_slip_bp": 2.0,
                "exit_t": "15:10",
                "exit_fill_px": 1010.0,
                "exit_reason": "eod_1510",
                "fee_rs": 12.0,
                "net_rs": 86.0,
                "mae_bp": -5.0,
                "mfe_bp": 110.0,
            },
        )
        self.assertEqual(cash_row["spread_bp_at_entry"], 4.0)
        self.assertEqual(cash_row["gross_rs"], 98.0)

        opt_row = build_options_trade_row(
            session="2026-12-30",
            run_id="r1",
            data={
                "strategy": "opt_short_straddle_sl25",
                "margin_tier": "SHADOW_1.5L_MARGIN",
                "expiry": "2027-01-05",
                "entry_ts": "2026-12-30T09:20:00+05:30",
                "exit_ts": "2026-12-30T15:15:00+05:30",
                "reason": "eod_1515",
                "fee_rs": 120.0,
                "net_rs": 380.0,
                "legs": [{"strike": 25000}],
            },
        )
        self.assertEqual(opt_row["gross_rs"], 500.0)

        noop = SupabaseSync.from_env({})
        self.assertFalse(noop.enabled)
        self.assertFalse(noop.upsert_daily(daily))

    def test_http_endpoints_and_bearer_auth(self):
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td)
            rec = FlightRecorder("2026-12-30", base_dir=pdir, run_id="live_1")
            rec.log("paper_exit", {
                "sym": "SBIN",
                "side": "LONG",
                "qty": 10,
                "entry_t": "09:35",
                "trigger_px": 1000.0,
                "bid_at_entry": 999.9,
                "ask_at_entry": 1000.1,
                "entry_fill_px": 1000.1,
                "entry_slip_bp": 1.0,
                "exit_t": "15:10",
                "exit_fill_px": 1008.0,
                "exit_reason": "eod_1510",
                "fee_rs": 14.0,
                "net_rs": 65.0,
                "mae_bp": -4.0,
                "mfe_bp": 90.0,
            }, sleeve="p1_oco")

            # 1) Token unset -> /status and /export.csv fail closed with 503
            st_no_tok = RuntimeState(pdir)
            srv_no_tok = start_http_server(st_no_tok, host="127.0.0.1", port=0, status_token="")
            port_nt = srv_no_tok.server_address[1]
            t_nt = threading.Thread(target=srv_no_tok.serve_forever, daemon=True)
            t_nt.start()
            try:
                with request.urlopen(f"http://127.0.0.1:{port_nt}/health", timeout=3) as r:
                    h = json.loads(r.read())
                    self.assertTrue(h["ok"])
                    self.assertEqual(h["mode"], "READ_ONLY_PAPER")
                with self.assertRaises(error.HTTPError) as ctx:
                    request.urlopen(f"http://127.0.0.1:{port_nt}/status", timeout=3)
                self.assertEqual(ctx.exception.code, 503)
            finally:
                srv_no_tok.shutdown()
                srv_no_tok.server_close()

            # 2) Token set -> /status & /export.csv reject wrong token (401) and allow valid token (200)
            st = RuntimeState(pdir, supabase_enabled=True, telegram_enabled=False)
            srv = start_http_server(st, host="127.0.0.1", port=0, status_token="test-secret-token")
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                with self.assertRaises(error.HTTPError) as ctx:
                    request.urlopen(f"http://127.0.0.1:{port}/status", timeout=3)
                self.assertEqual(ctx.exception.code, 401)

                bad_req = request.Request(f"http://127.0.0.1:{port}/export.csv", headers={"Authorization": "Bearer wrong"})
                with self.assertRaises(error.HTTPError) as ctx:
                    request.urlopen(bad_req, timeout=3)
                self.assertEqual(ctx.exception.code, 401)

                ok_req = request.Request(f"http://127.0.0.1:{port}/status", headers={"Authorization": "Bearer test-secret-token"})
                with request.urlopen(ok_req, timeout=3) as r:
                    data = json.loads(r.read())
                    self.assertEqual(data["slippage_summary"]["avg_slip_bp"], 1.0)
                    self.assertEqual(len(data["recent_trades"]), 1)

                csv_req = request.Request(f"http://127.0.0.1:{port}/export.csv", headers={"Authorization": "Bearer test-secret-token"})
                with request.urlopen(csv_req, timeout=3) as r:
                    body = r.read().decode("utf-8")
                    self.assertIn("kind,session,strategy", body)
                    self.assertIn("SBIN", body)
                    self.assertIn("p1_oco", body)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
