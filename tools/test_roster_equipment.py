"""Offline checks of the inventory behind the equipment tab."""
from threading import Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend import appcore, runtime_data, server
from backend.game_client import GameClient


class RosterEquipmentTests(TestCase):
    def setUp(self):
        self.client = GameClient.__new__(GameClient)
        self.client.aid = self.client.session_id = "offline"
        self.client.account_state = {"ItemContainer": {"Items": []}}
        self.acc = SimpleNamespace(email="test", client=self.client, lock=Lock(), toggles={},
                                   state_revision=1, state_synced_at=0, state_sync_error=None,
                                   logs_since=lambda since: [], guild_snapshot=lambda: {})
        self.enterContext(patch.object(appcore.accounts, "get", return_value=self.acc))

    def test_equipment_details_are_lazy_and_match_the_exact_instance(self):
        self.client.account_state.update({
            "RoleDataContainer": {"Roles": [
                {"_id": {"$oid": "one"}, "StaticID": "H001"},
                {"_id": "two", "StaticID": "H002"},
            ]},
            "EquipmentContainer": {"Datas": [
                {"_id": "a", "StaticID": "E0105", "EquipRole": {"$oid": "two"}, "IsLock": 1,
                 "ClassLV": 4, "Set": "Speed", "LV": 15,
                 "MainProp": {"PropertyType": "AttackRate", "Value": .60},
                 "SubProps": {"SourceValues": [{"PropertyType": "SpeedValue", "Value": 12}]}},
                {"_id": {"$oid": "b"}, "StaticID": "E0105", "EquipRole": "one", "IsLock": False},
                {"_id": "c", "StaticID": "E0105", "SubProps": {"SourceValues": None}},
            ]},
        })
        with patch.object(appcore, "parse_equipment", side_effect=AssertionError("eager read")):
            initial = appcore.roster("test")
            self.assertEqual(initial["equipmentCount"], 3)
            self.assertNotIn("equipment", initial)
        with patch.object(server.update_service, "is_installing", return_value=False), self.acc.lock:
            result = server._route_api("GET", "/api/roster/equipment", {}, {"account": "test"})
            with self.assertRaises(appcore.ApiError):
                server._route_api("GET", "/api/roster/equipment", {}, {"account": "test", "since": "bad"})
        snapshot = result["equipment"]
        self.assertTrue(snapshot["full"])
        self.assertEqual(snapshot["revision"], initial["equipmentRevision"])
        self.assertEqual(snapshot["epoch"], initial["inventoryEpoch"])
        self.assertNotIn("owners", snapshot)
        a, b, c = snapshot["items"]
        self.assertEqual([a["id"], b["id"], c["id"]], ["a", "b", "c"])
        self.assertEqual([a["locked"], b["locked"], c["locked"]], [True, False, None])
        self.assertEqual(a["wearer"]["avatar"], appcore.avatar_url("H002"))
        self.assertEqual(b["wearer"]["name"], appcore.item_name("H001"))
        self.assertNotIn("wearer", c)
        self.assertEqual((a["slotCN"], a["level"], a["enhance"]), ("戒指", 85, 15))
        self.assertEqual((a["mainProp"]["text"], a["auxScore"]), ("60%", 42))

    def test_equipment_delta_handles_ownership_drop_and_cost_without_item_balance_changes(self):
        self.client.account_state.update({
            "RoleDataContainer": {"Roles": [{"_id": "one", "StaticID": "H001"}]},
            "EquipmentContainer": {"Datas": [
                {"_id": key, "StaticID": "E0101", "IsLock": False} for key in ("a", "b", "unchanged")
            ]},
        })
        start = appcore.roster_equipment("test")["equipment"]
        before = self.client.inventory_meta()
        self.client._apply_now_items({"Results": [
            {"CostItems": [{"Equipment": {"_id": "a"}}],
             "Drop": {"Items": [{"Equipment": {"_id": {"$oid": "c"}, "StaticID": "E0102"}}]}},
            {"NewEquips": [{"_id": {"$oid": "b"}, "EquipRole": "one"}]},
            {"Equip": {"_id": "b", "LV": 7, "IsLock": True}},
        ], "VirtualDrop": {"Items": [{"Equipment": {"_id": "virtual"}}]}})
        self.assertEqual(before, self.client.inventory_meta())
        meta = appcore.auto_logs("test")
        self.assertEqual(meta["equipmentCount"], 3)
        self.assertGreater(meta["equipmentRevision"], start["revision"])
        change = appcore.roster_equipment("test", start["revision"], start["epoch"])["equipment"]
        self.assertFalse(change["full"])
        self.assertEqual(change["removed"], ["a"])
        self.assertEqual([row["id"] for row in change["items"]], ["b", "c"])
        card = change["items"][0]
        self.assertEqual(card["wearer"]["name"], appcore.item_name("H001"))
        self.assertTrue(card["locked"])
        self.assertEqual(card["enhance"], 7)
        self.client._apply_now_items({"Drop": {"Items": [{"NowItem": {"StaticID": "1", "Count": 101}}]}})
        same = appcore.roster_equipment("test", change["revision"], change["epoch"])["equipment"]
        self.assertEqual((same["items"], same["removed"], same["revision"]), ([], [], change["revision"]))
        self.client._apply_now_items({"CostItems": [{"Equipment": {"_id": "c"}}]})
        change = appcore.roster_equipment("test", change["revision"], change["epoch"])["equipment"]
        self.assertEqual((change["items"], change["removed"]), ([], ["c"]))
        self.assertEqual(appcore.auto_logs("test")["equipmentCount"], 2)

    def test_equipment_full_replacement_on_relogin_or_expired_history(self):
        start = self.client.equipment_snapshot()
        self.assertEqual(start["items"], {})
        for i in range(70):
            self.client._apply_now_items({"Equip": {"_id": "e1", "StaticID": "E0101", "LV": i % 16}})
        snapshot = self.client.equipment_snapshot(start["revision"], start["epoch"])
        self.assertTrue(snapshot["full"])
        self.assertEqual(snapshot["items"]["e1"]["LV"], 69 % 16)
        self.assertTrue(self.client.equipment_snapshot(snapshot["revision"], "different")["full"])
        self.client._replace_account_state({"EquipmentContainer": {}})
        reset = appcore.roster_equipment("test", snapshot["revision"], snapshot["epoch"])["equipment"]
        self.assertTrue(reset["full"])
        self.assertEqual(reset["items"], [])

    def test_equipment_lookup_is_shared_per_resource_snapshot(self):
        self.client.account_state["EquipmentContainer"] = {"Datas": [
            {"_id": str(i), "StaticID": "E0105", "ClassLV": 4} for i in range(10)
        ]}
        key = "backend/equip_ref.json"
        old, new = [runtime_data.Snapshot(str(level), {key: {"E0105": {"level": level}}})
                    for level in (85, 90)]

        def levels():
            return [item["level"] for item in appcore.roster_equipment("test")["equipment"]["items"]]

        with patch.object(runtime_data.registry, "current", return_value=old) as current, \
                patch.object(old, "read", wraps=old.read) as read:
            with runtime_data.pin():
                self.assertEqual(levels(), [85] * 10)
                current.return_value = new
                self.assertEqual(levels(), [85] * 10)
            self.assertEqual(levels(), [90] * 10)
            self.assertEqual(sum(call.args[0] == key for call in read.call_args_list), 1)
