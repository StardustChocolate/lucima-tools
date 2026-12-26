"""Offline tests for shared OpenRubi snapshots, scheduling and account isolation."""
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

from backend import accounts, appcore, config, redeem_code_endpoint, redeem_codes, server
from backend.game_client import GameClient, GameMessage

API = "https://codes.example/redeem-codes"
NOW = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
CODE = "ArkNEW1234"
SECOND = "ArkNEXT1234"


def snapshot(*codes, expiry=None, error=None):
    return {"schemaVersion": 1, "updatedAt": NOW.isoformat(), "refreshError": error,
            "codes": [{"code": code, "validUntil": expiry, "source": "ucngame"} for code in codes]}


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW.timestamp()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "_DATA_DIR", root))
        self.enterContext(patch.object(config, "_SETTINGS_FILE", root / "settings.json"))
        self.enterContext(patch.object(redeem_codes, "API_URL", API))
        self.enterContext(patch.object(redeem_codes, "_cache", {}))
        self.enterContext(patch.object(redeem_codes, "_next_refresh_at", 0))
        self.enterContext(patch.object(redeem_codes, "_revision", 0))
        self.enterContext(patch.object(redeem_codes, "_sync_revision", 0))
        self.enterContext(patch.object(redeem_codes.time, "time", side_effect=lambda: self.now))
        self.enterContext(patch("httpx.Client.request", side_effect=AssertionError("Unexpected HTTP request")))
        self.fetch = self.enterContext(patch.object(redeem_codes, "_fetch", return_value=snapshot(CODE)))
        self.registered = {}
        self.enterContext(patch.object(accounts, "_accounts", self.registered))
        self.enterContext(patch.object(server.update_service, "is_installing", return_value=False))
        self.enterContext(patch.object(accounts.summon_history, "step"))
        self.enterContext(patch.object(accounts.summon_history, "delay", return_value=None))
        self.enterContext(patch.object(config, "get_auto_relogin_config", return_value={"enabled": False}))

    def account(self, name, enabled):
        client = Mock(spec=GameClient)
        client.account_state = {"Info": {"Name": name}, "ItemContainer": {"Items": []},
                                "QuestContainer": {"Quests": []}, "StoreRecordContainer": {"Records": []}}
        client.is_connected.return_value = True
        client._auth_data.side_effect = lambda data: data
        client.call.side_effect = AssertionError("Unexpected game request")
        account = accounts.Account(name, client, None)
        account.toggles = {"redeem_code": enabled}
        self.registered[name] = account
        self.addCleanup(account.stop_scheduler)
        return account

    def test_sync_changes_propagate_without_redeeming_an_unchanged_list(self):
        on = self.account("on", True)
        off = self.account("off", False)
        state = redeem_codes.refresh_if_due()
        self.assertEqual(state["source"], API)
        self.assertTrue(on._wake.is_set())
        self.assertFalse(off._wake.is_set())
        on._wake.clear()
        self.assertEqual(redeem_codes.next_refresh_delay(), 3600)
        self.now += 3599
        redeem_codes.refresh_if_due()
        self.fetch.assert_called_once()
        self.now += 1
        self.fetch.return_value = snapshot(CODE, error="最近一次采集失败，当前使用上次成功的码表。")
        stale = redeem_codes.refresh_if_due()
        self.assertTrue(stale["sourceError"])
        self.assertIsNone(stale["refreshError"])
        self.assertEqual(stale["lastUpdated"], state["lastUpdated"])
        self.assertEqual(stale["revision"], state["revision"])
        self.assertGreater(stale["syncRevision"], state["syncRevision"])
        self.assertFalse(on._wake.is_set())
        self.now += 3600
        self.fetch.return_value = snapshot(CODE, SECOND)
        fresh = redeem_codes.refresh_if_due()
        self.assertIsNone(fresh["sourceError"])
        self.assertEqual(fresh["revision"], state["revision"] + 1)
        self.assertTrue(on._wake.is_set())
        self.assertFalse(off._wake.is_set())

    def manual_refresh(self, name):
        return server._route_api("POST", "/api/redeem-codes/refresh", {"account": name}, {})["redeemCodes"]

    def test_manual_refresh_bypasses_timer_keeps_schedule_and_scopes_rewards(self):
        first = self.account("first", False)
        second = self.account("second", True)
        first.params["redeem_code"] = {"codes": {CODE: {"status": "redeemed", "detail": "reward"}}}
        initial = redeem_codes.refresh_if_due()
        self.now += 60
        self.fetch.return_value = snapshot(CODE, SECOND)
        second._wake.clear()
        with ThreadPoolExecutor(max_workers=1) as pool, first.lock:
            result = pool.submit(self.manual_refresh, first.email).result(timeout=2)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(result["nextRefreshAt"], initial["nextRefreshAt"])
        self.assertEqual([row["code"] for row in result["codes"]], [CODE, SECOND])
        self.assertEqual(result["codes"][0]["detail"], "reward")
        self.assertEqual(result["codes"][1]["status"], "pending")
        self.assertFalse(first._wake.is_set())
        self.assertTrue(second._wake.is_set())
        second._wake.clear()
        other = self.manual_refresh(second.email)
        self.assertEqual(other["codes"][0]["status"], "pending")
        self.assertNotIn("detail", other["codes"][0])
        self.assertFalse(second._wake.is_set())
        self.assertEqual(self.fetch.call_count, 3)
        self.assertEqual(other["revision"], result["revision"])
        self.assertGreater(other["syncRevision"], result["syncRevision"])
        for acc in (first, second):
            acc.client.call.assert_not_called()

    def test_manual_failure_keeps_codes_and_can_retry_immediately(self):
        self.account("first", False)
        original = redeem_codes.refresh_if_due()
        self.now += 10
        self.fetch.side_effect = TimeoutError()
        failed = self.manual_refresh("first")
        self.assertIn("超时", failed["refreshError"])
        self.assertEqual(failed["lastSynced"], original["lastSynced"])
        self.assertEqual(failed["nextRefreshAt"], original["nextRefreshAt"])
        self.assertEqual(failed["codes"][0]["code"], CODE)
        self.fetch.side_effect = None
        self.fetch.return_value = snapshot(SECOND)
        retried = self.manual_refresh("first")
        self.assertIsNone(retried["refreshError"])
        self.assertEqual(retried["codes"][0]["code"], SECOND)
        self.assertEqual(self.fetch.call_count, 3)
        self.assertEqual(redeem_codes.next_refresh_delay(), 3590)
        self.now += 3590
        redeem_codes.refresh_if_due()
        self.assertEqual(self.fetch.call_count, 4)

    def test_manual_refresh_joins_scheduled_request_without_blocking_readers(self):
        self.account("first", False)
        started, release = threading.Event(), threading.Event()

        def slow_fetch():
            started.set()
            if not release.wait(8):
                raise TimeoutError("test release timed out")
            return snapshot(CODE)

        self.fetch.side_effect = slow_fetch
        with ThreadPoolExecutor(max_workers=3) as pool:
            worker = pool.submit(redeem_codes.refresh_if_due)
            try:
                self.assertTrue(started.wait(2))
                manual = pool.submit(self.manual_refresh, "first")
                with self.assertRaises(TimeoutError):
                    manual.result(timeout=.1)
                self.assertEqual(pool.submit(redeem_codes.get_state).result(timeout=2)["codes"], [])
                self.assertEqual(pool.submit(redeem_codes.refresh_if_due).result(timeout=2)["codes"], [])
            finally:
                release.set()
            fresh = manual.result(timeout=2)
            self.assertEqual(fresh["syncRevision"], worker.result(timeout=2)["syncRevision"])
            self.assertEqual(fresh["codes"][0]["code"], CODE)
        self.fetch.assert_called_once()

    def test_bad_responses_preserve_snapshot_and_successful_empty_table_clears_it(self):
        first = redeem_codes.refresh_if_due()
        for bad in ("<html>blocked</html>", {}, {**snapshot(), "updatedAt": None},
                    {**snapshot(), "schemaVersion": 2}, {**snapshot(), "codes": {}},
                    snapshot(CODE, "bad"), snapshot(CODE, expiry="2026-02-30"),
                    {**snapshot(), "codes": [{"code": CODE}]}, snapshot(CODE, error=[])):
            with self.subTest(bad=bad):
                self.now += 3600
                self.fetch.return_value = bad
                state = redeem_codes.refresh_if_due()
                self.assertEqual(state["codes"], first["codes"])
                self.assertEqual(state["revision"], first["revision"])
                self.assertEqual(state["lastSynced"], first["lastSynced"])
                self.assertTrue(state["refreshError"])
        self.now += 3600
        self.fetch.return_value = snapshot()
        empty = redeem_codes.refresh_if_due()
        self.assertEqual(empty["codes"], [])
        self.assertIsNone(empty["refreshError"])
        self.assertEqual(config.load_redeem_codes()["codes"], [])

    def test_failure_and_restart_respect_one_hour_even_across_midnight(self):
        self.now = datetime(2026, 12, 14, 15, 30, tzinfo=timezone.utc).timestamp()
        self.fetch.side_effect = TimeoutError("offline")
        result = redeem_codes.refresh_if_due()
        self.assertIn("超时", result["refreshError"])
        saved = config.load_redeem_codes()
        self.assertEqual(redeem_codes._restore_schedule(saved, API, self.now), self.now + 3600)
        self.assertEqual(redeem_codes._restore_schedule(saved, "https://other.example/", self.now), 0)
        self.now += 1800
        for _ in range(10):
            redeem_codes.refresh_if_due()
        self.fetch.assert_called_once()
        self.now += 1800
        self.fetch.side_effect = None
        self.assertIsNone(redeem_codes.refresh_if_due()["refreshError"])
        self.assertEqual(self.fetch.call_count, 2)

    def test_unknown_expiry_exclusions_deduplication_and_offline_midnight(self):
        self.fetch.return_value = snapshot(CODE, CODE, "ArkReCodeOPEN", expiry="2026-12-14")
        self.fetch.return_value["codes"].append({"code": SECOND, "validUntil": None, "detail": "untrusted"})
        self.now = datetime(2026, 12, 14, 15, 59, 59, tzinfo=timezone.utc).timestamp()
        first = redeem_codes.refresh_if_due()
        self.assertEqual([row["code"] for row in first["codes"]], [CODE, SECOND])
        self.now += 1
        cached = redeem_codes.get_state()["codes"]
        self.assertEqual([row["code"] for row in cached], [SECOND])
        self.assertNotIn("detail", cached[0])
        self.fetch.assert_called_once()

    def test_old_settings_migrate_without_rewriting_accounts_or_sharing_their_lock(self):
        old = {"fetchMode": "webpage", "codes": snapshot(SECOND)["codes"],
               "nextRefreshAt": redeem_codes._iso(self.now + 1800), "refreshIntervalSeconds": 3600}
        config._SETTINGS_FILE.write_text(json.dumps({"redeem_codes": old, "accounts": {"saved": {}}}))
        before = config._SETTINGS_FILE.read_bytes()
        self.assertEqual(config.load_redeem_codes(), old)
        self.assertEqual(redeem_codes._restore_schedule(old, API, self.now), 0)
        with ThreadPoolExecutor(max_workers=1) as pool, config._SETTINGS_LOCK:
            pool.submit(redeem_codes.refresh_if_due).result(timeout=2)
        saved = config.load_redeem_codes()
        self.assertEqual(saved["codes"], snapshot(CODE)["codes"])
        self.assertEqual(config._SETTINGS_FILE.read_bytes(), before)
        self.assertEqual(redeem_codes._restore_schedule(saved, API, self.now), self.now + 3600)

    def test_disk_write_failure_keeps_new_data_in_memory_and_old_file_intact(self):
        redeem_codes.refresh_if_due()
        self.now += 3600
        self.fetch.return_value = snapshot(SECOND)
        with patch.object(config.os, "replace", side_effect=OSError("disk full")), self.assertLogs(
                redeem_codes.log, level="ERROR"):
            redeem_codes.refresh_if_due()
        self.assertEqual(redeem_codes.get_state()["codes"][0]["code"], SECOND)
        self.assertEqual(config.load_redeem_codes()["codes"][0]["code"], CODE)
        self.assertFalse((config._DATA_DIR / "redeem-codes-cache.json.tmp").exists())

    def test_corrupted_cached_table_does_not_postpone_repair(self):
        redeem_codes.refresh_if_due()
        damaged = config.load_redeem_codes()
        damaged["codes"][0]["validUntil"] = "invalid"
        config.save_redeem_codes(damaged)
        restored = redeem_codes._load_cache()
        self.assertEqual(restored, {})
        self.assertEqual(redeem_codes._restore_schedule(restored, API, self.now), 0)

    def test_readers_get_new_table_while_cache_write_is_blocked(self):
        writing, release = threading.Event(), threading.Event()

        def slow_save(value):
            writing.set()
            release.wait(8)

        with patch.object(config, "save_redeem_codes", side_effect=slow_save), ThreadPoolExecutor(max_workers=2) as pool:
            worker = pool.submit(redeem_codes.refresh_if_due)
            try:
                self.assertTrue(writing.wait(2))
                for read in (redeem_codes.get_state, redeem_codes.refresh_if_due):
                    self.assertEqual(pool.submit(read).result(timeout=2)["codes"][0]["code"], CODE)
                self.assertFalse(worker.done())
            finally:
                release.set()
            worker.result(timeout=2)
        self.fetch.assert_called_once()

    def test_cold_cache_does_not_block_concurrent_password_and_saved_logins_or_startup(self):
        group = [self.account(f"test{i}@example.invalid", i % 2 == 0) for i in range(4)]
        self.enterContext(patch.object(appcore, "_bootstrap_and_register",
                                       side_effect=lambda email, auth: self.registered[email]))
        self.enterContext(patch.object(appcore, "portal_login_v2", return_value={}))
        self.enterContext(patch.object(config, "get_device_id", return_value="test"))
        self.enterContext(patch.object(config, "save_account"))
        self.enterContext(patch.object(config, "load_accounts",
                                       return_value={a.email: {"auth": {"mock": True}} for a in group}))
        self.enterContext(patch.object(appcore, "_inventory_meta", return_value={}))
        self.enterContext(patch.object(appcore, "_resource_gauges", return_value={}))
        self.enterContext(patch.object(appcore, "summarize", return_value={}))
        started, release = threading.Event(), threading.Event()

        def slow_fetch():
            started.set()
            if not release.wait(8):
                raise TimeoutError("test release timed out")
            return snapshot(CODE)

        self.fetch.side_effect = slow_fetch
        with ThreadPoolExecutor(max_workers=8) as pool:
            worker = pool.submit(redeem_codes.refresh_if_due)
            try:
                self.assertTrue(started.wait(2))
                logins = [pool.submit(appcore.login_saved, a.email) if i % 2 else
                          pool.submit(appcore.login, a.email, "mock") for i, a in enumerate(group)]
                for login in logins:
                    self.assertEqual(login.result(timeout=2)["redeemCodes"]["codes"], [])
                self.assertEqual(pool.submit(redeem_codes.refresh_if_due).result(timeout=2)["codes"], [])
                for a in group:
                    self.assertEqual(pool.submit(appcore._status_snapshot, a).result(timeout=2)["redeemCodes"]["codes"], [])
                    pool.submit(a._run_startup_tasks).result(timeout=2)
                    pool.submit(a.run_due).result(timeout=2)
                    self.assertGreater(pool.submit(a._next_wake_delay).result(timeout=2), 0)
                    a.client.call.assert_not_called()
                self.assertFalse(worker.done())
            finally:
                release.set()
            self.assertEqual(worker.result(timeout=2)["codes"][0]["code"], CODE)
        self.fetch.assert_called_once()
        for a in group:
            self.assertEqual("redeem_code" in a._due_ids(), a.toggles["redeem_code"])
            self.assertEqual(a._wake.is_set(), a.toggles["redeem_code"])

    def test_scheduler_and_startup_never_trigger_a_public_request(self):
        a = self.account("test", False)
        with patch.object(accounts.summon_history, "step", side_effect=lambda account: a._stop.set()), \
                patch.object(redeem_codes, "next_refresh_delay") as delay:
            a._run_loop()
            a._next_wake_delay()
            self.assertTrue(a._startup_done)
            self.fetch.assert_not_called()
            delay.assert_not_called()
            a.client.call.assert_not_called()

    def test_refresh_during_redemption_leaves_new_version_pending(self):
        a = self.account("test", True)
        redeem_codes.refresh_if_due()
        requested = []

        def redeem(route, data):
            self.assertEqual(route, "RedemptionNumberHandler.CovertRedemptionNumber")
            requested.append(data["Number"])
            if len(requested) == 1:
                self.now += 3600
                self.fetch.return_value = snapshot(CODE, SECOND)
                redeem_codes.refresh_if_due()
            raise GameMessage("SerialNumberExpired")

        a.client.call.side_effect = redeem
        with patch("time.sleep"):
            self.assertTrue(a.run_due()[0]["ok"])
            self.assertEqual(requested, [CODE])
            self.assertIn("redeem_code", a._due_ids())
            self.assertTrue(a.run_due()[0]["ok"])
            a.notify_config_changed()
            self.assertEqual(a.run_due(), [])
            self.assertEqual(requested, [CODE, SECOND])

    def test_first_enable_and_reenable_consume_cache_without_fetching(self):
        a = self.account("test", False)
        redeem_codes.refresh_if_due()
        self.assertNotIn("redeem_code", a._due_ids())
        a.client.call.side_effect = GameMessage("SerialNumberExpired")
        with patch("time.sleep"):
            for _ in range(2):
                a.toggles["redeem_code"] = True
                a.notify_config_changed()
                self.assertIn("redeem_code", a._due_ids())
                a.run_due()
                self.assertNotIn("redeem_code", a._due_ids())
                a.toggles["redeem_code"] = False
                a.notify_config_changed()
        self.fetch.assert_called_once()
        a.client.call.assert_called_once()

    def test_removed_code_awaiting_mail_is_confirmed_without_another_redemption(self):
        a = self.account("test", True)
        record = {"status": "pending", "serverAccepted": True}
        a.params["redeem_code"] = {"codes": {CODE: record}}
        mail = {"_id": "mail-1", "StaticID": "RedemptionSuccessful", "MailSource": CODE,
                "DropResult": {"Items": [{"Item": {"StaticID": "2", "Count": 1}}]}}
        a.client.call.side_effect = [{"Mails": [mail]}]
        with patch("time.sleep"):
            self.assertTrue(a.run_due()[0]["ok"])
        self.assertEqual(a.params["redeem_code"]["codes"][CODE]["status"], "redeemed")
        a.client.call.assert_called_once()
        self.assertEqual(a.client.call.call_args.args[0], "MailHandler.QueryNewestMails")
        self.fetch.assert_not_called()

    def test_log_poll_updates_only_on_sync_and_keeps_rewards_separate(self):
        first = self.account("first", False)
        second = self.account("second", False)
        first.params["redeem_code"] = {"codes": {CODE: {"status": "redeemed", "detail": "reward"}}}

        def poll(account, version):
            return server._route_api("GET", "/api/logs/auto", {},
                                     {"account": account.email, "redeemSync": str(version)})

        with patch.object(appcore, "_inventory_meta", return_value={}), \
                patch.object(appcore, "_resource_gauges", return_value={}):
            self.assertNotIn("redeemCodes", poll(first, 0))
            redeem_codes.refresh_if_due()
            payload = poll(first, 0)
            self.assertEqual(payload["entries"], [])
            self.assertEqual(payload["redeemCodes"]["codes"][0]["detail"], "reward")
            self.assertEqual(poll(second, 0)["redeemCodes"]["codes"][0]["status"], "pending")
            self.assertNotIn("redeemCodes", poll(first, 1))
            self.now += 3600
            self.fetch.side_effect = TimeoutError()
            redeem_codes.refresh_if_due()
            self.assertTrue(poll(first, 1)["redeemCodes"]["refreshError"])
            self.assertNotIn("redeemCodes", poll(first, 2))
        self.assertEqual(self.fetch.call_count, 2)


