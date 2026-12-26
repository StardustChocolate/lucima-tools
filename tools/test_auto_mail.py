"""Offline regressions for the account scheduler's automatic mail collection."""

import unittest
from unittest.mock import Mock, call, patch

import httpx

from backend import accounts, appcore, config, tasks
from backend.game_client import GameClient, GameError, GameMessage
from backend.updater import service as update_service


QUERY = "MailHandler.QueryNewestMails"
CLAIM = "MailHandler.ReceivedMails"
TASK = "auto_claim_mail"
NOW = 1_791_504_000_000


def mail(mid, *, sent=NOW, expires=NOW + 3_600_000, received=False, items=()):
    row = {"_id": {"$oid": mid}, "SentTime": {"$date": sent},
           "ExpiryTime": {"$date": expires}, "IsReceived": received}
    if items:
        row["DropResult"] = {"Items": [{"Item": {"StaticID": sid, "Count": 50}} for sid in items]}
    return row


def confirmations(*mails):
    return {"Results": [{"Mail": {**row, "IsReceived": True}} for row in mails]}


class AutoMailTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.enterContext(patch.object(tasks.time, "time", side_effect=lambda: self.now / 1000))
        self.enterContext(patch.object(config, "load_accounts", return_value={}))
        self.enterContext(patch.object(config, "get_auto_relogin_config", return_value={"enabled": False}))
        self.enterContext(patch.object(update_service, "is_installing", return_value=False))
        self.enterContext(patch.object(accounts.redeem_codes, "next_refresh_delay", return_value=3600))
        self.enterContext(patch("httpx.Client.request", side_effect=AssertionError("Real HTTP forbidden")))
        self.account = self.make_account("mail")
        self.client = self.account.client

    def make_account(self, name):
        client = Mock(spec=GameClient)
        client.account_state = {"MailContainer": {"Mails": []}}
        client._auth_data.side_effect = lambda data=None: data or {}
        client.is_connected.return_value = True
        client._observe_mail_hint.side_effect = lambda body: GameClient._observe_mail_hint(client, body)
        account = accounts.Account(f"{name}@example.com", client, None)
        account.toggles = {}
        account.notify_config_changed()
        account._state_refresh_at = (NOW + 3_600_000) / 1000
        self.addCleanup(account.stop_scheduler)
        return account

    def enable(self):
        self.account.toggles[TASK] = True
        self.account.notify_config_changed()

    def cache(self, *mails):
        self.client.account_state["MailContainer"]["Mails"] = list(mails)

    def cached(self):
        return tasks._cached_mails(self.client.account_state)

    def test_mail_network_failure_has_context_and_original_text_without_an_extra_request(self):
        self.enable()
        raw = "[Errno 11001] getaddrinfo failed"
        self.client.call.side_effect = [httpx.ConnectError(raw), {"Mails": []}]
        result, = self.account.run_due()
        detail = f"邮件查询失败，网络连接异常：{raw}"
        self.assertFalse(result["ok"])
        self.assertEqual(result["detail"], detail)
        entry, = self.account.logs_since(0)
        self.assertEqual(entry["result"]["lines"], [detail])
        self.assertEqual(self.account.run_due(), [])
        self.client.call.assert_called_once()
        self.now += tasks.TASK_RETRY_MS
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.client.call.call_count, 2)

    def test_daily_relogin_retains_retry_hint_on_disconnect(self):
        self.account._state_refresh_at = 0
        raw = "Server disconnected without sending a response."
        self.client.bootstrap.side_effect = httpx.RemoteProtocolError(raw)
        self.assertFalse(self.account._refresh_state_if_due())
        entry, = self.account.logs_since(0)
        self.assertEqual(entry["result"]["detail"],
                         f"重登失败，网络连接异常：{raw}，沿用旧快照，自动任务等待重登，5 分钟后重试")

    def test_enable_claims_cached_mail_first_then_fetches_with_latest_cursor(self):
        old = mail("old", sent=NOW - 3000, received=True)
        latest = mail("latest", sent=NOW - 1000)
        expired = mail("expired", sent=NOW - 2000, expires=NOW)
        new = mail("new")
        self.cache(old, latest, expired)
        self.client.call.side_effect = [confirmations(latest), {"Mails": [latest, new]}, confirmations(new)]

        self.assertEqual(self.account.run_due(), [])
        self.enable()
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.client.call.call_args_list, [
            call(CLAIM, {"MailIDList": ["latest"]}), call(QUERY, {"MailID": "latest"}),
            call(CLAIM, {"MailIDList": ["new"]}),
        ])
        self.assertTrue(self.cached()["latest"]["IsReceived"])
        self.assertFalse(self.cached()["expired"]["IsReceived"])
        self.assertEqual(len(self.cached()), 4)
        self.assertEqual(self.account.run_due(), [])
        self.assertEqual(len(self.account.logs_since(0)), 1)

    def test_daily_meal_queries_even_with_false_hint_and_auto_mail_reuses_it(self):
        self.now += 10_000
        meal = {**mail("lunch", sent=self.now), "StaticID": "Lunch",
                "DropResult": {"Items": [{"Item": {"StaticID": "3", "Count": 50}}]}}
        self.enable()
        self.account.toggles["send_meal"] = True
        self.account.notify_config_changed()
        self.client.call.side_effect = [
            {"HasMail": False, "TimingMailData": {"LastSentMailTime": {"$date": self.now}}},
            {"Mails": [meal]}, confirmations(meal),
        ]

        results = self.account.run_due()
        self.assertEqual([(r["id"], r["ok"]) for r in results], [("send_meal", True), (TASK, True)])
        self.assertEqual(self.client.call.call_args_list, [
            call("TimingMealHandler.SentMeal", {}), call(QUERY, {"MailID": ""}),
            call(CLAIM, {"MailIDList": ["lunch"]}),
        ])

    def test_hints_coalesce_and_periodic_checks_are_silent_and_account_scoped(self):
        other = self.make_account("other")
        self.enable()
        self.client.call.return_value = {"Mails": []}
        with patch.object(tasks.random, "randint", side_effect=lambda low, high: low) as interval:
            self.assertTrue(self.account.run_due()[0]["skipped"])
        interval.assert_called_once_with(21 * 60_000, 30 * 60_000)
        fallback = self.account.mail_claim_status()["nextMs"]
        self.assertEqual(fallback, NOW + 21 * 60_000)
        self.assertEqual(self.account.next_fixed_task_at_ms(), fallback)
        self.client._observe_mail_hint({"HasMail": False})
        self.client._observe_mail_hint({"Results": [{}]})
        other.client._observe_mail_hint({"HasMail": True})
        self.assertEqual(self.account.mail_claim_status()["nextMs"], fallback)
        self.assertEqual(other.run_due(), [])

        self.client._observe_mail_hint({"HasMail": True})
        self.now += 1000
        self.client._observe_mail_hint({"Results": [{"HasMail": True}]})
        self.assertEqual(self.account._next_wake_delay(), 1)
        self.assertEqual(self.account.run_due(), [])
        self.now += 1000
        self.assertTrue(self.account.run_due()[0]["skipped"])
        with patch.object(accounts, "get", return_value=self.account):
            payload = appcore.auto_logs(self.account.email)
        self.assertEqual(payload["entries"], [])
        self.assertEqual(payload["mailClaim"], self.account.mail_claim_status())
        self.now = self.account.mail_claim_status()["nextMs"]
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.assertEqual(self.client.call.call_args_list, [call(QUERY, {"MailID": ""})] * 3)
        other.client.call.assert_not_called()

    def test_partial_confirmation_only_retries_a_mail_reobserved_as_unclaimed(self):
        received = mail("received", sent=NOW - 2000)
        retry = mail("retry", sent=NOW - 1000)
        missing = mail("missing")
        self.cache(received, retry, missing)
        self.enable()
        self.client.call.side_effect = [confirmations(received, received, mail("unrequested")),
                                        {"Mails": [retry]}, confirmations(retry)]

        self.assertFalse(self.account.run_due()[0]["ok"])
        self.assertTrue(self.cached()["received"]["IsReceived"])
        self.assertFalse(self.cached()["retry"]["IsReceived"])
        self.assertEqual(self.account.run_due(), [])
        self.now += tasks.TASK_RETRY_MS
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.client.call.call_args_list, [
            call(CLAIM, {"MailIDList": ["received", "retry", "missing"]}),
            call(QUERY, {"MailID": "received"}), call(CLAIM, {"MailIDList": ["retry"]}),
        ])
        self.assertEqual(self.client._mail_recovery_ids, {"missing"})
        self.assertFalse(self.account.mail_claim_status()["ready"])

    def test_expiry_rejection_and_lost_response_both_require_sync_before_retry(self):
        for failure in (GameMessage("Error_MailExpiry"), GameError("request timed out")):
            with self.subTest(failure=str(failure)):
                account = self.make_account("recovery")
                client = account.client
                client.account_state["MailContainer"]["Mails"] = [mail("one")]
                account.toggles[TASK] = True
                account.notify_config_changed()
                client.call.side_effect = [failure, GameError("query timed out"),
                                           {"Mails": [mail("one", received=True)]}]
                self.assertFalse(account.run_due()[0]["ok"])
                self.now += tasks.TASK_RETRY_MS
                self.assertFalse(account.run_due()[0]["ok"])
                self.assertTrue(account.mail_claim_status()["retrying"])
                self.assertEqual(account.run_due(), [])
                self.now += tasks.TASK_RETRY_MS
                self.assertTrue(account.run_due()[0]["skipped"])
                self.assertEqual(client.call.call_args_list, [
                    call(CLAIM, {"MailIDList": ["one"]}), call(QUERY, {"MailID": "one"}),
                    call(QUERY, {"MailID": "one"}),
                ])

    def test_disconnected_wait_and_disabling_during_query(self):
        self.enable()
        self.client.is_connected.return_value = False
        self.assertFalse(self.account.mail_claim_status()["ready"])
        self.assertGreater(self.account._next_wake_delay(), 0)
        self.assertEqual(self.account.run_due(), [])

        def query_and_disable(route, payload):
            self.assertEqual(route, QUERY)
            self.account.toggles[TASK] = False
            self.account.notify_config_changed()
            return {"Mails": [mail("new")]}

        self.client.is_connected.return_value = True
        self.client.call.side_effect = query_and_disable
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.assertFalse(self.cached()["new"]["IsReceived"])
        self.assertEqual(self.account.run_due(), [])
        self.client.call.assert_called_once_with(QUERY, {"MailID": ""})

    def test_snapshot_refresh_rechecks_before_next_periodic_deadline(self):
        self.enable()
        self.client.call.return_value = {"Mails": []}
        self.account.run_due()
        self.assertFalse(self.account.mail_claim_status()["ready"])
        self.account.note_state_refreshed()
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.assertEqual(self.client.call.call_args_list, [call(QUERY, {"MailID": ""})] * 2)

    def test_stamina_rule_defaults_off_with_eight_hour_window(self):
        self.assertEqual(tasks.mail_claim_options(), {"reserveStamina": False, "expiryHours": 8})
        self.assertEqual(tasks.mail_claim_options({"reserveStamina": True, "expiryHours": 0}),
                         {"reserveStamina": True, "expiryHours": 1})
        self.assertEqual(tasks.mail_claim_options({"expiryHours": "invalid"})["expiryHours"], 8)
        stamina = mail("stamina", items=("3",), expires=NOW + 24 * 3600_000)
        self.cache(stamina)
        self.enable()
        self.client.call.side_effect = [confirmations(stamina), {"Mails": []}]
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.client.call.call_args_list, [
            call(CLAIM, {"MailIDList": ["stamina"]}), call(QUERY, {"MailID": "stamina"}),
        ])

    def test_stamina_window_schedules_cached_claim_without_extra_query(self):
        deadline = NOW + 120_000
        stamina = mail("stamina", items=("3",), expires=deadline + 8 * 3600_000)
        mixed = mail("mixed", items=("2", "3"), expires=NOW + 24 * 3600_000)
        normal = mail("normal", items=("2",), expires=NOW + 24 * 3600_000)
        ready = mail("ready", items=("3",), expires=NOW + 8 * 3600_000)
        expired = mail("expired", items=("3",), expires=NOW)
        unknown = mail("unknown", items=("3",))
        unknown.pop("ExpiryTime")
        self.cache(stamina, mixed, normal, ready, expired, unknown)
        self.account.params[TASK] = {"reserveStamina": True}
        self.enable()
        self.client.call.side_effect = [confirmations(normal, ready), {"Mails": []}, confirmations(stamina)]
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.account.mail_claim_status()["reservedCount"], 3)
        self.assertEqual(self.account.mail_claim_status()["nextMs"], deadline)
        self.assertEqual(self.account.next_fixed_task_at_ms(), deadline)
        self.assertEqual(self.account._next_wake_delay(), 120)
        self.now = deadline - 1
        self.assertEqual(self.account.run_due(), [])
        self.now = deadline
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.client.call.call_args_list, [
            call(CLAIM, {"MailIDList": ["normal", "ready"]}), call(QUERY, {"MailID": "unknown"}),
            call(CLAIM, {"MailIDList": ["stamina"]}),
        ])
        self.assertEqual(self.account.mail_claim_status()["reservedCount"], 2)
        self.assertFalse(self.cached()["mixed"]["IsReceived"])
        self.assertFalse(self.cached()["expired"]["IsReceived"])

    def test_changing_rule_recalculates_without_query_and_manual_claim_ignores_it(self):
        self.account.params[TASK] = {"reserveStamina": True, "expiryHours": 1}
        a = mail("a", items=("3",), expires=NOW + 4 * 3600_000)
        b = mail("b", items=("3",), expires=NOW + 24 * 3600_000)
        self.cache(a, b)
        self.enable()
        self.client.call.side_effect = [{"Mails": []}, confirmations(a), {"Mails": []}, confirmations(b)]
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.assertEqual(self.account.mail_claim_status()["reservedCount"], 2)
        self.account.params[TASK] = {"reserveStamina": True, "expiryHours": 8}
        self.account.notify_config_changed()
        self.assertTrue(self.account.mail_claim_status()["ready"])
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.account.mail_claim_status()["reservedCount"], 1)
        self.assertTrue(tasks.task_claim_mail(self.client)["ok"])
        self.assertEqual(self.client.call.call_args_list, [
            call(QUERY, {"MailID": "b"}), call(CLAIM, {"MailIDList": ["a"]}),
            call(QUERY, {"MailID": "a"}), call(CLAIM, {"MailIDList": ["b"]}),
        ])

    def test_rule_change_during_query_applies_to_new_mail(self):
        stamina = mail("new", items=("3",), expires=NOW + 24 * 3600_000)

        def query_and_change_rule(route, payload):
            self.assertEqual(route, QUERY)
            self.account.params[TASK] = {"reserveStamina": True}
            self.account.notify_config_changed()
            return {"Mails": [stamina]}

        self.enable()
        self.client.call.side_effect = query_and_change_rule
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.assertEqual(self.account.mail_claim_status()["reservedCount"], 1)
        self.client.call.assert_called_once_with(QUERY, {"MailID": ""})

    def test_disabling_rule_releases_reserved_mail_and_preserves_other_account(self):
        other = self.make_account("other")
        stamina = mail("new", items=("3",), expires=NOW + 24 * 3600_000)
        self.cache(stamina)
        self.account.params[TASK] = {"reserveStamina": True, "expiryHours": 8}
        self.enable()
        self.client.call.side_effect = [{"Mails": []}, confirmations(stamina)]
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.assertEqual(self.account.mail_claim_status()["reservedCount"], 1)
        self.account._wake.clear()
        with patch.object(appcore, "_require", return_value=self.account), \
                patch.object(config, "save_account") as saved:
            appcore.set_toggles(self.account.email, None, {TASK: {"reserveStamina": False, "expiryHours": 8}})
        saved.assert_called_once_with(self.account.email, toggles={TASK: True}, params=self.account.params)
        self.assertTrue(self.account._wake.is_set())
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.account.mail_claim_status()["reservedCount"], 0)
        self.assertEqual(other.params, {})
        other.client.call.assert_not_called()
        self.assertEqual(self.client.call.call_args_list, [
            call(QUERY, {"MailID": "new"}), call(CLAIM, {"MailIDList": ["new"]}),
        ])

    def test_manual_single_mail_uses_only_selected_id_and_ignores_auto_reservation(self):
        chosen = mail("chosen", items=("3",), expires=NOW + 36 * 3600_000)
        other = mail("other", items=("2",))
        self.cache(other, chosen, mail("expired", expires=NOW))
        self.account.params[TASK] = {"reserveStamina": True, "expiryHours": 8}
        self.assertEqual(self.account.mail_claim_status()["reservedCount"], 1)
        self.client.call.return_value = confirmations(other, chosen, chosen)
        before = tasks.mailbox_snapshot(self.client)
        with patch.object(appcore, "_require", return_value=self.account):
            result, = appcore.run(self.account.email, ["claim_mail"],
                                  {"claim_mail": {"mailId": "chosen"}})["results"]
        self.assertTrue(result["ok"])
        self.assertEqual(result["name"], tasks.TASKS[TASK]["name"])
        self.assertEqual(result["detail"], "共领取 1 封邮件")
        self.assertEqual(len(result["raw"]), 1)
        self.client.call.assert_called_once_with(CLAIM, {"MailIDList": ["chosen"]})
        after = tasks.mailbox_snapshot(self.client)
        self.assertGreater(after["revision"], before["revision"])
        self.assertEqual([m["id"] for m in after["mails"]], ["other"])
        self.assertEqual(self.account.mail_claim_status()["reservedCount"], 0)

    def test_invalid_or_stale_single_mail_id_never_falls_back_to_all(self):
        self.cache(mail("available"), mail("received", received=True), mail("expired", expires=NOW))
        for mid in ("received", "expired", "gone"):
            with self.subTest(mid=mid):
                result = tasks.task_claim_mail(self.client, {"mailId": mid})
                self.assertTrue(result["skipped"])
        for params in ({"mailId": None}, {"mailId": ""}, {"mailId": " "}, {"mailId": ["available"]},
                       {"id": "available"}, [], "available"):
            with self.subTest(params=params):
                self.assertFalse(tasks.task_claim_mail(self.client, params)["ok"])
        self.client.call.assert_not_called()
        self.assertFalse(self.cached()["available"]["IsReceived"])

    def test_retry_single_mail_reconciles_lost_response_before_any_resubmission(self):
        selected = mail("selected")
        self.cache(selected, mail("other"))
        self.client.call.side_effect = [GameError("lost"), {"Mails": []},
                                        {"Mails": [mail("selected", received=True)]}]
        params = {"mailId": "selected"}
        self.assertFalse(tasks.task_claim_mail(self.client, params)["ok"])
        self.assertFalse(tasks.task_claim_mail(self.client, params)["ok"])
        self.assertTrue(tasks.task_claim_mail(self.client, params)["skipped"])
        self.assertEqual(self.client.call.call_args_list, [
            call(CLAIM, {"MailIDList": ["selected"]}),
            call(QUERY, {"MailID": "other"}), call(QUERY, {"MailID": "other"}),
        ])
        self.assertTrue(self.cached()["selected"]["IsReceived"])
        self.assertFalse(self.cached()["other"]["IsReceived"])

    def test_single_mail_retry_only_reclaims_after_confirmation_then_batch_claims_rest(self):
        chosen, rest = mail("chosen"), mail("rest")
        self.cache(chosen, rest)
        self.client.call.side_effect = [confirmations(rest), {"Mails": [chosen]}, confirmations(chosen),
                                        {"Mails": []}, confirmations(rest)]
        self.assertFalse(tasks.run_task(self.client, "claim_mail", {"mailId": "chosen"})["ok"])
        self.assertTrue(tasks.run_task(self.client, "claim_mail", {"mailId": "chosen"})["ok"])
        self.assertTrue(tasks.run_task(self.client, "claim_mail", {})["ok"])
        self.assertEqual(self.client.call.call_args_list, [
            call(CLAIM, {"MailIDList": ["chosen"]}), call(QUERY, {"MailID": "chosen"}),
            call(CLAIM, {"MailIDList": ["chosen"]}), call(QUERY, {"MailID": "chosen"}),
            call(CLAIM, {"MailIDList": ["rest"]}),
        ])

    def test_manual_mailbox_hides_expired_and_received_messages(self):
        ready = {**mail("ready", items=("3",), expires=NOW + 24 * 3600_000),
                 "StaticID": "SignInReward", "MessageArgs": ["7"]}
        received = mail("received", received=True, items=("2",))
        expired = mail("expired", expires=NOW, items=("3",))
        new = {**mail("new", sent=NOW + 1000, items=("3",)), "StaticID": "Lunch"}
        self.cache(ready, received, expired)
        self.account.params[TASK] = {"reserveStamina": True}
        self.client.call.side_effect = [{"Mails": [new]}, {"Mails": []}, confirmations(ready, new)]
        with patch.object(appcore, "_require", return_value=self.account), \
                patch.object(tasks, "_localized_text", side_effect=lambda key: {
                    "T_Mail_Message_SignInReward": "第{0}天的月签到回馈",
                    "T_Mail_Message_Lunch": "团长能源补给到了。",
                }.get(key)), patch.object(tasks, "item_name", return_value="道具"):
            cached = appcore.mailbox_options(self.account.email)
            self.assertEqual([row["id"] for row in cached["mails"]], ["ready"])
            self.client.call.assert_not_called()
            self.assertEqual(cached["mails"][0]["message"], "第7天的月签到回馈")
            refreshed = appcore.mailbox_options(self.account.email, refresh=True)
            self.assertGreater(refreshed["revision"], cached["revision"])
            self.assertEqual([row["id"] for row in refreshed["mails"]], ["new", "ready"])
            self.assertTrue(tasks.task_claim_mail(self.client)["ok"])
            claimed = appcore.mailbox_options(self.account.email)
            self.assertGreater(claimed["revision"], refreshed["revision"])
            self.assertEqual(claimed["mails"], [])
        self.assertEqual(self.client.call.call_args_list, [
            call(QUERY, {"MailID": "received"}), call(QUERY, {"MailID": "expired"}),
            call(CLAIM, {"MailIDList": ["ready", "new"]}),
        ])

    def test_manual_mailbox_keeps_cached_content_when_refresh_fails(self):
        self.cache(mail("cached", items=("3",)))
        self.client.call.side_effect = GameError("offline")
        with patch.object(appcore, "_require", return_value=self.account):
            response = appcore.mailbox_options(self.account.email, refresh=True)
        self.assertEqual(response["refreshError"], "offline")
        self.assertEqual([row["id"] for row in response["mails"]], ["cached"])

    def test_mailbox_reads_shared_client_messages_with_new_and_old_snapshots(self):
        self.cache(
            {**mail("energy", items=("3",)), "StaticID": "GuildEnergy50"},
            {**mail("dinner"), "StaticID": "Dinner"},
        )
        for config_data in ({}, {"mailMessageKeys": {
                "GuildEnergy50": "T_Mail_Message_GuildEnergy30", "Dinner": "T_Mail_Message_Lunch"}}):
            with self.subTest(config_has_mail_table=bool(config_data)):
                snapshot = tasks.resources.Snapshot(files={"assets/game_config.json": config_data})
                with patch.object(tasks.resources.registry, "current", return_value=snapshot):
                    rows = {row["id"]: row for row in tasks.mailbox_snapshot(self.client)["mails"]}
                self.assertEqual(rows["energy"]["message"], "佣兵团已发送能源。")
                self.assertEqual(rows["energy"]["items"][0]["count"], 50)
                self.assertEqual(rows["dinner"]["message"], "团长能源补给到了。")


if __name__ == "__main__":
    unittest.main()
