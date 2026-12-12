"""Exercise stock previews and confirmed batches through the HTTP router, fully offline."""
from threading import Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend import appcore
from backend.game_client import GameClient
from backend.server import _route_api


RULE = {"stars": [3], "smartKeepSSS": False, "smartKeepMax": False}


def member(index):
    return {
        "_id": {"$oid": f"role-{index:02}"}, "StaticID": "H070", "Star": 3, "LV": 1, "Exp": 0,
        "AwakenLV": 0, "AwakenValue": 0, "ImprintLV": 0, "IsSelfImprintOpen": False,
        "IsSelfImprint": False, "Locks": [], "IsLock": False, "IsFavorite": False,
        "IsDispatched": False, "Skills": {"Skills": [{"Level": 1, "StaticID": "H070S1"}]},
    }


def bond(index):
    return {"_id": {"$oid": f"bond-{index:02}"}, "StaticID": "A0038", "Exp": 0, "LV": 0,
            "Enhance": 0, "IsLock": False, "IsNew": False}


class InventorySaleApiTests(TestCase):
    def setUp(self):
        self.client = GameClient.__new__(GameClient)
        self.client.aid = self.client.session_id = "offline"
        self.roles = [member(i) for i in range(15)]
        self.bonds = [bond(i) for i in range(7)]
        self.roles[0]["IsLock"] = True
        self.bonds[0]["EquipRole"] = self.roles[0]["_id"]
        self.client.account_state = {"RoleDataContainer": {"Roles": self.roles}, "Artifacts": {"Datas": self.bonds},
                                     "EquipmentContainer": {"Datas": []}, "ItemContainer": {"Items": []}}
        self.requests = []
        self.client.call = self.settle
        acc = SimpleNamespace(client=self.client, lock=Lock())
        self.enterContext(patch.object(appcore, "_require", return_value=acc))

    def settle(self, route, data):
        if route == "RoleHandler.SellRoles":
            keys = data["RoleIDs"]
            result = {"RemoveRoleIDs": keys}
        else:
            self.assertEqual(route, "ArtifactHandler.SellArtifacts")
            keys = [item["Artifact"]["_id"] for item in data["CostItems"]]
            result = {"CostItems": data["CostItems"]}
        self.requests.append(keys)
        result["Drop"] = {"Items": [{"Item": {"StaticID": "1", "Count": 10 * len(keys)}}]}
        self.client._apply_now_items(result)
        return result

    def request(self, kind, confirmation=None, account="test-account", *, rule=None):
        body = {"account": account, "kind": kind, "rule": RULE if rule is None else rule}
        op = "preview"
        if confirmation is not None:
            body["confirmation"] = confirmation
            op = "sell"
        return _route_api("POST", "/api/inventory-sale/" + op, body, {})

    def test_confirmed_preview_batches_and_applies_actual_rewards(self):
        for kind, count, batches in (("role", 14, [12, 2]), ("artifact", 6, [4, 2])):
            with self.subTest(kind=kind):
                self.requests.clear()
                preview = self.request(kind)
                self.assertNotIn("ids", preview)
                self.assertEqual(preview["count"], count)
                self.assertEqual(preview["groups"][0]["kept"], 1)
                result = self.request(kind, preview["confirmation"])
                self.assertEqual(list(map(len, self.requests)), batches)
                self.assertIn(f"{count * 10}金币", result["detail"])
                self.assertEqual(self.request(kind)["count"], 0)
                with self.assertRaises(appcore.ApiError) as rejected:
                    self.request(kind, preview["confirmation"])
                self.assertEqual(rejected.exception.status, 409)
        self.assertEqual(self.client.account_state["RoleDataContainer"]["Roles"], [self.roles[0]])
        self.assertEqual(self.client.account_state["Artifacts"]["Datas"], [self.bonds[0]])

    def test_changed_protections_and_other_scopes_invalidate_confirmation(self):
        token = self.request("role")["confirmation"]
        for kind, account in (("artifact", "test-account"), ("role", "another-account")):
            with self.assertRaises(appcore.ApiError) as rejected:
                self.request(kind, token, account)
            self.assertEqual(rejected.exception.status, 409)
        self.roles[-1]["IsFavorite"] = True
        with self.assertRaises(appcore.ApiError) as rejected:
            self.request("role", token)
        self.assertEqual(rejected.exception.status, 409)
        self.assertEqual(self.requests, [])

    def test_bond_inheritance_and_special_protection_rechecked_at_confirmation(self):
        self.bonds[:] = [{**bond(0), "Enhance": 2}, {**bond(1), "Enhance": 1}, bond(2), bond(3)]
        self.bonds.extend({**bond(i), "StaticID": "A0022"} for i in range(4, 11))
        self.bonds.extend({**bond(i), "StaticID": "A0019"} for i in range(11, 18))
        preview = self.request("artifact", rule={})
        self.assertEqual([(g["staticID"], g["count"]) for g in preview["groups"]], [("A0038", 1), ("A0019", 1)])
        self.assertEqual(self.request("artifact", rule={"protectedArtifacts": []})["count"], 3)

        self.bonds[1]["Enhance"] = 0
        with self.assertRaises(appcore.ApiError) as rejected:
            self.request("artifact", preview["confirmation"], rule={})
        self.assertEqual(rejected.exception.status, 409)
        self.assertEqual(self.requests, [])

    def test_partial_batch_keeps_confirmed_progress_and_quarantines_the_remainder(self):
        def partial(route, data):
            if self.requests:
                return self.settle(route, {**data, "RoleIDs": data["RoleIDs"][:1]})
            return self.settle(route, data)

        self.client.call = partial
        preview = self.request("role")
        with self.assertRaisesRegex(appcore.ApiError, "已传送 13 名团员"):
            self.request("role", preview["confirmation"])
        self.assertEqual(list(map(len, self.requests)), [12, 1])
        self.assertEqual(len(self.client._inventory_sale_pending), 1)
        self.assertEqual(self.request("role")["count"], 0)

    def test_changed_team_protects_new_member_and_releases_previous_member(self):
        for team_id, slot in (("0", "Settings"), ("PVPDefence", "PVPDefendTeam")):
            with self.subTest(team_id=team_id):
                old = {"ID": team_id, "TeamSetting": {"RolePosMap": {"role-01": 0}}}
                new = {"ID": team_id, "TeamSetting": {"RolePosMap": {"role-02": 0}}}
                self.client.account_state["Teams"] = {slot: [old] if slot == "Settings" else old}
                old_preview = self.request("role")
                self.client._apply_saved_team({"Request": {"System": "", "Team": new}})
                preview = self.request("role")
                self.assertEqual(preview["count"], old_preview["count"])
                self.assertNotEqual(preview["confirmation"], old_preview["confirmation"])
