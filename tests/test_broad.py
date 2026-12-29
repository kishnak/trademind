"""Synthetic regression checks for the dynamic, order-free equity scanner."""
from contextlib import redirect_stderr
from datetime import date, timedelta
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from intraday.__main__ import parser
from intraday.book import Unsafe
from intraday.market import BENCH
from intraday.strategy import Idea

DEPS = all(find_spec(x) for x in ("numpy", "pandas", "sklearn", "threadpoolctl"))
if DEPS:
    import numpy as np
    from intraday.broad import data, screen
    from intraday.broad.audit import backtest
    from intraday.broad.model import RollingModel, ranked
    from intraday.broad.replay import Portfolio, Tape, label_bps
    from intraday.broad.signals import (History, FEATURES, SETUPS, Pick, Security, decision,
                                        load_events, market_mode, pattern_masks, returns, scan, ticks)

DAY = date(2026, 3, 19)


def market(n=30):
    names = np.array([f"SHARE{i}" for i in range(n)])
    state = History()
    for j in range(22):
        price = 100 - (21-j)*.1
        state.observe(DAY - timedelta(days=22-j), names, [[price, 550, 102, 98]]*n, 2000000+j)
    bars = np.tile([10000, 10050, 9995, 10040, 20000, 5, 1], (75, n, 1))
    bars[3, -1] = [10040, 10095, 10035, 10090, 42000, 5, 1]
    bars[4:, -1] = [10090, 10100, 10070, 10090, 20000, 5, 1]
    idx = np.tile([10000, 10010, 9990, 10000, 0, 5, 1], (75, 2, 1))
    idx[3:, :, 1:4] = [10040, 9990, 10030]
    return names, bars, idx, state.before(DAY)


class Cli(TestCase):
    def test_no_live_or_fixed_universe_option(self):
        p = parser()
        cmd = ["nse-watch", "--cache", "cache", "--previous-session", "2026-08-13"]
        self.assertEqual(p.parse_args(cmd).capital, 300000)
        for option in ("--live", "--universe", "--report"):
            with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                p.parse_args(cmd+[option, "x"])


