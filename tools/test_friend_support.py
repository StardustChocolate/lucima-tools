"""Offline account tests for the support reward schedule."""

import unittest
from unittest.mock import Mock, call, patch

from backend import accounts, appcore, config, tasks
from backend.game_client import GameClient
from backend.updater import service as update_service


TASK = "friend_support"
QUERY = "SupportFriendHandler.QuerySupportRewardTime"
CLAIM = "SupportFriendHandler.GetReward"
NOW = 1_791_508_000_000


def result(next_ms, *, points=0, reported=100):
    items = [{"Item": {"StaticID": "24", "Count": points},
              "NowItem": {"StaticID": "24", "Count": points + 330}}] if points else []
    return {"SupportInfo": {"Point": reported, "NextRewardTime": {"$date": next_ms}},
            "Drop": {"Items": items}}


class FriendSupportTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.saved = self.enterContext(patch.object(config, "load_accounts", return_value={
            "support@example.invalid": {"toggles": {"month_signin": False, "send_meal": False}},
        }))
        self.enterContext(patch.object(tasks.time, "time", side_effect=lambda: self.now / 1000))
        self.enterContext(patch.object(config, "get_auto_relogin_config", return_value={"enabled": False}))
        self.enterContext(patch.object(update_service, "is_installing", return_value=False))
        self.enterContext(patch.object(accounts.redeem_codes, "next_refresh_delay", return_value=3600))
        self.enterContext(patch("httpx.Client.request", side_effect=AssertionError("Real HTTP forbidden")))
        self.client = Mock(spec=GameClient)
        self.client.account_state = {}
        self.client.is_connected.return_value = True
        self.client._auth_data.return_value = {}
        self.account = self.make_account("support@example.invalid")

    def make_account(self, email, client=None):
        account = accounts.Account(email, client or self.client, None)
        account._state_refresh_at = (NOW + 3600_000) / 1000
        self.addCleanup(account.stop_scheduler)
        return account

    def test_defaults_on_and_saved_choices_win(self):
        self.saved.return_value["disabled@example.invalid"] = {"toggles": {TASK: False}}
        new = self.make_account("new@example.invalid")
        self.assertTrue(all(new.toggles[key] for key in ("month_signin", "send_meal", TASK)))
        self.assertFalse(self.account.toggles["month_signin"])
        self.assertFalse(self.account.toggles["send_meal"])
        disabled = self.make_account("disabled@example.invalid")
        self.assertFalse(disabled.toggles[TASK])
        self.assertNotIn(TASK, disabled._due_ids())
        self.account._run_startup_tasks()
        self.client.call.assert_not_called()

    def test_query_future_then_collect_at_server_time_without_another_query(self):
        due = NOW + 45_000
        next_ms = NOW + 280_000
        self.client.call.side_effect = [{"NextRewardTime": {"$date": due}}, result(next_ms, points=35)]
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.assertEqual(self.account.next_fixed_task_at_ms(), due)
        self.assertEqual(self.account._next_wake_delay(), 45)
        self.assertEqual(self.account.logs_since(0), [])
        with patch.object(accounts, "get", return_value=self.account):
            self.assertEqual(appcore.auto_logs(self.account.email)["friendSupportClaim"]["nextMs"], due)

        self.now = due - 1
        self.assertEqual(self.account.run_due(), [])
        self.now = due
        self.assertEqual(self.account.run_due()[0]["detail"], "获得 35 友情点数")
        self.assertEqual(self.account.friend_support_status()["nextMs"], next_ms)
        self.assertEqual(self.account.run_toggles([TASK], "重复"), [])
        self.assertEqual(self.client.call.call_args_list, [call(QUERY, {}), call(CLAIM, {})])

    def test_zero_reward_advances_schedule_silently(self):
        next_ms = NOW + 3600_000
        self.client.call.side_effect = [{"NextRewardTime": NOW}, result(next_ms)]
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.assertEqual(self.account.friend_support_status()["nextMs"], next_ms)
        self.assertEqual(self.account.logs_since(0), [])

    def test_claim_timeout_rechecks_before_retry(self):
        later = NOW + 3600_000
        self.client.call.side_effect = [{"NextRewardTime": NOW}, TimeoutError("test timeout"),
                                        {"NextRewardTime": later}]
        self.assertFalse(self.account.run_due()[0]["ok"])
        retry_at = NOW + tasks.TASK_RETRY_MS
        self.assertEqual(self.account.friend_support_status()["nextMs"], retry_at)
        self.assertEqual(self.account.run_due(), [])
        self.now = retry_at
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.assertEqual(self.account.friend_support_status()["nextMs"], later)
        self.assertEqual(self.client.call.call_args_list, [call(QUERY, {}), call(CLAIM, {}), call(QUERY, {})])

    def test_switch_off_during_query_stops_claim_and_reopening_resyncs(self):
        def disable_after_query(route, _payload):
            self.assertEqual(route, QUERY)
            self.account.toggles[TASK] = False
            self.account.notify_config_changed()
            return {"NextRewardTime": NOW}

        self.client.call.side_effect = disable_after_query
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.client.call.assert_called_once_with(QUERY, {})
        self.assertEqual(self.account.run_due(), [])
        self.account.toggles[TASK] = True
        self.account.notify_config_changed()
        self.assertTrue(self.account.friend_support_status()["checking"])
        self.client.call.side_effect = [{"NextRewardTime": NOW + 600_000}]
        self.assertTrue(self.account.run_due()[0]["skipped"])
        self.account.note_state_refreshed()
        self.assertTrue(self.account.friend_support_status()["checking"])


if __name__ == "__main__":
    unittest.main()
