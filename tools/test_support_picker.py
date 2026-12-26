"""Offline coverage of the shared friend, profile, recommendation and favorite paths."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from backend import appcore, config, server, tasks
from backend.game_client import GameError


LIST = "SupportFriendHandler.QueryBattleSupportDataList"
FRIENDS = "FriendHandler.QueryFriendContainer"
SEARCH = "FriendHandler.SearchFriendList"
CARD = "AccountHandler.QueryPlayerCardData"


def player(uid):
    return {"CUID": uid, "Name": f"玩家{uid}", "LeaderSID": "H001", "LV": 68,
            "GuildSubInfo": {"_id": {"$oid": "guild"}, "GuildLV": 5}, "Exp": 100}


def slot(job, hero, lv=60):
    return {"SupportJob": job, "Role": {"StaticID": hero, "LV": lv, "ImprintLV": 2,
                                        "EquipmentMap": {"1": {"_id": {"$oid": "weapon"}}}}}


def card(uid, *slots, friend=False):
    return {"PlayerInfo": player(uid), "RoleDataList": list(slots), "IsFriend": friend}


class SupportPickerTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(config, "_SETTINGS_FILE", folder / "settings.json"))
        self.enterContext(patch.object(config, "_DATA_DIR", folder))
        self.enterContext(patch("httpx.Client.request", side_effect=AssertionError("no network")))
        self.enterContext(patch.object(server.update_service, "is_installing", return_value=False))
        self.client = SimpleNamespace(account_state={"Info": {"CUID": 1}}, _auth_data=lambda data=None: data or {},
                                      call=Mock(side_effect=self.game))
        self.acc = SimpleNamespace(email="alpha", client=self.client, state_revision=1, lock=Lock(),
                                   support_cache={}, support_lookups={}, support_directory=None)
        self.enterContext(patch.object(appcore, "_require", return_value=self.acc))
        self.friends = [player(21), player(22)]
        self.cards = {
            21: card(21, slot("Vanguard", "H003"), slot("Captain", "H009")),
            22: card(22, slot("Caster", "H005"), slot("Vanguard", "H017")),
            23: card(23, slot("Warrior", "H119")),
        }
        self.recommendations = [dict(self.cards[21], IsFriend=True), dict(self.cards[22], IsFriend=True),
                                self.cards[23]]

    def game(self, route, data):
        if route == LIST:
            return {"Datas": deepcopy(self.recommendations)}
        if route == FRIENDS:
            self.assertEqual(data, {"Type": "FriendList"})
            return {"FriendInfos": deepcopy(self.friends)} if self.friends else {"Utc": "0"}
        if route == SEARCH:
            return {"FriendInfos": [player(1), player(22), player(23), player(23)]} if data["Name"] == "玩家" else {}
        if route == CARD:
            self.assertIs(type(data["CUID"]), int)
            return {"BattleSupportData": deepcopy(self.cards[data["CUID"]])} if data["CUID"] in self.cards else {}
        self.fail(f"Unexpected request {route}")

    def get(self, route):
        return server._route_api("GET", "/api/" + route, {}, {"account": self.acc.email})

    def post(self, action, **data):
        return server._route_api("POST", "/api/support/" + action, {"account": self.acc.email, **data}, {})

    def battle(self, uid):
        return tasks._build_support(appcore._activity_support_entry(self.acc, str(uid)))

    def test_recommendations_include_guests_and_first_valid_slot_in_server_order(self):
        self.recommendations += [card(24), card(1, slot("Captain", "H002")), self.cards[21]]
        self.recommendations[1]["RoleDataList"][:0] = [None, {}, {"SupportJob": "Captain", "Role": {}}]
        response = self.get("activity/supports")
        self.client.call.assert_called_once_with(LIST, {})
        self.assertEqual([(item["hero"]["id"], item["isFriend"]) for item in response["supports"]],
                         [("H009", True), ("H005", True), ("H119", False)])
        self.assertEqual([self.battle(uid)["Job"] for uid in (21, 22, 23)], ["Captain", "Caster", "Warrior"])
        self.assertEqual(self.battle(23)["IsFriend"], 0)

    def test_friend_names_load_lazily_and_named_results_hide_own_account(self):
        people = self.get("support/friends")["players"]
        self.assertEqual([p["cuid"] for p in people], ["21", "22"])
        self.assertEqual(set(people[0]), {"cuid", "name", "avatar"})
        self.get("support/friends")
        self.client.call.assert_called_once_with(FRIENDS, {"Type": "FriendList"})
        result = self.post("search", query=" 玩家 ")
        self.assertEqual([p["cuid"] for p in result["players"]], ["22", "23"])
        self.client.call.assert_called_with(SEARCH, {"Name": "玩家"})
        self.assertEqual(self.post("search", query="无人")["players"], [])
        self.assertEqual(self.acc.support_lookups, {})

    def test_uid_uses_card_and_official_list_instead_of_the_card_flag(self):
        self.cards[23]["IsFriend"] = True
        found = self.post("search", query=" 022 ")
        self.assertTrue(found["support"]["isFriend"])
        self.assertEqual(found["support"]["hero"]["id"], "H005")
        self.assertFalse(self.post("search", query="23")["support"]["isFriend"])
        self.assertEqual(self.client.call.call_args_list, [
            call(FRIENDS, {"Type": "FriendList"}), call(CARD, {"CUID": 22}), call(CARD, {"CUID": 23})])
        sent = self.battle(22)
        self.assertEqual((sent["Job"], sent["IsFriend"], sent["IsNPC"]), ("Caster", 1, 0))
        self.assertEqual(sent["PlayerRoleData"]["PlayerInfo"]["GuildSubInfo"]["_id"], "guild")
        self.assertNotIn("Exp", sent["PlayerRoleData"]["PlayerInfo"])
        self.assertEqual(sent["PlayerRoleData"]["RoleData"]["EquipmentMap"]["1"]["_id"], "weapon")
        self.assertEqual(self.battle(23)["IsFriend"], 0)

    def test_cached_recommendations_are_selectable_in_directory_without_extra_card_queries(self):
        self.recommendations = [self.cards[22]]
        self.get("activity/supports")
        people = self.get("support/friends")["players"]
        self.assertNotIn("hero", people[0])
        self.assertEqual(people[1]["hero"]["id"], "H005")
        self.assertTrue(people[1]["isFriend"])
        self.assertEqual(self.client.call.call_args_list, [call(LIST, {}), call(FRIENDS, {"Type": "FriendList"})])
        self.recommendations.clear()
        self.get("activity/supports")
        self.assertEqual(self.battle(22)["Job"], "Caster")

    def test_explicit_lookup_and_favorite_survive_recommendation_rotation(self):
        self.post("search", query="22")
        self.recommendations.clear()
        self.get("activity/supports")
        self.assertEqual(self.battle(22)["Job"], "Caster")
        favorite = self.post("favorite", cuid="22")["favorite"]
        self.assertEqual(favorite["hero"]["id"], "H005")
        self.assertEqual(len(config.load_support_favs("alpha")["22"]["RoleDataList"]), 1)
        self.assertEqual(config.load_support_favs("beta"), {})
        before = appcore._activity_support_entry(self.acc, "22")
        self.recommendations = [card(22, slot("Captain", "H010"))]
        live = self.get("activity/supports")
        self.assertTrue(live["supports"][0]["isFriend"])
        self.assertEqual(live["favorites"][0]["hero"]["id"], "H010")
        self.assertEqual(tasks._build_support(before)["Job"], "Caster")
        self.recommendations.clear()
        self.acc.support_lookups.clear()
        self.assertFalse(self.get("activity/supports")["favorites"][0]["online"])
        self.assertEqual(self.battle(22)["Job"], "Captain")
        self.post("unfavorite", cuid="22")
        with self.assertRaises(appcore.ApiError):
            self.battle(22)

    def test_fresh_relationship_corrects_favorite_and_live_entry_without_mutating_running_battle(self):
        self.post("search", query="22")
        self.post("favorite", cuid="22")
        started = appcore._activity_support_entry(self.acc, "22")
        self.friends.clear()
        self.acc.state_revision += 1
        self.assertEqual(self.get("support/friends")["players"], [])
        self.assertEqual(self.battle(22)["IsFriend"], 0)
        self.assertEqual(config.load_support_favs("alpha")["22"]["IsFriend"], 0)
        self.assertEqual(started["IsFriend"], 1)
        self.client.call.reset_mock()
        self.post("search", query="23")
        self.client.call.assert_called_once_with(CARD, {"CUID": 23})

    def test_invalid_self_empty_or_mismatched_profile_cannot_be_selected(self):
        for query in ("", "  ", None, "1", "0", "9" * 22):
            with self.subTest(query=query), self.assertRaises(appcore.ApiError):
                self.post("search", query=query)
        self.client.call.assert_not_called()
        self.cards[26] = card(26)
        self.cards[27] = self.cards[21]
        for query in ("25", "26", "27"):
            with self.subTest(query=query), self.assertRaises(appcore.ApiError):
                self.post("search", query=query)
        self.assertFalse(self.acc.support_lookups)
        with self.assertRaises(GameError):
            tasks._build_support(self.cards[26])

    def test_failed_friend_list_does_not_turn_a_friend_into_a_guest(self):
        self.client.call.side_effect = GameError("名单加载失败")
        with self.assertRaisesRegex(appcore.ApiError, "名单加载失败"):
            self.post("search", query="22")
        self.client.call.assert_called_once_with(FRIENDS, {"Type": "FriendList"})
        self.assertIsNone(self.acc.support_directory)
        self.client.call.side_effect = self.game
        self.assertTrue(self.post("search", query="22")["support"]["isFriend"])

    def test_malformed_friend_list_keeps_existing_live_and_saved_relationships(self):
        self.post("search", query="22")
        self.post("favorite", cuid="22")
        self.acc.state_revision += 1
        for response in ({"Error": "offline", "Utc": "0"}, {"FriendInfos": None}, {"FriendInfos": [{}]}):
            with self.subTest(response=response):
                self.client.call.side_effect = [response]
                with self.assertRaises(appcore.ApiError):
                    self.get("support/friends")
                self.assertEqual(self.battle(22)["IsFriend"], 1)
                self.assertEqual(config.load_support_favs("alpha")["22"]["IsFriend"], 1)


if __name__ == "__main__":
    unittest.main()