class TransportTests(unittest.TestCase):
    def test_public_api_only_and_app_proxy(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json=snapshot(CODE))

        client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch.object(redeem_codes, "API_URL", API), patch.object(config, "get_proxy", return_value="http://proxy.test:8080"), \
                patch.object(redeem_codes.httpx, "Client", return_value=client) as create:
            self.assertEqual(redeem_codes._fetch(), snapshot(CODE))
        self.assertEqual(create.call_args.kwargs["proxy"], "http://proxy.test:8080")
        self.assertEqual(len(requests), 1)
        self.assertEqual(str(requests[0].url), API)
        self.assertEqual(requests[0].method, "GET")
        self.assertEqual(requests[0].headers["Accept"], "application/json")
        self.assertNotIn("Referer", requests[0].headers)
        self.assertNotIn("Authorization", requests[0].headers)
        self.assertEqual(requests[0].content, b"")

    def test_http_failure_is_not_an_empty_snapshot(self):
        for status in (403, 503):
            with self.subTest(status=status):
                client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(status, json=snapshot())))
                with patch.object(config, "get_proxy", return_value=""), \
                        patch.object(redeem_codes.httpx, "Client", return_value=client):
                    with self.assertRaises(httpx.HTTPStatusError) as error:
                        redeem_codes._fetch()
                self.assertIn(str(status), redeem_codes._sync_error(error.exception))

    def test_default_is_independent_of_update_host_and_dedicated_settings_override_it(self):
        with patch.dict(os.environ, {"LUCIMA_UPDATE_URL": "https://updates.example/stable.json"}, clear=True), \
                patch.object(redeem_code_endpoint, "_read_url", return_value="") as read:
            self.assertEqual(redeem_code_endpoint.api_url(), "https://api.openrubi.com/redeem-codes")
            read.assert_called_once_with("redeem-codes-endpoint.json", "apiUrl")
            read.return_value = API
            self.assertEqual(redeem_code_endpoint.api_url(), API)
            os.environ["LUCIMA_REDEEM_CODES_URL"] = "https://override.example/query"
            self.assertEqual(redeem_code_endpoint.api_url(), "https://override.example/query")

    def test_bundled_old_routes_migrate_without_overriding_custom_servers(self):
        current = "https://api.openrubi.com/redeem-codes"
        custom = "https://codes.example/api/redeem-codes"
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"ARK_ASSET_ROOT": root}, clear=True):
            config_file = Path(root) / "redeem-codes-endpoint.json"
            for address, expected in (
                ("https://www.openrubi.com/api/redeem-codes", current),
                ("https://api.openrubi.com/api/redeem-codes", current),
                ("https://api.openrubi.com/api/redeem-codes/", current),
                (current, current),
                (custom, custom),
            ):
                with self.subTest(address=address):
                    config_file.write_text(json.dumps({"apiUrl": address}), encoding="utf-8")
                    self.assertEqual(redeem_code_endpoint.api_url(), expected)
                    with patch.dict(os.environ, {"LUCIMA_REDEEM_CODES_URL": API}):
                        self.assertEqual(redeem_code_endpoint.api_url(), API)


if __name__ == "__main__":
    unittest.main()
