"""Regression tests for the daily scanner, old adapters and cash accounting."""
from importlib.util import find_spec
import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class Legacy(unittest.TestCase):
    def test_no_legacy_order_entry_even_with_live_env(self):
        for root in map(Path, [".", "trademind_v4_final", "trademind_v5_complete"]):
            with self.subTest(root=root), patch.dict(os.environ, TRADING_MODE="live"):
                with patch.dict(sys.modules, {"dotenv": SimpleNamespace(load_dotenv=lambda: None)}):
                    cfg = runpy.run_path(str(root/"config/settings.py"))
                self.assertEqual(cfg["TRADING_MODE"], "paper")
                adapter = runpy.run_path(str(root/"agent/live_trader.py"))["LiveTrader"]
                with self.assertRaisesRegex(RuntimeError, "disabled"):
                    adapter()

    def test_scanner_buy_has_no_execution_side_effects(self):
        parts = {"config.watchlist": SimpleNamespace(WATCHLIST=["DEMO.NS"]),
                 "data.fetcher": Mock(), "signals.technical": Mock(), "signals.sentiment": Mock(),
                 "signals.combiner": Mock(), "risk.position_sizer": Mock()}
        with patch.dict(sys.modules, parts), patch.dict(os.environ, TRADING_MODE="live"):
            agent = runpy.run_path("agent/brain.py")["TradeMindAgent"](3000)
            agent.analyse_stock = Mock(return_value=dict(ticker="DEMO.NS", signal="BUY",
                                                        confidence="High", final_score=.95))
            results = agent.scan_all()
        self.assertEqual(results[0]["signal"], "BUY")
        self.assertFalse(agent.open_trades)
        self.assertEqual(agent.mode, "scan")

    def test_cash_is_never_reset_when_zero(self):
        cfg = SimpleNamespace(TOTAL_CAPITAL=3000, RISK_PER_TRADE_PCT=.5, MAX_SL_PCT=7.,
                              MIN_RR_RATIO=2, MAX_OPEN_TRADES=2, MAX_DAILY_LOSS_PCT=1.5)
        with patch.dict(sys.modules, {"config.settings": cfg}):
            calculate = runpy.run_path("risk/position_sizer.py")["calculate_position"]
        for invalid in (0, -1, float("nan")):
            self.assertFalse(calculate(100, 99, invalid)["valid"])
        self.assertLessEqual(calculate(100, 99.99, 3000)["capital_used"], 3000)

    @unittest.skipUnless(find_spec("pandas") and find_spec("numpy"), "optional legacy dependencies")
    def test_both_exits_return_principal(self):
        import pandas as pd
        fetcher, tech, risk = Mock(), Mock(), Mock()
        cfg = SimpleNamespace(BACKTEST_RESULTS_PATH="unused", BUY_SCORE_THRESHOLD=.65)
        modules = {"data.fetcher": fetcher, "signals.technical": tech,
                   "config.settings": cfg, "risk.position_sizer": risk}
        with patch.dict(sys.modules, modules):
            run = runpy.run_path("backtest/engine.py")["run_backtest"]
        tech.compute_indicators.side_effect = lambda x: x
        tech.score_technical.side_effect = lambda d: dict(score=int(len(d) == 59), trend="up")
        risk.calculate_position.return_value = dict(valid=True, qty=2, capital_used=200, target_1=114)
        for high, low, expected in [(114, 97, 3028), (105, 93, 2986)]:
            df = pd.DataFrame(dict(Close=[100]*60, High=[101]*59+[high], Low=[99]*59+[low]))
            fetcher.fetch_ohlcv.return_value = df
            with patch("builtins.print"), patch.object(pd.DataFrame, "to_csv"):
                m = run("DEMO.NS", 3000)
            self.assertEqual(m["final_capital"], expected)
            self.assertEqual(m["total_pnl"], expected-3000)
