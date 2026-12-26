"""Offline coverage for login purchases and the independent free refresh timer."""

import unittest
from unittest.mock import Mock, patch

from backend import accounts, config, tasks
from backend.game_client import GameClient, GameMessage
from backend.updater import service as update_service


SHOP = "shop_free"
BUY = "StoreHandler.BuyCommodity"
RESET = "StoreHandler.ResetRandomStore"
NOW = 1_791_508_000_000
LAST_RESET = NOW - 300_000
NEXT_RESET = LAST_RESET + tasks.SHOP_FREE_COOLDOWN_MS


def shelf(*goods, stamp=LAST_RESET):
    return [{"_id": str(i), "Store": "SecretShop", "StaticID": f"SecretShop{i + 1}",
             "BuyCount": 0, "LastResetTime": {"$date": stamp},
             "DropResult": {"Items": [{"Item": {"StaticID": sid, "Count": 1}}]}}
            for i, sid in enumerate(goods)]


class SecretShopFixture(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.client = Mock(spec=GameClient)
        self.client.account_state = {"StoreRecordContainer": {"Records": shelf("5", "6", "EC11")}}
        self.client.is_connected.return_value = True
        self.client._auth_data.side_effect = lambda data: data
        self.client.call.side_effect = self.reply
        self.actions = []
        email = "shop@example.invalid"
        toggles = dict.fromkeys(accounts.DEFAULT_TASK_TOGGLES, False)
        toggles[SHOP] = True
        saved = {"toggles": toggles, "params": {SHOP: {"wanted": ["5", "EC11"]}}}
        self.enterContext(patch.object(config, "load_accounts", return_value={email: saved}))
        self.enterContext(patch.object(config, "get_auto_relogin_config", return_value={"enabled": False}))
        self.enterContext(patch.object(accounts.time, "time", side_effect=lambda: self.now / 1000))
        self.enterContext(patch.object(accounts.redeem_codes, "next_refresh_delay", return_value=86400))
        self.enterContext(patch.object(accounts.summon_history, "delay", return_value=None))
        self.enterContext(patch.object(update_service, "is_installing", return_value=False))
        self.enterContext(patch("httpx.Client.request", side_effect=AssertionError("Real HTTP forbidden")))
        self.account = accounts.Account(email, self.client, None)
        self.account._state_refresh_at = self.now / 1000 + 86400
        self.addCleanup(self.account.stop_scheduler)

    def reply(self, route, data):
        if route == RESET:
            self.assertEqual(data["IsUseGold"], 0)
            self.assertGreaterEqual(self.now, NEXT_RESET)
            self.actions.append("refresh")
            response = {"Records": shelf("6", "5", "1", stamp=self.now)}
            GameClient._apply_store_records(self.client, response)
            return response
        self.assertEqual(route, BUY)
        records = self.client.account_state["StoreRecordContainer"]["Records"]
        record = next(r for r in records if r["_id"] == data["Record"]["_id"])
        self.assertEqual(record["BuyCount"], 0)
        self.actions.append(record["DropResult"]["Items"][0]["Item"]["StaticID"])
        response = {"CommodityRecord": {**record, "BuyCount": 1}, "Drop": record["DropResult"]}
        GameClient._apply_commodity_record(self.client, response)
        return response


class SecretShopLoginTests(SecretShopFixture):
    def test_login_buys_once_and_keeps_original_refresh_deadline(self):
        a = self.account
        self.assertEqual(a.run_due("登录·", login_only=True), [])
        result = a.run_due("登录·", login_only=False)[0]
        self.assertTrue(result["ok"])
        self.assertNotIn("records", result)
        self.assertEqual(self.actions, ["5", "EC11"])
        self.assertEqual(len(a.logs_since(0)), 1)
        self.assertEqual(a.next_claims()[SHOP], {"ready": False, "nextMs": NEXT_RESET})
        self.assertEqual(a._next_wake_delay(), 3301)
        a.notify_config_changed()
        self.assertEqual(a.run_due(), [])
        self.assertEqual(a.run_toggles([SHOP], "重复·"), [])
        self.now = NEXT_RESET - 1000
        self.assertEqual(a.run_due(), [])
        self.now = NEXT_RESET
        self.assertTrue(a.run_due()[0]["ok"])
        self.assertEqual(self.actions, ["5", "EC11", "refresh", "5"])
        self.assertEqual(a.next_fixed_task_at_ms(), self.now + tasks.SHOP_FREE_COOLDOWN_MS)

    def test_already_due_buys_unsold_targets_on_both_shelves(self):
        self.now = NEXT_RESET
        self.client.account_state["StoreRecordContainer"]["Records"][0]["BuyCount"] = 1
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.actions, ["EC11", "refresh", "5"])
        self.assertEqual(self.account.run_due(), [])

    def test_server_time_controls_free_refresh_even_if_local_clock_is_ahead(self):
        self.now = NEXT_RESET
        self.client.account_state["Utc"] = NOW / 1000
        self.account.note_state_refreshed()
        self.assertTrue(self.account.run_due()[0]["ok"])
        self.assertEqual(self.actions, ["5", "EC11"])
        self.assertEqual(self.account._next_wake_delay(), 3301)

    def test_insufficient_currency_is_reported_once_and_does_not_block_other_items(self):
        def limited_gold(route, data):
            if data["Record"]["_id"] == "0":
                raise GameMessage("NotEnoughGold")
            return self.reply(route, data)

        self.client.call.side_effect = limited_gold
        result = self.account.run_due()[0]
        self.assertIn("NotEnoughGold", result["detail"])
        self.assertEqual(self.actions, ["EC11"])
        self.assertEqual(self.account.run_due(), [])
        self.assertEqual(self.client.call.call_count, 2)

    def test_disabled_empty_selection_reenable_and_new_login(self):
        a = self.account
        a.toggles[SHOP] = False
        a.notify_config_changed()
        self.assertEqual(a.run_toggles([SHOP], "已关停·"), [])
        a.params[SHOP]["wanted"] = []
        a.toggles[SHOP] = True
        a.notify_config_changed()
        self.assertTrue(a.run_due()[0]["skipped"])
        self.assertEqual(a.logs_since(0), [])
        self.client.call.assert_not_called()
        a.toggles[SHOP] = False
        a.notify_config_changed()
        a.params[SHOP]["wanted"] = ["5"]
        a.toggles[SHOP] = True
        a.notify_config_changed()
        self.assertTrue(a.run_due()[0]["ok"])
        self.assertEqual(self.actions, ["5"])
        self.client.account_state["StoreRecordContainer"]["Records"] = shelf("6", "5")
        a.note_state_refreshed()
        self.assertTrue(a.run_due()[0]["ok"])
        self.assertEqual(self.actions, ["5", "5"])

    def test_unconfirmed_purchase_waits_for_login_and_rechecks_sold_slots(self):
        a = self.account
        self.client.call.side_effect = TimeoutError("timeout")
        self.assertFalse(a.run_due()[0]["ok"])
        self.assertIsNone(a.next_fixed_task_at_ms())
        self.assertIn("未确认", a.next_claims()[SHOP]["hold"]["note"])
        self.client.call.side_effect = self.reply
        self.now = NEXT_RESET
        self.assertEqual(a.run_due(), [])
        self.assertEqual(self.client.call.call_count, 1)
        # 等待期间不能盲重发；重登后已售罄的一档不能再买。
        self.client.account_state["StoreRecordContainer"]["Records"][0]["BuyCount"] = 1
        a.reset_task_runtime()
        a.note_state_refreshed()
        self.assertTrue(a.run_due()[0]["ok"])
        self.assertEqual(self.actions, ["EC11", "refresh", "5"])

    def test_missing_server_stamp_respects_last_refresh_even_after_relogin(self):
        a = self.account
        a._shop_free_last = LAST_RESET / 1000
        self.client.account_state["StoreRecordContainer"]["Records"] = shelf("5", stamp=0)
        a.note_state_refreshed()
        self.assertTrue(a.run_due()[0]["ok"])
        self.assertEqual(self.actions, ["5"])
        self.assertEqual(a.next_claims()[SHOP]["nextMs"], NEXT_RESET)

    def test_equipment_mode_and_saved_disabled_filter(self):
        equip = {"StaticID": "E0766", "ClassLV": 4, "Set": "Speed",
                 "MainProp": {"PropertyType": "SpeedValue", "Value": 8}}
        scheme = {"slots": {"boots": [{"sets": ["Speed"], "main": "SpeedValue", "subs": []}]}}
        records = shelf("6", "1")
        records[1]["DropResult"]["Items"] = [{"Equipment": equip}]
        self.client.account_state["StoreRecordContainer"]["Records"] = records
        a = self.account
        cfg = a.params[SHOP]
        cfg.update(equipmentScheme=scheme, equipmentMode="auto", equipmentEnabled=False)
        self.assertTrue(a.run_due()[0]["skipped"])
        cfg.update(equipmentEnabled=True, equipmentMode="display")
        a.note_state_refreshed()
        result = a.run_due()[0]
        self.assertEqual(result["legendaryMatches"][0]["index"], 1)
        self.assertEqual(result["stateRevision"], a.state_revision)
        self.assertEqual(a.shop_shelf[1], records[1])
        self.assertEqual(len(a.logs_since(0)), 1)
        self.client.call.assert_not_called()
        cfg["equipmentMode"] = "auto"
        a.note_state_refreshed()
        self.client.call.side_effect = [{}]
        result = a.run_due()[0]
        self.assertIn("自动购买 1 件85级传说装备", result["detail"])
        self.assertEqual(result["stateRevision"], a.state_revision)
        self.assertNotEqual(a.logs_since(0)[0]["result"]["stateRevision"], a.state_revision)
        self.assertFalse(result["skipped"])
        self.assertEqual(result["legendaryMatches"], [])
        self.assertEqual(self.client.call.call_count, 1)
        self.assertEqual(self.client.call.call_args.args[0], BUY)


if __name__ == "__main__":
    unittest.main()
