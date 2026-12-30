"""Unit tests for the broad read-only Flight-Recorder package."""
from pathlib import Path
import tempfile
import unittest

from flight_recorder.intraday_paper import (
    check_oco_trigger,
    check_pdh_pdl_sweep,
    make_fill_price,
    simulate_cash_day,
    upstox_intraday_fee,
)
from flight_recorder.options_paper import OptionsShadowLedger, compact_chain_snapshot, option_order_fee
from flight_recorder.store import FlightRecorder, build_scoreboard


class FlightRecorderTests(unittest.TestCase):
    def test_fees_positive_and_realistic(self):
        eq_fee = upstox_intraday_fee(15000.0, 15000.0)
        self.assertGreater(eq_fee, 10.0)
        self.assertLess(eq_fee, 25.0)
        opt_sell = option_order_fee(10000.0, is_sell=True)
        opt_buy = option_order_fee(10000.0, is_sell=False)
        self.assertAlmostEqual(opt_sell - opt_buy, 15.0 - 0.3, delta=0.5)

    def test_oco_trigger_and_sweep(self):
        self.assertEqual(check_oco_trigger([100, 106, 99, 105], 105, 95), (1, 105.0, 95))
        self.assertEqual(check_oco_trigger([100, 104, 94, 96], 105, 95), (-1, 95.0, 105))
        self.assertEqual(check_oco_trigger([100, 106, 94, 100], 105, 95), (0, 0.0, 0.0))
        # Bullish PDL sweep & reclaim inside
        sd, stop = check_pdh_pdl_sweep([99.8, 100.6, 99.4, 100.3], pdh=103.0, pdl=100.0)
        self.assertEqual(sd, 1)
        self.assertLess(stop, 99.4)

    def test_fill_price_uses_live_bid_ask(self):
        fill_l, slip_l = make_fill_price(100.0, 1, bid=99.9, ask=100.2)
        self.assertEqual(fill_l, 100.2)
        self.assertAlmostEqual(slip_l, 20.0, places=1)
        fill_s, slip_s = make_fill_price(100.0, -1, bid=99.8, ask=100.1)
        self.assertEqual(fill_s, 99.8)
        self.assertAlmostEqual(slip_s, 20.0, places=1)

    def test_broad_replay_and_scoreboard(self):
        def bar(o, h, l, c, v):
            return [o, h, l, c, v]

        univ = {
            "INPLAY": {
                "09:15": bar(102, 103, 101.5, 102.5, 2000),
                "09:20": bar(102.5, 103.5, 102, 103.0, 2000),
                "09:25": bar(103.0, 104.0, 102.5, 103.8, 2000),
                "09:30": bar(103.8, 104.5, 103.5, 104.4, 1500),
                "09:35": bar(104.4, 106.0, 104.0, 105.8, 1500),
                "15:10": bar(105.5, 105.7, 105.0, 105.2, 500),
            },
            "BORING": {
                "09:15": bar(100.1, 100.5, 99.9, 100.2, 500),
                "09:20": bar(100.2, 100.6, 100.0, 100.3, 500),
                "09:25": bar(100.3, 100.7, 100.1, 100.4, 500),
                "09:30": bar(100.4, 100.5, 100.2, 100.3, 300),
                "15:10": bar(100.2, 100.4, 100.0, 100.1, 300),
            },
        }
        nifty = {
            "09:15": bar(20000, 20030, 19990, 20020, 0),
            "09:20": bar(20020, 20040, 20010, 20035, 0),
            "09:25": bar(20035, 20050, 20020, 20045, 0),
            "09:30": bar(20045, 20060, 20030, 20055, 0),
            "09:35": bar(20055, 20070, 20040, 20065, 0),
            "15:10": bar(20100, 20120, 20090, 20110, 0),
        }
        snap, positions = simulate_cash_day(
            univ, {"INPLAY": 100.0, "BORING": 100.0},
            {"INPLAY": [2000.0] * 10, "BORING": [1500.0] * 10}, nifty,
            prev_highs={"INPLAY": 101.0, "BORING": 101.0}, prev_lows={"INPLAY": 99.0, "BORING": 99.0},
        )
        sleeves = {p.sleeve for p in positions}
        self.assertIn("p1_oco", sleeves)
        self.assertIn("p1_chase_open", sleeves)
        self.assertIn("b1_d3_d2", sleeves)
        self.assertIn("orb15_all50_blind", sleeves)
        self.assertEqual(snap["breadth"]["adv"], 2)

        with tempfile.TemporaryDirectory() as td:
            rec = FlightRecorder("2026-12-30", base_dir=Path(td), run_id="t1")
            rec.log("scanner_snapshot", snap, sleeve="scanner")
            for p in positions:
                rec.log("paper_fill", p.to_fill_dict(), sleeve=p.sleeve)
                rec.log("paper_exit", p.to_exit_dict(), sleeve=p.sleeve)
            rp = rec.write_report()
            self.assertIn("Breadth", rp.read_text(encoding="utf-8"))
            sb = build_scoreboard(Path(td), include_replay=True)
            self.assertGreaterEqual(len(sb["rows"]), 4)
            self.assertEqual(sb["rows"][0]["status"], "COLLECTING")

    def test_options_shadow_suite_real_bid_ask(self):
        strikes = []
        for off in (-500, -350, -300, -200, -150, 0, 150, 200, 300, 500):
            k = 25000.0 + off
            px = max(15.0, 120.0 - abs(off) * 0.2)
            strikes.append({
                "underlying_spot_price": 25000.0,
                "strike_price": k,
                "call_options": {"market_data": {"ltp": px, "bid_price": px - 0.5, "ask_price": px + 0.5, "oi": 1000, "volume": 500}, "option_greeks": {"iv": 12.0, "delta": 0.5}},
                "put_options": {"market_data": {"ltp": px, "bid_price": px - 0.5, "ask_price": px + 0.5, "oi": 1000, "volume": 500}, "option_greeks": {"iv": 11.5, "delta": -0.5}},
            })

        with tempfile.TemporaryDirectory() as td:
            led = OptionsShadowLedger(Path(td) / "opt_state.json")
            s0 = compact_chain_snapshot(strikes, india_vix=13.0, expiry="2027-01-05")
            opened_i = led.open_intraday_suite(s0, "2027-01-01T09:20:00+05:30")
            opened_w = led.open_weekly_suite(s0, "2027-01-01T09:30:00+05:30")
            opened_o = led.open_orb_option(s0, "2027-01-01T09:45:00+05:30", 1, 24950.0)
            self.assertEqual(len(opened_i), 5)
            self.assertEqual(len(opened_w), 2)
            self.assertIsNotNone(opened_o)
            # Force intraday exit closes 6 intraday positions, keeps 2 weekly open
            closed = led.update_all(s0, "2027-01-01T15:15:00+05:30", force_intraday=True, force_weekly=False)
            self.assertEqual(len(closed), 6)
            still_open = [k for k, v in led.state["positions"].items() if v is not None]
            self.assertEqual(sorted(still_open), ["wk_bps", "wk_ic"])


if __name__ == "__main__":
    unittest.main()
