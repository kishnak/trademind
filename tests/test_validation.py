"""Data quality and leakage checks for the stand-alone research harness."""
from dataclasses import replace
from datetime import timedelta
from importlib.util import find_spec
from unittest.mock import patch
import unittest

from intraday.market import BAR, BENCH
from tests.test_setups import A, END, START, STOCKS, path
from validation.audit import audit, independent_outcome, ml_probe, scans
from validation.prepare_olo import SYMBOLS, convert


def minute_tape():
    rows = []
    for symbol in SYMBOLS:
        for minute in range(350):
            at = START+timedelta(minutes=minute, seconds=59)
            rows.append([symbol, at.strftime("%d/%m/%Y"), at.strftime("%H:%M:%S"),
                         100, 101+minute % 5, 99, 100+minute % 5, minute+1, 0])
    return rows


class Alignment(unittest.TestCase):
    def test_one_minute_end_stamps_use_correct_five_minute_bucket(self):
        bars = convert(START.date(), reversed(minute_tape()))
        self.assertEqual(len(bars), 420)
        self.assertEqual(len({b.start for b in bars}), 70)
        self.assertEqual(bars[0].start, START)
        self.assertEqual(bars[1].start, START+BAR)
        self.assertEqual(bars[-1].start, START.replace(hour=15, minute=0))
        self.assertEqual(bars[-1].key, BENCH)
        b = bars[0]
        self.assertEqual((b.open, b.high, b.low, b.close, b.volume), (10000, 10500, 9900, 10400, 15))

    def test_missing_duplicate_bad_price_or_wrong_timestamp_rejects_whole_date(self):
        rows = minute_tape()
        for sample in [rows[:-1], rows+[rows[0]]]:
            with self.assertRaises(ValueError):
                convert(START.date(), sample)
        for index, value in [(1, "05/01/2025"), (2, "09:15:00"), (4, 70), (7, -1)]:
            bad = rows[0].copy()
            bad[index] = value
            with self.assertRaises(ValueError):
                convert(START.date(), [bad]+rows[1:])


class ResearchOnly(unittest.TestCase):
    def test_three_future_paths_change_labels_but_not_signal_features(self):
        features = []
        results = []
        for move in (180, 0, -180):
            rows = path("momentum", move)
            _, candidates, inputs = scans({START.date(): rows}, STOCKS)
            _, at, signal = candidates[0]
            self.assertEqual((at, signal.key), (END, A))
            features.append(inputs[(at, A)])
            results.append(independent_outcome(at, signal, rows, STOCKS, 300000))
        self.assertEqual(features[0], features[1])
        self.assertEqual(features[1], features[2])
        self.assertGreater(results[0], 0)
        self.assertLess(results[1], 0)
        self.assertLess(results[2], results[1])

    def test_isolated_and_normal_selector_are_different_experiments(self):
        report = audit(path("opening-breakout", 180), STOCKS, [300000])
        run = report["runs"]["3000.00"]
        self.assertEqual(run["forward"]["trades"], 0)
        self.assertEqual(run["exploratory"]["trades"], 1)
        self.assertEqual(run["isolated"]["opening-breakout"]["trades"], 1)
        self.assertEqual(run["isolated"]["momentum"]["trades"], 0)
        self.assertEqual(run["isolated"]["vwap-reclaim"]["trades"], 0)
        self.assertNotIn("model", report)
        self.assertNotIn("ml_diagnostic", run)

    @unittest.skipUnless(find_spec("sklearn"), "optional ML experiment")
    def test_training_only_sees_days_strictly_before_split(self):
        from sklearn.linear_model import Ridge
        original = Ridge.fit
        fit_sizes = []

        def watch_fit(self, features, labels, *args, **kwargs):
            fit_sizes.append(len(labels))
            return original(self, features, labels, *args, **kwargs)

        days = {}
        for n, move in enumerate((180, 0, -180)):
            shift = timedelta(days=n)
            rows = path("vwap-reclaim", move)
            days[(START+shift).date()] = {at+shift: {
                k: replace(bar, start=at+shift) for k, bar in row.items()}
                for at, row in rows.items()}
        _, candidates, features = scans(days, STOCKS)
        with patch.object(Ridge, "fit", watch_fit):
            run = ml_probe(days, STOCKS, 300000, candidates, features, max(days))
        self.assertEqual((run["train_days"], run["test_days"]), (2, 1))
        self.assertEqual(fit_sizes, [run["train"]])
        self.assertEqual(run["observed_positive"], 0)
        no_training = ml_probe(days, STOCKS, 300000, candidates, features, min(days))
        self.assertEqual(no_training["status"], "insufficient examples")