@skipUnless(DEPS, "optional requirements-broad.txt")
class HistoryAndMarket(TestCase):
    def test_exact_return_offsets_and_monthly_tick_boundaries(self):
        values = np.arange(100, 122)
        np.testing.assert_allclose(returns(values), 121 / np.array([120, 116, 100]) - 1)
        np.testing.assert_array_equal(ticks(np.array([249.9, 250, 1000, 1000.1, 5001,
                                                      10001, 20000, 20001])),
                                      [1, 5, 5, 10, 50, 100, 100, 500])
        with self.assertRaises(ValueError):
            returns(values[1:])

    def test_prior_universe_and_retained_month_end(self):
        h = History()
        h.observe(date(2025, 12, 31), ["A", "OLD"], [[249, 800, 251, 248]]*2, 1000)
        for day in range(1, 24):
            symbols = ["A", "NEW"] if day == 23 else ["A", "OLD"]
            h.observe(date(2026, 1, day), symbols, [[251, 800, 251, 248]]*2, 1020)
        prior = h.before(date(2026, 1, 24))
        self.assertEqual(prior["names"].tolist(), ["A", "NEW"])
        self.assertEqual(prior["valid"].tolist(), [True, False])
        self.assertEqual(prior["tick"][0], 1)
        for day in (date(2026, 1, 23), date(2026, 2, 10)):
            with self.assertRaises(ValueError):
                h.before(day)
        with self.assertRaises(ValueError):
            h.observe(date(2026, 1, 23), ["A"], [[251, 800, 251, 248]], 100)

    def test_market_direction_demands_participation(self):
        args = [.003, .002, True, .61, .62, [.02, .01, -.01], .002]
        self.assertEqual(market_mode(*args), "trend")
        for i, value in ((1, -.01), (3, .2), (4, .3), (5, [-.01]*3)):
            alt = args.copy()
            alt[i] = value
            self.assertEqual(market_mode(*alt), "weak")
        self.assertEqual(market_mode(*args[:-1], .03), "volatile")
        self.assertEqual(market_mode(0, 0, False, .45, .4, [0]*3, .001), "range")

    def test_all_six_patterns_and_regime_veto(self):
        x = dict(rel=.01, group=.01, nifty=.003, c=100.7, vwap=100, prev=100.1,
                 prev_low=99.9, prev_vwap=100, prev_high=100.2, day=.02, week=.03, month=.02,
                 bar=8, rv=2, opening=100.3, high4=100.4, prior_high=100.5,
                 op=100, prior_low=99.5)
        trend = pattern_masks("trend", x)
        self.assertEqual(set(trend), {SETUPS[i] for i in (0, 1, 3, 4)})
        self.assertTrue(all(trend.values()))
        self.assertTrue(pattern_masks("range", dict(x, prev=99))[SETUPS[2]])
        self.assertTrue(pattern_masks("range", dict(x, prev_low=99, prev=99.4, c=99.8,
                                                    op=99.6))[SETUPS[5]])
        for mode in ("weak", "volatile", "event", "incomplete"):
            self.assertFalse(pattern_masks(mode, x))

    def test_whole_list_and_no_lookahead_on_decision_bar(self):
        names, bars, idx, h = market(2401)
        def run():
            return scan(DAY, names, bars, idx, h, {}, 300000, end=4)
        hits, stocks, log = run()
        self.assertEqual(log[-1]["covered"], 2401)
        self.assertEqual(list(stocks), ["SHARE2400"])
        self.assertEqual(hits[0].idea.setup, SETUPS[0])
        self.assertEqual(len(hits[0].features), len(FEATURES))
        bars[4:] = idx[4:] = 0
        self.assertEqual(run(), (hits, stocks, log))
        self.assertFalse(scan(DAY, names, bars, idx, h, {}, 20000, end=4)[0])
        bars[0, -1, 5] -= 1
        self.assertFalse(run()[0])
        idx[2, 1, 5] -= 1
        with self.assertRaises(ValueError):
            run()

    def test_sparse_quotes_and_missing_symbols_never_borrow_last_column(self):
        names, bars, idx, h = market()
        bars[:4, :21, 5] = 0
        hit, _, log = scan(DAY, names[1:], bars[:, 1:], idx, h, {}, 300000, end=4)
        self.assertEqual(log[-1]["covered"], 9)
        self.assertEqual(log[-1]["mode"], "incomplete")
        self.assertFalse(hit)

    def test_event_time_is_first_known_time(self):
        args = (DAY, *market(), {}, 300000)
        at = decision(DAY, 4)
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"alerts.csv"
            p.write_text("published_at,received_at,symbol,source\n"
                         "2026-03-19T09:15:00+05:30,2026-03-19T09:36:00+05:30,*,test\n")
            events = load_events(p)
            self.assertTrue(scan(*args, events, end=4)[0])
            self.assertFalse(scan(*args, [(at, "SHARE29")], end=4)[0])
            self.assertTrue(scan(*args, [(at-timedelta(hours=1), "*")], end=4)[0])
            self.assertEqual(scan(*args, events, end=5)[2][-1]["mode"], "event")
            p.write_text(p.read_text().replace("+05:30", ""))
            with self.assertRaises(ValueError):
                load_events(p)

    def test_duplicate_minute_and_incomplete_source_set(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"NSE"/"19032026.zip"
            p.parent.mkdir()
            with ZipFile(p, "w") as z:
                z.writestr("test.csv", "Ticker,Date,Time,Open,High,Low,Close,Volume\n" +
                           "ABC.NSE,19/03/2026,09:15:59,99,101,98,100,10\n"*2)
            with self.assertRaises(ValueError):
                data.minutes(p, DAY, False)
            with self.assertRaises(ValueError):
                data.sources(tmp)
            with self.assertRaises(ValueError):
                backtest(tmp, 300000, 100, 1)


@skipUnless(DEPS, "optional requirements-broad.txt")
class RankingReplay(TestCase):
    def test_fit_requires_prior_days_and_can_discriminate(self):
        model = RollingModel()
        a = Pick(4, Idea("A", SETUPS[0], 2, 10000, 50), (0.,)*len(FEATURES))
        b = Pick(4, Idea("B", SETUPS[0], 1, 10000, 50), (1.,)*len(FEATURES))
        self.assertFalse(model.fit_before(DAY)["fitted"])
        self.assertEqual(model.predict(DAY, [a]), [None])
        for j in range(61):
            model.observe(DAY-timedelta(days=61-j), [a, b]*15, [-10, 40]*15)
        with self.assertRaises(ValueError):
            model.fit_before(DAY-timedelta(days=1))
        fit = model.fit_before(DAY)
        self.assertEqual(fit["training_examples"], 1800)
        self.assertEqual(fit["active_days"], 60)
        pred = model.predict(DAY, [a, b])
        self.assertLess(pred[0], 0)
        self.assertGreater(pred[1], 0)
        self.assertEqual(ranked([a,b], pred, model.eligible, "approved"), [b])
        self.assertEqual(ranked([a,b], pred, {}, "approved"), [])
        self.assertEqual(ranked([a,b], pred, {}, "rules"), [a,b])
        self.assertEqual(ranked([a,b], pred, {}, "ml"), [b,a])
        self.assertFalse(ranked([a,b], [-1, None], model.eligible, "approved"))
        model.observe(DAY, [a], [5])
        with self.assertRaises(ValueError):
            model.predict(DAY, [a])

    def test_no_fill_without_open_and_labels_do_not_change_cash(self):
        names, bars, idx, h = market()
        picks, stocks, _ = scan(DAY, names, bars, idx, h, {}, 300000, end=4)
        portfolio = Portfolio(300000)
        tape = Tape(DAY, names, bars, stocks)
        self.assertIsNotNone(label_bps(tape, picks[0], 300000))
        self.assertEqual(portfolio.log.book.cash, 300000)
        trades = portfolio.day(tape, picks)
        self.assertEqual(len(trades), 1)
        self.assertFalse(portfolio.log.book.positions)
        self.assertEqual(portfolio.log.book.cash, 300000+trades[0].flow)
        self.assertGreater(portfolio.summary()["fees"], 0)
        bars[4, -1, 6] = 0
        self.assertIsNone(label_bps(Tape(DAY, names, bars, stocks), picks[0], 300000))

    def test_delayed_held_quote_cannot_finance_simultaneous_entry(self):
        names, bars, idx, h = market()
        picks, stocks, _ = scan(DAY, names, bars, idx, h, {}, 300000, end=4)
        stocks["SHARE0"] = Security("SHARE0", "OTHER", 1)
        picks.append(Pick(5, Idea("SHARE0", SETUPS[0], 1, 10000, 50), ()))
        bars[5, -1, 5:] = [4, 0]
        account = Portfolio(300000)
        trades = account.day(Tape(DAY, names, bars, stocks), picks)
        self.assertEqual(len(trades), 1)
        self.assertEqual(account.counters["deferred_entry_candidates"], 1)

    def test_scan_only_reports_unscored_until_model_exists(self):
        model = RollingModel()
        model.fit_before(DAY)
        out = screen.snapshot(DAY, *market(), {}, 300000, [], 4, model)
        self.assertEqual(out["signals"], 1)
        self.assertEqual(out["unscored"], 1)
        self.assertEqual(out["approvals"], 0)
        self.assertFalse(out["actions_enabled"])


@skipUnless(DEPS, "optional requirements-broad.txt")
class DataOnly(TestCase):
    def test_current_master_filters_and_suspensions(self):
        eq = dict(segment="NSE_EQ", instrument_type="EQ", lot_size=1,
                  instrument_key="NSE_EQ|INE111A01001", trading_symbol="ONE", tick_size=5.)
        two = dict(eq, instrument_key="NSE_EQ|INE111A01002", trading_symbol="TWO")
        fund = dict(eq, instrument_key="NSE_EQ|INF111A01003", trading_symbol="ETF")
        rows = screen.equities([eq, two, fund], [eq], [])
        self.assertEqual(list(rows.values()), [("ONE", 5, True), ("TWO", 5, False)])
        self.assertFalse(screen.equities([eq], [eq], [eq]))
        with self.assertRaises(Unsafe):
            screen.equities([eq, eq], [eq], [])

    @patch("intraday.broad.screen.time.sleep")
    def test_batch_limits_ignore_live_and_stale_candles(self, _):
        api = Mock(trading=False)
        at = decision(DAY, 4)
        keys = [BENCH, screen.WIDE_KEY] + [f"S{i}" for i in range(500)]
        def fetch(path):
            q = parse_qs(urlsplit(path).query)
            self.assertEqual(q["interval"], ["I1"])
            batch = q["instrument_key"][0].split(",")
            self.assertLessEqual(len(batch), 250)
            return {k: dict(instrument_token=k, live_ohlc=dict(close=9999), prev_ohlc=dict(
                open=100, high=101, low=99, close=100.5, volume=100,
                ts=int(at.timestamp()*1000)-(60000 if k == "S0" else 0))) for k in batch}
        api.get.side_effect = fetch
        result = screen.closed_minute(api, keys, at)
        self.assertEqual(api.get.call_count, 3)
        self.assertEqual(result["S1"][3], 10050)
        self.assertNotIn("S0", result)
        with self.assertRaises(Unsafe):
            screen.closed_minute(api, keys[1:3], at)
        api.trading = True
        with self.assertRaises(Unsafe):
            screen.closed_minute(api, keys, at)

    def test_missing_minutes_are_visible(self):
        block = np.tile([100, 110, 90, 100, 5], (5, 2, 1))
        block[0, 1] = 0
        rows = screen.aggregate(block)
        self.assertEqual(rows[:, 4:].tolist(), [[25, 5, 1], [20, 4, 0]])
        with self.assertRaises(ValueError):
            screen.aggregate(block[1:])


@skipUnless(DEPS, "optional requirements-broad.txt")
class Headlines(TestCase):
    def setUp(self):
        from intraday.broad.news import stamps
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.batches = list(stamps(DAY))

    def write_batch(self, i, titles, delay=0, observed=False):
        import json
        stamp, due = self.batches[i]
        doc = dict(batch=stamp, available=(due+timedelta(minutes=delay)).isoformat(),
                   items=[[f"https://example.org/{i}/{j}", t] for j, t in enumerate(titles)],
                   observed=observed)
        (self.root/f"{stamp}.json").write_text(json.dumps(doc))

    def test_archive_extraction_validates_record_time_and_decodes_entities(self):
        from intraday.broad.gdelt import extract
        from io import BytesIO
        stamp, _ = self.batches[0]
        row = [stamp+"-5", stamp, "1", "example.org", "https://example.org/news"] + [""]*21
        row.append("<PAGE_TITLE>Nifty &amp; Sensex rise</PAGE_TITLE>")
        out = BytesIO()
        with ZipFile(out, "w") as z:
            z.writestr("news.csv", "\t".join(row)+"\n")
        self.assertEqual(extract(out.getvalue(), stamp),
                         [("https://example.org/news", "Nifty & Sensex rise")])
        with self.assertRaises(ValueError):
            extract(out.getvalue(), self.batches[1][0])

    def test_deduplication_prior_clock_and_causal_scoring(self):
        from intraday.broad.news import NewsDay
        now = decision(DAY, 4)
        self.write_batch(0, ["Nifty 50 rises", "Nifty 50 rises | wire", "SHARE29 profit jumps"])
        self.write_batch(1, ["Nifty 50 crashes", "Nifty 50 rises"])
        names, bars, idx, hist = market()
        source = NewsDay(self.root, DAY, names)
        early = NewsDay(self.root, DAY, names, through=now)
        self.assertEqual(source.context(now), early.context(now))
        self.assertEqual(len(source.latest(now)), 2)
        self.assertEqual(source.summary["relevant"], 3)
        args = (DAY, names, bars, idx, hist, {}, 300000)
        hit, _, log = scan(*args, end=4, news=source)
        self.assertEqual(hit[0].features[-4:], (1, 1, 1, 1))
        self.assertEqual(log[-1]["mode"], "trend")
        self.assertEqual(scan(*args, end=15, news=source)[2][-1]["mode"], "news-risk")
        self.assertEqual(scan(*args, end=27, news=source)[2][-1]["mode"], "news-missing")

    def test_severe_company_notice_only_pauses_affected_symbol(self):
        from intraday.broad.news import NewsDay
        names, bars, idx, hist = market()
        self.write_batch(0, ["SHARE29 shares trading suspended"])
        news = NewsDay(self.root, DAY, names)
        self.assertEqual(news.context(decision(DAY, 4))[-1], {"SHARE29"})
        self.assertFalse(scan(DAY, names, bars, idx, hist, {}, 300000, end=4, news=news)[0])

    def test_receipt_never_backdated_and_missing_feed_blocks(self):
        from intraday.broad.news import NewsDay
        args = (DAY, *market(), {}, 300000)
        self.write_batch(0, ["Sensex rises"], delay=7, observed=True)
        feed = NewsDay(self.root, DAY, [], live=True)
        self.assertFalse(scan(*args, end=4, news=feed)[0])
        self.assertFalse(feed.latest(decision(DAY, 4)))
        self.assertTrue(feed.context(decision(DAY, 5))[0]["available"])
        self.write_batch(0, [], delay=-1)
        with self.assertRaises(ValueError):
            NewsDay(self.root, DAY, [])
        self.write_batch(0, [])
        with self.assertRaises(ValueError):
            NewsDay(self.root, DAY, [], live=True)

    def test_dated_name_matching_avoids_sports_and_common_stock_words(self):
        from intraday.broad.news import NewsDay
        from intraday.broad.signals import industries
        m = self.root/"sectors.csv"
        m.write_text("Company Name,Symbol,Industry\nExample Motors Ltd.,EXMOTOR,Auto\n")
        self.write_batch(0, ["New RBI single in second inning sets record",
                             "TECH stocks in FOCUS on BSE", "Example Motors shares drop",
                             "RBI announces surprise rate hike"])
        feed = NewsDay(self.root, DAY, ["TECH", "FOCUS", "BSE", "EXMOTOR"], sectors=industries(m))
        stats, related, pause = feed.context(decision(DAY, 4))
        self.assertEqual(related, {"EXMOTOR": (1, -1)})
        self.assertEqual(stats["market_count"], 1)
        self.assertIn("*", pause)

    def test_live_clock_uses_actual_download_time(self):
        from intraday.broad.gdelt import record_due
        from intraday.broad.news import NewsDay
        now = decision(DAY, 4)
        with patch("intraday.broad.gdelt.fetch", return_value=[
                ("https://example.org/x", "Nifty 50 rises")]) as fetch, \
                patch("intraday.broad.gdelt.datetime") as clock:
            clock.now.return_value = now + timedelta(seconds=1)
            record_due(self.root, now)
            record_due(self.root, now)
        fetch.assert_called_once()
        feed = NewsDay(self.root, DAY, [], live=True)
        self.assertFalse(feed.latest(now))
        self.assertEqual(len(feed.latest(now+timedelta(seconds=1))), 1)


@skipUnless(DEPS, "optional requirements-broad.txt")
class MarketWatch(TestCase):
    def test_complete_read_only_day_with_dynamic_universe_and_news(self):
        from contextlib import redirect_stdout
        from datetime import datetime
        import json
        from types import SimpleNamespace
        from intraday.broad.news import stamps
        names, bars, idx, hist = market(2401)
        model = RollingModel()
        training = model.fit_before(DAY)
        quotes = {f"NSE_EQ|INE{i:09d}": (s, 1, True) for i, s in enumerate(names)}
        origin = decision(DAY, 0)

        class Clock(datetime):
            current = origin

            @classmethod
            def now(cls, tz=None):
                return cls.current

            @classmethod
            def sleep(cls, seconds):
                cls.current += timedelta(seconds=seconds)

        def minute(client, keys, at):
            self.assertFalse(client.trading)
            self.assertEqual(len(keys), 2403)
            j = (at-origin).seconds // 300
            stocks = {k: tuple(bars[j, i, :5]) for i, k in enumerate(quotes)}
            stocks[BENCH], stocks[screen.WIDE_KEY] = idx[j, 0, :5], idx[j, 1, :5]
            return stocks

        prior = DAY-timedelta(days=1)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = SimpleNamespace(cache=root, previous_session=prior, sectors=None, events=None,
                                   capital=300000, workers=1, news_dir=root)
            for stamp, at in stamps(DAY):
                doc = dict(batch=stamp, available=at.isoformat(), observed=True,
                           items=[["https://example.org/one", "Sensex rises"]])
                (root/f"{stamp}.json").write_text(json.dumps(doc))
            output = StringIO()
            with patch("intraday.runner.HALT", root/"HALT"), patch.object(screen, "datetime", Clock), \
                    patch.object(screen.time, "sleep", Clock.sleep), \
                    patch.object(screen, "dates", return_value=[root/f"{prior}.npz"]), \
                    patch.object(screen, "fit_screen", return_value=(model, hist, training)), \
                    patch.object(screen, "master_rows", return_value=[]), \
                    patch.object(screen, "equities", return_value=quotes), \
                    patch.object(screen.APIClient, "normal", return_value=True), \
                    patch.object(screen.APIClient, "_call", side_effect=AssertionError("unexpected HTTP")), \
                    patch.object(screen, "closed_minute", side_effect=minute) as calls, redirect_stdout(output):
                screen.watch(args, "fake")
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(calls.call_count, 320)
            self.assertEqual(len(rows), 62)
            self.assertEqual(rows[0]["universe"], 2401)
            self.assertEqual(rows[1]["as_of"]["time"], "09:35")
            self.assertEqual(rows[1]["as_of"]["news"]["market_count"], 1)
            self.assertEqual(rows[-1]["as_of"]["time"], "14:35")
            self.assertTrue(all(not r["actions_enabled"] for r in rows[1:]))
