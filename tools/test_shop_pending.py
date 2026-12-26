"""Exercise the shared secret-shop shelf through both real entry points, offline."""
from __future__ import annotations

from unittest.mock import patch

from backend import accounts, appcore, server, tasks
from backend.game_client import GameClient, GameMessage
from backend.secret_shop import gold_balance, gold_price
from tools.test_secret_shop_login import BUY, RESET, SHOP, NEXT_RESET, LAST_RESET, SecretShopFixture, shelf


# Commodity ID, quantity and price from sd_Commodity. Reuse slot IDs across refreshes.
OFFERS = {"5": ("SecretShop2", 5, 184000), "6": ("SecretShop3", 50, 280000),
          "EC11": ("SecretShop1", 1, 24000), "25": ("SecretShop4", 80, 29000)}


def offers(*ids, stamp=LAST_RESET):
    records = shelf(*ids, stamp=stamp)
    for rec, sid in zip(records, ids):
        rec["StaticID"], rec["DropResult"]["Items"][0]["Item"]["Count"], _ = OFFERS[sid]
    return records


class ShopPendingTests(SecretShopFixture):
    def setUp(self):
        super().setUp()
        self.a = self.account
        self.a.params[SHOP] = {"wanted": ["5"]}
        self.state = self.client.account_state
        self.state["StoreRecordContainer"]["Records"] = offers("25")
        self.state["ItemContainer"] = {"Items": [{"StaticID": "1", "Count": 120000}]}
        self.inventory = object.__new__(GameClient)
        self.inventory.account_state = self.state
        self.inventory.inventory_increase_callback = self.client.inventory_increase_callback
        self.client.inventory_meta.return_value = {"inventoryEpoch": "test"}
        self.enterContext(patch.object(accounts, "get", return_value=self.a))
        self.enterContext(patch.object(appcore, "_require", return_value=self.a))
        self.enterContext(patch.object(appcore, "_status_snapshot",
                                       side_effect=lambda a: {"nextClaims": a.next_claims()}))
        self.new_shelves = []
        self.run = {"epoch": "test", "revision": self.a.state_revision}
        self.client.call.side_effect = self.respond

    def funds(self, *amounts):
        self.inventory._apply_now_items({"Results": [
            {"Drop": {"Items": [{"NowItem": {"StaticID": "1", "Count": n}}]}} for n in amounts
        ]})
        self.assertEqual(gold_balance(self.state), amounts[-1])

    def respond(self, route, args):
        self.assertTrue(self.a.lock.locked())
        if route == RESET:
            self.actions.append("paid" if args["IsUseGold"] else "free")
            records = offers(*self.new_shelves.pop(0), stamp=self.now)
            result = {"Records": records}
            GameClient._apply_store_records(self.client, result)
            return result
        self.assertEqual(route, BUY)
        sent = args["Record"]
        record = next(r for r in tasks.secret_shop_records(self.state) if r["_id"] == sent["_id"])
        self.assertEqual(record["BuyCount"], 0)
        self.assertEqual(record["StaticID"], sent["StaticID"])
        item = record["DropResult"]["Items"][0]
        sid = item.get("Item", {}).get("StaticID")
        price = OFFERS[sid][2] if sid else 100000
        self.assertEqual(gold_price(record), price)
        self.assertGreaterEqual(gold_balance(self.state), price)
        self.actions.append(sid or "equipment")
        self.funds(gold_balance(self.state) - price)
        result = {"CommodityRecord": {**record, "BuyCount": 1}, "Drop": record["DropResult"]}
        GameClient._apply_commodity_record(self.client, result)
        return result

    def start(self, *wanted):
        return server._route_api("POST", "/api/shop/reset", {
            "account": self.a.email, "shopRun": self.run, "autoBuy": list(wanted), "useGold": True}, {})

    def release(self, token, **extra):
        return server._route_api("POST", "/api/shop/release", {
            "account": self.a.email, "shopRun": self.run, "holdId": token, **extra}, {})

    def test_paid_restart_rebuys_first_and_does_not_spend_when_short(self):
        self.a.toggles[SHOP] = False
        self.new_shelves = [["5"], ["5"]]
        first = self.start("5")
        self.assertEqual(first["hold"]["names"], "招募契约 ×5")
        self.assertIn("184,000", first["hold"]["note"])
        self.assertIn("64,000", first["hold"]["note"])
        self.assertTrue(first["refreshed"])
        self.assertFalse(self.a.lock.locked())
        again = self.start("5")
        self.assertFalse(again["refreshed"])
        self.assertEqual(again["hold"]["id"], first["hold"]["id"])
        self.assertEqual(again["shelfId"], first["shelfId"])
        self.assertEqual(self.actions, ["paid"])
        self.a._wake.clear()
        self.funds(152000, 184000)
        self.assertFalse(self.a._wake.is_set())
        result = self.start("5")
        self.assertEqual(self.actions, ["paid", "5", "paid"])
        self.assertEqual(result["bought"], {"5": 5})
        self.assertIn("补购", result["preBoughtLines"][0])
        self.assertTrue(result["refreshed"])
        self.assertNotEqual(result["hold"]["id"], first["hold"]["id"])
        self.assertNotEqual(result["shelfId"], first["shelfId"])

    def test_free_waits_until_funded_without_spending_due_refresh(self):
        self.now = NEXT_RESET
        self.state["StoreRecordContainer"]["Records"] = offers("5")
        self.new_shelves = [["25"]]
        result = self.a.run_due()[0]
        self.assertIn("金币不足", result["detail"])
        self.assertTrue(result["ok"])
        self.assertEqual(self.a._shop_free_last, 0)
        self.assertIsNone(self.a.next_fixed_task_at_ms())
        self.assertEqual(self.a._next_wake_delay(), accounts.SCAN_MAX_GAP)
        self.a._wake.clear()
        self.funds(183999)
        self.assertFalse(self.a._wake.is_set())
        self.assertEqual(self.a.run_due(), [])
        self.assertEqual(self.actions, [])
        self.funds(184000)
        self.assertTrue(self.a._wake.is_set())
        self.assertEqual(self.a.next_fixed_task_at_ms(), self.now)
        self.assertTrue(self.a.run_due()[0]["ok"])
        self.assertEqual(self.actions, ["5", "free"])
        self.assertNotIn("hold", self.a.next_claims()[SHOP])
        self.assertEqual(self.a.run_due(), [])

    def test_sweep_wakes_matching_automatic_order_and_keeps_cooldown(self):
        self.now = NEXT_RESET
        self.new_shelves = [["5"], ["25"]]
        self.a.run_due()
        self.assertEqual(self.actions, ["free"])
        self.assertFalse(self.a.lock.locked())
        self.now += 60000
        self.a._wake.clear()
        self.funds(160000, 200000)
        self.assertTrue(self.a._wake.is_set())
        self.a.run_due()
        self.assertEqual(self.actions, ["free", "5"])
        self.assertEqual(self.a.next_claims()[SHOP]["nextMs"], NEXT_RESET + tasks.SHOP_FREE_COOLDOWN_MS)
        self.start("5")
        self.assertEqual(self.actions, ["free", "5", "paid"])

    def test_free_target_cannot_be_lost_by_switching_to_paid(self):
        self.now = NEXT_RESET
        self.new_shelves = [["5"], ["25"]]
        self.a.run_due()
        self.funds(191000)
        self.assertFalse(self.start("6")["refreshed"])
        self.assertEqual(self.actions, ["free"])
        self.assertTrue(self.start("5")["refreshed"])
        self.assertEqual(self.actions, ["free", "5", "paid"])
        self.assertEqual(self.a.run_toggles([SHOP], "排队·"), [])

    def test_auto_cannot_buy_or_refresh_away_a_manual_only_target(self):
        self.a.run_due()
        self.new_shelves = [["6"], ["25"]]
        self.start("6")
        self.a._wake.clear()
        self.funds(300000)
        self.assertFalse(self.a._wake.is_set())
        self.now += tasks.SHOP_FREE_COOLDOWN_MS
        self.assertEqual(self.a.run_due(), [])
        self.assertEqual(self.actions, ["paid"])
        self.assertTrue(self.start("6")["refreshed"])
        self.assertEqual(self.actions, ["paid", "6", "paid"])

    def test_multiple_slots_recheck_post_purchase_balance_and_skip_sold(self):
        self.a.params[SHOP]["wanted"] = ["6", "5", "EC11"]
        self.state["StoreRecordContainer"]["Records"] = offers("5", "EC11", "6")
        self.a.run_due()
        self.assertEqual(self.actions, ["EC11"])
        self.assertIn("464,000", self.a.next_claims()[SHOP]["hold"]["note"])
        self.funds(290000)
        self.a.run_due()
        self.assertEqual(self.actions, ["EC11", "5"])
        self.assertEqual(self.a.next_claims()[SHOP]["hold"]["names"], "神秘契约 ×50")
        self.funds(280000)
        self.a.run_due()
        self.assertEqual(self.actions, ["EC11", "5", "6"])
        self.assertFalse(self.a.shop_guard.pending)

    def test_skip_is_bound_to_one_batch_and_does_not_buy_or_refresh_itself(self):
        self.a.run_due()
        self.new_shelves = [["5"], ["5"], ["25"]]
        first = self.start("5")["hold"]
        self.release(first["id"])
        self.assertEqual(self.actions, ["paid"])
        self.assertEqual(self.a.run_due(), [])
        second = self.start("5")["hold"]
        self.assertNotEqual(second["id"], first["id"])
        with self.assertRaisesRegex(appcore.ApiError, "待购商品已变化"):
            self.release(first["id"])
        self.assertFalse(self.start("5")["refreshed"])
        self.release(second["id"])
        self.now += tasks.SHOP_FREE_COOLDOWN_MS
        self.a.run_due()
        self.assertEqual(self.actions, ["paid", "paid", "free"])

    def test_deselect_only_releases_matching_origin(self):
        self.new_shelves = [["5", "6"], ["25"]]
        hold = self.start("5", "6")["hold"]
        self.release(hold["id"], wanted=["6"])
        self.assertEqual(self.a.next_claims()[SHOP]["hold"]["manualIds"], ["6"])
        self.assertTrue(self.start()["refreshed"])
        self.assertEqual(self.actions, ["paid", "paid"])

    def test_deselect_auto_releases_without_forcing_an_early_refresh(self):
        self.state["StoreRecordContainer"]["Records"] = offers("5")
        self.a.run_due()
        self.a.params[SHOP] = {"wanted": []}
        self.a.notify_config_changed()
        self.a.run_due()
        self.assertNotIn("hold", self.a.next_claims()[SHOP])
        self.assertEqual(self.actions, [])
        self.assertEqual(self.a.next_fixed_task_at_ms(), NEXT_RESET)

    def test_changed_login_shelf_clears_protection_and_invalidates_old_skip(self):
        self.new_shelves = [["6"]]
        hold = self.start("6")["hold"]
        self.state["StoreRecordContainer"]["Records"] = offers("6", stamp=self.now + 3000)
        self.a.reset_task_runtime()
        self.a.note_state_refreshed()
        self.assertFalse(self.a.shop_guard.pending)
        with self.assertRaisesRegex(appcore.ApiError, "登录状态已更新"):
            self.release(hold["id"])
        self.assertEqual(self.actions, ["paid"])

    def test_display_only_equipment_is_never_auto_purchased(self):
        eq = {"StaticID": "E0766", "ClassLV": 4, "Set": "Speed",
              "MainProp": {"PropertyType": "SpeedValue", "Value": 8}}
        rec = offers("25")[0]
        rec["StaticID"] = "SecretShop13_1"
        rec["DropResult"]["Items"] = [{"Equipment": eq}]
        self.state["StoreRecordContainer"]["Records"] = [rec]
        self.a.params[SHOP].update(equipmentMode="auto", equipmentEnabled=True, equipmentScheme={
            "slots": {"boots": [{"sets": ["Speed"], "main": "SpeedValue", "subs": []}]}})
        self.funds(60000)
        self.a.run_due()
        self.assertTrue(self.a.shop_guard.pending)
        self.a.params[SHOP] = {**self.a.params[SHOP], "equipmentMode": "display"}
        self.a.notify_config_changed()
        self.assertEqual(len(self.a.run_due()[0]["legendaryMatches"]), 1)
        self.funds(120000)
        self.assertEqual(self.a.run_due(), [])
        self.assertFalse(self.a.shop_guard.pending)
        self.assertEqual(self.actions, [])

    def test_unknown_result_protects_both_entries_until_new_snapshot(self):
        self.funds(184000)
        self.state["StoreRecordContainer"]["Records"] = offers("5")
        self.client.call.side_effect = TimeoutError("network")
        with self.assertRaises(TimeoutError):
            self.start("5")
        self.client.call.side_effect = self.respond
        self.assertFalse(self.start("5")["refreshed"])
        self.a.run_due()
        self.assertEqual(self.actions, [])
        self.a.note_state_refreshed()
        self.a.run_due()
        self.assertEqual(self.actions, ["5"])

    def test_manual_hit_auto_selected_buys_on_gold_increase_without_more_diamonds(self):
        self.a.run_due()
        self.new_shelves = [["5"]]
        paid = self.start("5")
        self.assertEqual(self.actions, ["paid"])
        self.a._wake.clear()
        self.funds(199000)
        self.assertTrue(self.a._wake.is_set())
        result = self.a.run_due()[0]
        self.assertIn("补购", result["detail"])
        self.assertEqual(self.actions, ["paid", "5"])
        self.assertEqual(result["shelfId"], paid["shelfId"])
        self.assertEqual(self.a.run_due(), [])

    def test_deselect_auto_while_disabled_does_not_block_other_entry(self):
        self.state["StoreRecordContainer"]["Records"] = offers("5")
        self.a.run_due()
        self.a.toggles[SHOP] = False
        self.a.notify_config_changed()
        with patch.object(appcore.config, "save_account"):
            result = appcore.set_toggles(self.a.email, {SHOP: False}, {SHOP: {"wanted": []}})
        self.assertNotIn("hold", result["nextClaims"][SHOP])
        self.assertEqual(self.actions, [])
        self.new_shelves = [["25"]]
        self.assertTrue(self.start("6")["refreshed"])
        self.assertEqual(self.actions, ["paid"])

    def test_relogin_on_same_shelf_keeps_manual_only_target_protected(self):
        self.new_shelves = [["6"]]
        self.start("6")
        self.a.reset_task_runtime()
        self.a.note_state_refreshed()
        self.now += tasks.SHOP_FREE_COOLDOWN_MS
        self.a.run_due()
        self.assertEqual(self.actions, ["paid"])
        self.assertEqual(self.a.next_claims()[SHOP]["hold"]["manualIds"], ["6"])

    def test_missing_commodity_record_does_not_repeat_confirmed_purchase(self):
        self.state["StoreRecordContainer"]["Records"] = offers("5", "6")
        self.funds(185000)
        self.client.call.side_effect = lambda route, args: {"Drop": args["Record"]["DropResult"]}
        first = self.start("5", "6")
        self.assertEqual(first["bought"], {"5": 5})
        self.assertFalse(first["refreshed"])
        self.assertFalse(self.start("5", "6")["refreshed"])
        self.assertEqual(self.client.call.call_count, 1)

    def test_automatic_equipment_recovers_on_gold_and_does_not_need_another_refresh(self):
        rec = offers("25")[0]
        rec["StaticID"] = "SecretShop13_1"
        rec["DropResult"]["Items"] = [{"Equipment": {"StaticID": "E0766", "ClassLV": 4,
            "Set": "Speed", "MainProp": {"PropertyType": "SpeedValue", "Value": 8}}}]
        self.state["StoreRecordContainer"]["Records"] = [rec]
        self.a.params[SHOP].update(equipmentMode="auto", equipmentEnabled=True, equipmentScheme={
            "slots": {"boots": [{"sets": ["Speed"], "main": "SpeedValue", "subs": []}]}})
        self.funds(60000)
        self.a.run_due()
        self.assertFalse(self.start()["refreshed"])
        self.funds(100000)
        self.a.run_due()
        self.assertFalse(self.a.shop_guard.pending)
        self.assertEqual(self.actions, ["equipment"])

    def test_dynamic_catalog_and_legacy_price_fallback(self):
        from backend import runtime_data
        for rule, expected in (({}, 184000), ({"currency": "1", "price": 189000}, 189000)):
            snapshot = runtime_data.Snapshot(files={"backend/commodity_catalog.json":
                {"commodities": {"SecretShop2": {"store": "SecretShop", **rule}}}})
            with self.subTest(rule=rule), patch.object(runtime_data, "snapshot", return_value=snapshot):
                self.assertEqual(gold_price(offers("5")[0]), expected)

    def test_business_rejection_does_not_continuously_retry(self):
        self.state["StoreRecordContainer"]["Records"] = offers("5")
        self.funds(190000)
        self.client.call.side_effect = GameMessage("NotEnoughGold")
        self.assertIn("NotEnoughGold", self.a.run_due()[0]["detail"])
        self.assertEqual(self.a.run_due(), [])
        self.assertEqual(self.client.call.call_count, 1)
        self.client.call.side_effect = self.respond
        self.funds(200000)
        self.a.run_due()
        self.assertEqual(self.actions, ["5"])
