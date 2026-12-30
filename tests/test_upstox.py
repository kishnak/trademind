"""Broker contract tests with synthetic credentials, responses and WebSocket frames."""
from datetime import timedelta
import gzip
from importlib.util import find_spec
import json
import os
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from intraday.__main__ import sandbox
from intraday.book import Book, Journal, NotSubmitted, Order, Trade, Unsafe
from intraday.engine import Engine
from intraday.runner import arm, connect_live
from intraday.upstox import APIClient, Live, Stream, USER_AGENT, _ca_file, _tls_context, order_payload, verify_instruments
from tests.test_engine import A, CAP, NOW, STOCKS, idea, quotes


class Adapter(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.halt = Path(tmp.name)/"HALT"
        self.client = Mock()
        self.profile = dict(user_id="sample", is_active=True, exchanges=["NSE"], products=["I"])
        self.orders = []
        self.qty = 0
        self.gtt = []
        self.client.get.side_effect = self.get
        self.client.normal.return_value = True
        self.stream = Stream(STOCKS)
        self.stream.quotes = quotes()
        self.live = self.gateway()
        self.live.now = lambda: NOW
        self.book = Book.create("live", "sample", CAP)
        self.live.advance(self.book, quotes(), NOW)
        self.trade = Trade(A, "IT", 5, "breakout", NOW.isoformat(), 9900, 10200)
        self.order = Order("test", "entry", 3, 10005)

    def gateway(self):
        return Live(self.client, "sample", STOCKS, self.stream, NOW.date(), self.halt)

    def get(self, path):
        return {
            "/v2/user/profile": self.profile,
            "/v3/order/gtt": self.gtt,
            "/v2/order/retrieve-all": self.orders,
            "/v2/portfolio/short-term-positions": [
                dict(instrument_token=A, quantity=self.qty, product="I", overnight_quantity=0)],
            "/v3/user/get-funds-and-margin": {"available_to_trade": {
                "total": 99000, "cash_available_to_trade": {"total": 3000}}},
        }[path]

    def test_wrong_account_gtt_short_or_closed_market(self):
        self.profile["user_id"] = "different"
        with self.assertRaises(Unsafe):
            self.gateway()
        self.profile["user_id"] = "sample"
        self.gtt.append({"active": True})
        with self.assertRaises(Unsafe):
            self.gateway()
        self.qty = -1
        with self.assertRaises(Unsafe):
            self.live.snapshot(self.book)
        self.client.normal.return_value = False
        with self.assertRaises(Unsafe):
            self.live.advance(self.book, quotes(), NOW)
        self.client._call.assert_not_called()

    def test_real_mode_through_mock_ledger_and_gateway(self):
        def wire(path, method, payload=None):
            if method == "DELETE":
                self.assertIn("order_id=2", path)
                self.orders[-1]["status"] = "cancelled"
                return {"order_id": "2"}
            self.assertEqual((method, path), ("POST", "/v3/order/place"))
            oid = str(len(self.orders)+1)
            stop = payload["order_type"] == "SL"
            n = 0 if stop else payload["quantity"]
            self.qty += n if payload["transaction_type"] == "BUY" else -n
            self.orders.append(dict(**payload, order_id=oid, filled_quantity=n,
                                    average_price=payload["price"] if n else 0,
                                    status="trigger pending" if stop else "complete"))
            return {"order_ids": [oid]}
        self.client._call.side_effect = wire
        self.assertEqual(self.live.available(self.book), CAP)
        with Journal(self.halt.parent/"gateway.sqlite", self.book, initialize=True) as journal:
            engine = Engine(journal, self.live)
            engine.cycle(NOW, quotes())
            engine.enter(NOW, STOCKS, quotes(), [idea()], NOW)
            self.assertGreater(self.qty, 0)
            self.assertEqual(self.orders[-1]["validity"], "DAY")
            self.assertLess(self.live.available(self.book), CAP)
            engine.cycle(NOW, quotes(), emergency=True)
            self.assertEqual(self.qty, 0)
            self.assertFalse(journal.book.positions)
            self.assertEqual([r["order_type"] for r in self.orders], ["LIMIT", "SL", "LIMIT"])
            self.assertEqual([r["validity"] for r in self.orders], ["IOC", "DAY", "IOC"])
            self.assertTrue(all(r["product"] == "I" and not r["is_amo"] for r in self.orders))

    def test_live_refuses_to_remove_stop_on_changed_bid(self):
        self.book.advance(str(NOW.date()))
        self.book.trades.append(self.trade)
        buy = Order("b", "entry", 3, 10005, oid="100", status="complete",
                    filled=3, amount=30015)
        stop = Order("s", "stop", 3, 9880, trigger=9900, oid="101", status="trigger pending")
        self.trade.orders.extend([buy, stop])
        self.qty = 3
        for o in [buy, stop]:
            self.orders.append(dict(**order_payload(self.trade, o), order_id=o.oid,
                                    status=o.status, filled_quantity=o.filled,
                                    average_price=o.price/100 if o.filled else 0))
        with Journal(self.halt.parent/"changed.sqlite", self.book, initialize=True) as journal:
            engine = Engine(journal, self.live)
            # The observed target is gone by the time a cancel could be sent.
            with self.assertRaisesRegex(Unsafe, "Leaving stop"):
                engine.cycle(NOW, quotes(bid=10500))
            self.client._call.assert_not_called()
            self.assertTrue(self.book.halt)
            self.assertFalse(stop.cancelling)
            self.assertEqual(stop.status, "trigger pending")

    def test_funds_latency_cannot_reuse_an_expired_decision(self):
        with Journal(self.halt.parent/"delay.sqlite", self.book, initialize=True) as journal:
            engine = Engine(journal, self.live)
            engine.cycle(NOW, quotes())
            self.live.now = lambda: NOW+timedelta(seconds=56)
            self.stream.quotes = quotes(self.live.now())
            engine.enter(NOW, STOCKS, quotes(), [idea()], NOW)
            self.client._call.assert_not_called()
            self.assertFalse(self.book.trades)

    def test_halt_and_stale_preflight_never_submit(self):
        self.halt.touch()
        with self.assertRaises(NotSubmitted):
            self.live.place(self.trade, self.order)
        self.halt.unlink()
        self.live.now = lambda: NOW+timedelta(seconds=11)
        with self.assertRaises(NotSubmitted):
            self.live.place(self.trade, self.order)
        self.client._call.assert_not_called()

    def test_ack_must_name_exactly_one_order(self):
        self.client._call.return_value = {"order_ids": ["1", "2"]}
        with self.assertRaises(Unsafe):
            self.live.place(self.trade, self.order)
        self.assertEqual(self.client._call.call_count, 1)
        self.assertEqual(self.order.filled, 0)
        self.assertEqual(order_payload(self.trade, self.order)["price"], 100.05)

    def test_only_own_stops_can_be_cancelled(self):
        self.order.oid = "1"
        with self.assertRaises(Unsafe):
            self.live.cancel(self.order)
        self.client._call.assert_not_called()

    def test_read_only_client_permissions_and_rate_limits(self):
        api = APIClient("dummy")
        with self.assertRaises(NotSubmitted):
            api._call("/v3/order/place", "POST", {})
        with patch("intraday.upstox.time.monotonic", return_value=7):
            for _ in range(5):
                api._reserve(True)
            with self.assertRaises(Unsafe):
                api._reserve(True)
        with self.assertRaises(Unsafe):
            APIClient("dummy", trading=True)._call("/v3/order/exit-all-positions", "POST")

    def test_no_live_without_interactive_arm_and_paper_proof(self):
        args = SimpleNamespace(exit_only=False, report=None, capital=CAP)
        with patch.dict(os.environ, TM_ACCOUNT="test", TM_LIVE_TOKEN="fake"):
            with self.assertRaisesRegex(Unsafe, "report"):
                connect_live(args, STOCKS, NOW.date())
        with patch("sys.stdin.isatty", return_value=False):
            with self.assertRaisesRegex(Unsafe, "interactive"):
                arm("sample", NOW.date())
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="YES"), \
                patch("builtins.print"):
            with self.assertRaisesRegex(Unsafe, "Not armed"):
                arm("sample", NOW.date())

    def test_closed_candles_exclude_incomplete_bar(self):
        api = APIClient("dummy")
        with patch.object(api, "get") as get, patch("intraday.upstox.time.sleep"):
            get.return_value = dict(candles=[
                [at.isoformat(), 100, 101, 99, 100, 100, 0]
                for at in [NOW, NOW-timedelta(minutes=5), NOW-timedelta(days=3)]])
            history = api.closed(STOCKS, NOW)
            self.assertTrue(all(len(series) == 1 for series in history.values()))
            self.assertIn("NSE_EQ%7C", get.call_args.args[0])

    def test_candles_skips_post_close_upstox_bars(self):
        api = APIClient("dummy")
        day = NOW.date()
        with patch.object(api, "get") as get:
            get.return_value = dict(candles=[
                [f"{day}T15:35:00+05:30", 100, 101, 99, 100, 500, 0],
                [f"{day}T15:30:00+05:30", 100, 100, 100, 100, 0, 0],
                [f"{day}T15:25:00+05:30", 100, 101, 99, 100, 100, 0],
                [f"{day}T09:10:00+05:30", 99, 99, 99, 99, 0, 0],
                [f"{day}T09:15:00+05:30", 100, 101, 99, 100, 100, 0],
                ["2026-11-08T14:20:00+05:30", 100, 101, 99, 100, 100, 0],  # Sunday Muhurat
            ])
            bars = api.candles(A)
            self.assertEqual([b.start.strftime("%H:%M") for b in bars], ["09:15", "15:25"])

    def test_api_client_sets_user_agent_and_tls_handler(self):
        api = APIClient("dummy")
        with patch("intraday.upstox.request.build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value = json.dumps(
                {"status": "success", "data": {"exchange": "NSE", "status": "CLOSED"}}).encode()
            self.assertFalse(api.normal())
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual(req.get_header("User-agent"), USER_AGENT)
            handlers = opener.call_args.args
            self.assertEqual(len(handlers), 2)
            self.assertEqual(handlers[1]._context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(handlers[1]._context.check_hostname)

    def test_tls_context_falls_back_to_certifi_when_store_empty(self):
        ctx = Mock()
        ctx.cert_store_stats.return_value = {"x509_ca": 0}
        with patch("intraday.upstox.ssl.create_default_context", return_value=ctx) as create, \
                patch.dict("sys.modules", {"certifi": SimpleNamespace(where=lambda: "/fake/ca.pem")}):
            self.assertEqual(_ca_file(), "/fake/ca.pem")
            _tls_context()
            self.assertEqual(create.call_args_list[-1].kwargs, {"cafile": "/fake/ca.pem"})

    def test_instruments_and_tick_size_must_match(self):
        rows = [dict(instrument_key=k, segment="NSE_EQ", instrument_type="EQ",
                     tick_size=5, lot_size=1) for k in STOCKS]
        with patch("intraday.upstox.request.build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.side_effect = lambda: gzip.compress(json.dumps(rows).encode())
            verify_instruments(STOCKS)
            rows[0]["tick_size"] = 1
            with self.assertRaises(Unsafe):
                verify_instruments(STOCKS)

    def test_stream_parses_depth_ignores_old_ticks_and_clears_on_errors(self):
        def frame(at, ask):
            depth = dict(bidQ="99", askQ="12", bidP=99.95, askP=ask)
            m = dict(ltpc=dict(ltt=str(int(at.timestamp()*1000))),
                     marketLevel=dict(bidAskQuote=[depth]))
            return {"feeds": {A: {"fullFeed": {"marketFF": m}}}}
        self.stream.clear()
        self.stream.message(frame(NOW, 100))
        self.stream.message(frame(NOW-timedelta(seconds=2), 120))
        self.assertEqual(self.stream.snapshot()[A], quotes(depth=12)[A])
        self.stream.message({"feeds": {A: {}}})
        self.assertFalse(self.stream.snapshot())

    def test_authorized_endpoint_must_use_verified_broker_host(self):
        for uri in ["ws://x.upstox.com/?a=b", "wss://upstox.com.evil.org/?a=b",
                    "wss://z@x.upstox.com/?a=b", "wss://x.upstox.com:9000/?a=b"]:
            with self.assertRaises(Unsafe):
                Stream.endpoint(uri)
        uri = "wss://x.upstox.com/market-data-feeder?code=once"
        self.assertEqual(Stream.endpoint(uri), uri)


@unittest.skipUnless(find_spec("upstox_client"), "optional Upstox SDK")
class SdkContract(unittest.TestCase):
    def test_sandbox_sdk_request_isolated_from_live(self):
        import upstox_client as sdk
        with patch.dict(os.environ, UPSTOX_SANDBOX_ACCESS_TOKEN="fake", TM_LIVE_TOKEN="other"), \
                patch.object(sdk.ApiClient, "call_api", autospec=True) as http, patch("builtins.print"):
            http.return_value = SimpleNamespace(status="success")
            sandbox()
            client, path, method, *_ = http.call_args.args
            self.assertEqual(client.configuration.order_host, "https://api-sandbox.upstox.com")
            self.assertEqual(client.configuration.access_token, "fake")
            self.assertEqual((method, path), ("POST", "/v3/order/place"))

    def test_stream_uses_real_protobuf_schema_and_verifies_tls(self):
        from upstox_client.feeder.proto.MarketDataFeedV3_pb2 import FeedResponse
        msg = FeedResponse()
        market = msg.feeds[A].fullFeed.marketFF
        market.ltpc.ltt = int(NOW.timestamp()*1000)
        market.marketLevel.bidAskQuote.add(bidQ=99, askQ=12, bidP=99.95, askP=100)
        stream, api = Stream(STOCKS), Mock()
        api.get.return_value = {"authorized_redirect_uri": "wss://test.upstox.com/?code=once"}
        got_frame, hold = threading.Event(), threading.Event()
        def recv():
            if not got_frame.is_set() and not stream.snapshot():
                return msg.SerializeToString()
            got_frame.set()
            hold.wait(3)
            return b""
        with patch("websocket.create_connection") as connect:
            connect.return_value.recv.side_effect = recv
            stream.connect(api)
            try:
                self.assertTrue(got_frame.wait(3))
                self.assertEqual(stream.snapshot()[A], quotes(depth=12)[A])
                sslopt = connect.call_args.kwargs["sslopt"]
                self.assertEqual(sslopt["cert_reqs"], ssl.CERT_REQUIRED)
                self.assertTrue(sslopt["check_hostname"])
                if _ca_file():
                    self.assertEqual(sslopt["ca_certs"], _ca_file())
                else:
                    self.assertNotIn("ca_certs", sslopt)
                self.assertEqual(connect.call_args.kwargs["redirect_limit"], 0)
                self.assertEqual(json.loads(connect.return_value.send.call_args.args[0])["method"], "sub")
            finally:
                hold.set()
                stream.disconnect()
