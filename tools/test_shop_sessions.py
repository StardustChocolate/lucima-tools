"""A queued shop request must never act on a replacement login or its shelf."""
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend import appcore, server
from backend.secret_shop import ShopGuard
from backend.task_state import TaskState, WaitCancelled, account_task


class ShopSessionTests(unittest.TestCase):
    def setUp(self):
        self.run = {"id": "31f2ab93", "round": 8, "epoch": "first", "revision": 2}
        self.client = Mock()
        self.client.inventory_meta.return_value = {"inventoryEpoch": "first"}
        self.account = SimpleNamespace(client=self.client, lock=threading.Lock(),
                                       state_revision=2, shop_shelf=["shelf"], shop_guard=ShopGuard(),
                                       shop_shelves={}, task_state=TaskState())
        self.require = self.enterContext(patch.object(appcore, "_require", return_value=self.account))
        self.lookup = self.enterContext(patch.object(appcore.accounts, "get", return_value=self.account))
        self.enterContext(patch.object(appcore, "_status_snapshot", return_value={}))
        self.enterContext(patch.object(server.update_service, "is_installing", return_value=False))

    def call(self, path, **extra):
        return server._route_api("POST", path, {"account": "test", "shopRun": self.run, **extra}, {})

    def test_current_session_can_refresh_and_buy_from_the_same_shelf(self):
        with patch.object(appcore, "shop_reset", return_value={"ok": True, "records": ["new"]}), \
             patch.object(appcore, "shop_buy_index", return_value={"ok": True}) as buy:
            self.run["shelfId"] = self.call("/api/shop/reset")["shelfId"]
            self.assertEqual({"ok": True}, self.call("/api/shop/buy", index=0))
            buy.assert_called_once_with(self.client, ["new"], 0)
        with patch.object(appcore, "star_source_query", return_value={"ok": True}), \
             patch.object(appcore, "star_source_refresh", return_value={"ok": True}), \
             patch.object(appcore, "star_source_buy", return_value={"ok": True}) as buy:
            self.assertTrue(self.call("/api/star-source/query")["ok"])
            self.run["shelfId"] = self.call("/api/star-source/refresh", scheme={})["shelfId"]
            self.assertTrue(self.call("/api/star-source/buy", index=2)["ok"])
            buy.assert_called_once_with(self.client, 2)
        self.assertFalse(self.account.lock.locked())

    def test_queued_request_rechecks_after_taking_the_lock(self):
        def replaced(email):
            self.assertTrue(self.account.lock.locked())
            return object()

        self.lookup.side_effect = replaced
        with patch.object(appcore, "shop_reset") as reset, self.assertRaises(appcore.ApiError) as caught:
            self.call("/api/shop/reset")
        self.assertEqual(409, caught.exception.status)
        reset.assert_not_called()
        self.assertFalse(self.account.lock.locked())

    def test_replaced_client_and_refreshed_login_reject_all_old_actions(self):
        for stale in ({"epoch": "different"}, {"revision": 1}):
            for path, target in (
                    ("/api/shop/reset", "shop_reset"), ("/api/shop/buy", "shop_buy_index"),
                    ("/api/star-source/query", "star_source_query"),
                    ("/api/star-source/refresh", "star_source_refresh"),
                    ("/api/star-source/buy", "star_source_buy")):
                with self.subTest(stale=stale, path=path), patch.object(appcore, target) as operation:
                    with self.assertRaises(appcore.ApiError) as caught:
                        self.call(path, index=1, scheme={}, shopRun={**self.run, **stale})
                    self.assertEqual(409, caught.exception.status)
                    operation.assert_not_called()
                    self.assertFalse(self.account.lock.locked())

    def test_wait_does_not_consume_http_timeout_and_refreshes_once_when_free(self):
        checked = threading.Event()
        self.lookup.side_effect = lambda _: checked.set() or self.account
        self.run["requestId"] = "d83716bf33d88902"
        with patch.object(appcore.config, "HTTP_TIMEOUT", 0), ThreadPoolExecutor(1) as pool, \
             patch.object(appcore, "star_source_refresh", return_value={"ok": True}) as refresh:
            with account_task(self.account, "主线自动推关"):
                future = pool.submit(self.call, "/api/star-source/refresh", scheme={})
                self.assertTrue(checked.wait(2))
                self.assertFalse(future.done())
                status = self.account.task_state.snapshot()
                self.assertEqual(status["name"], "主线自动推关")
                self.assertEqual(status["waiting"], 1)
                self.assertEqual(status["waitingIds"], [self.run["requestId"]])
                refresh.assert_not_called()
            self.assertTrue(future.result(2)["ok"])
            refresh.assert_called_once()
            self.assertIsNone(self.account.task_state.snapshot())

    def test_stop_can_arrive_before_or_during_wait_and_never_spends(self):
        checked = threading.Event()
        self.lookup.side_effect = lambda _: checked.set() or self.account
        with ThreadPoolExecutor(1) as pool, self.account.lock, patch.object(appcore, "shop_reset") as refresh:
            for prior in (False, True):
                checked.clear()
                key = f"{int(prior):016x}"
                self.run["requestId"] = key
                if prior:
                    self.call("/api/tasks/cancel-wait", requestIds=[key])
                future = pool.submit(self.call, "/api/shop/reset")
                if not prior:
                    self.assertTrue(checked.wait(2))
                    self.call("/api/tasks/cancel-wait", requestIds=[key])
                with self.assertRaises(WaitCancelled):
                    future.result(2)
                self.assertIsNone(self.account.task_state.snapshot())
            refresh.assert_not_called()

    def local_http(self):
        finished = threading.Event()

        class Handler(server.Handler):
            def finish(self):
                try:
                    super().finish()
                finally:
                    finished.set()

        http = self.enterContext(server.LocalHTTPServer(("127.0.0.1", 0), Handler))
        thread = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(http.shutdown)
        self.enterContext(patch.object(appcore, "attach_connection", side_effect=lambda obj, _: obj))

        def post(path, **data):
            conn = HTTPConnection(*http.server_address, timeout=3)
            self.addCleanup(conn.close)
            conn.request("POST", path, json.dumps({"account": "test", **data}))
            return conn

        return post, finished

    def test_abandoned_local_request_does_not_run_after_unlock(self):
        post, finished = self.local_http()
        checked = threading.Event()
        self.lookup.side_effect = lambda _: checked.set() or self.account
        self.run["requestId"] = "d83716bf33d88902"
        self.run["shelfId"] = appcore.accounts.new_shop_shelf(self.account, "secret")
        for path, params, target in (
                ("/api/shop/buy", {"shopRun": self.run, "index": 0}, "shop_buy_index"),
                ("/api/star-source/refresh", {"shopRun": self.run, "scheme": {}}, "star_source_refresh"),
                ("/api/sweep/run", {"sweepRun": self.run, "sceneId": "test", "teamId": "T"}, "sweep_once")):
            with self.subTest(path=path), patch.object(appcore, target) as execute:
                finished.clear()
                checked.clear()
                with account_task(self.account, "深渊重复战斗"):
                    conn = post(path, **params)
                    self.assertTrue(checked.wait(2))
                    self.assertEqual(self.account.task_state.snapshot()["waiting"], 1)
                    conn.close()
                    self.assertTrue(finished.wait(2))
                    self.assertEqual(self.account.task_state.snapshot()["waiting"], 0)
                execute.assert_not_called()

    def test_local_cancel_while_locked_then_new_request_runs_once(self):
        post, _ = self.local_http()
        checked = threading.Event()
        self.lookup.side_effect = lambda _: checked.set() or self.account
        self.run["requestId"] = "d83716bf33d88902"
        with patch.object(appcore, "shop_reset", return_value={"ok": True}) as refresh:
            with account_task(self.account, "活动自动推关"):
                waiting = post("/api/shop/reset", shopRun=self.run)
                self.assertTrue(checked.wait(2))
                stop = post("/api/tasks/cancel-wait", requestIds=[self.run["requestId"]])
                self.assertTrue(json.load(stop.getresponse())["ok"])
                self.assertTrue(json.load(waiting.getresponse())["cancelled"])
                refresh.assert_not_called()
            self.run["requestId"] = "d83716bf33d88903"
            retry = post("/api/shop/reset", shopRun=self.run)
            self.assertTrue(json.load(retry.getresponse())["ok"])
            refresh.assert_called_once()
            self.assertIsNone(self.account.task_state.snapshot())

    def test_changed_shelf_rejects_old_index_in_both_shops(self):
        for shop, path, target in (("secret", "/api/shop/buy", "shop_buy_index"),
                                   ("star", "/api/star-source/buy", "star_source_buy")):
            with self.subTest(shop=shop), patch.object(appcore, target) as buy:
                self.run["shelfId"] = appcore.accounts.new_shop_shelf(self.account, shop)
                appcore.accounts.new_shop_shelf(self.account, shop)
                with self.assertRaisesRegex(appcore.ApiError, "货架已变化"):
                    self.call(path, index=0)
                buy.assert_not_called()

    def test_free_shop_replacement_while_waiting_is_checked_under_lock(self):
        self.run["shelfId"] = appcore.accounts.new_shop_shelf(self.account, "secret")
        checked = threading.Event()
        self.lookup.side_effect = lambda _: checked.set() or self.account
        with ThreadPoolExecutor(1) as pool, patch.object(appcore, "shop_buy_index") as buy:
            with self.account.lock:
                future = pool.submit(self.call, "/api/shop/buy", index=0)
                self.assertTrue(checked.wait(2))
                self.account.shop_shelf = ["replacement"]
                appcore.accounts.new_shop_shelf(self.account, "secret")
            with self.assertRaisesRegex(appcore.ApiError, "货架已变化"):
                future.result(2)
            buy.assert_not_called()

    def test_diagnostics_allow_only_structured_shop_fields(self):
        body = dict(self.run, shop="star", event="matched", phase="matched", requests=0,
                    active=True, waiting=True, seq=2, matches=1, custom="not for logs")
        with patch.object(server.log, "info") as info:
            self.assertTrue(self.call("/api/diagnostics/shop", **body)["ok"])
            message, *args = info.call_args.args
            line = message % tuple(args)
            self.assertIn("run=31f2ab93 round=8", line)
            self.assertIn("waiting=True", line)
            self.assertNotIn("first", line)
            self.assertNotIn("not for logs", line)
            self.assertNotIn("test", line)
            self.require.assert_not_called()
            for bad in ({"event": "unknown"}, {"id": "bad\nvalue"}, {"round": True}, {"seq": -1}):
                with self.assertRaises(appcore.ApiError):
                    self.call("/api/diagnostics/shop", **{**body, **bad})
            info.assert_called_once()

    def test_log_correlates_abandoned_and_failed_responses_without_resending_them(self):
        handler = Mock()
        handler.path = "/api/star-source/refresh"
        handler._read_body.return_value = {"account": "test", "shopRun": self.run, "scheme": {}}
        handler._send_json.side_effect = BrokenPipeError()
        with patch.object(appcore, "star_source_refresh", return_value={"ok": True}) as refresh, \
             patch.object(appcore, "attach_connection", side_effect=lambda obj, _: obj), \
             patch.object(server.log, "warning") as warning:
            server.Handler._dispatch(handler, "POST")
            refresh.assert_called_once()
            handler._send_json.assert_called_once()
            message, *args = warning.call_args.args
            self.assertIn("response abandoned run=31f2ab93 round=8", message % tuple(args))

            handler._send_json.side_effect = None
            self.account.state_revision += 1
            server.Handler._dispatch(handler, "POST")
            refresh.assert_called_once()
            message, *args = warning.call_args.args
            self.assertIn("409 run=31f2ab93 round=8", message % tuple(args))


if __name__ == "__main__":
    unittest.main()
