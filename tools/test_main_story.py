"""Offline tests for the main story runner and account routes."""

from threading import Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend import appcore, main_story, server
from backend.game_client import GameError
from tests.test_equipment_sale import RULE, weapon
from tools.test_activity_progress import client_fixture


class MainStoryTests(unittest.TestCase):
    def setUp(self):
        self.client = client_fixture()
        self.client.call = Mock(side_effect=AssertionError("Unexpected game request"))
        self.cancel = Event()
        self.battle = self.enterContext(patch.object(main_story, "run_single_team_battle"))
        self.enterContext(patch.object(main_story.config, "get_request_delay_config", return_value={"enabled": False}))

    def clear(self, sid):
        self.client.apply_scene_reward({"SceneData": {"StaticID": sid, "Stars": [1, 0, 0], "PassCount": 0}})

    def before_room(self):
        for sid in main_story.catalog():
            if sid == "1_6_4":
                break
            self.clear(sid)

    def run_story(self, **kw):
        return main_story.run(self.client, "T", cancel_event=self.cancel, **kw)

    def test_main_story_uses_saved_support_even_if_refresh_updates_cache_before_battle(self):
        saved = {"version": "saved"}
        fresh = {"version": "fresh"}
        cache = {}

        class RefreshOnLock:
            def __enter__(self):
                cache["42"] = fresh

            def __exit__(self, *_):
                pass

        account = SimpleNamespace(email="main-story-support-fixture", client=self.client,
                                  support_cache=cache, lock=RefreshOnLock())
        def run_first_stage(*args, stage_turn, **kwargs):
            with stage_turn():
                return {"ok": True}

        with (
            patch.object(appcore, "_require", return_value=account),
            patch.object(appcore, "_status_snapshot", return_value={}),
            patch.object(appcore.config, "load_support_favs", return_value={"42": saved}),
            patch.object(main_story, "run", side_effect=run_first_stage) as run,
        ):
            appcore.main_story_run(account.email, "T", "42")
            self.assertIs(run.call_args.args[2], saved)
            appcore.main_story_run(account.email, "T", "42")
            self.assertIs(run.call_args.args[2], fresh)

    def test_rewards_claim_chapter_tasks_before_newly_unlocked_completion(self):
        def quest(sid, *, finished=True, rewarded=False):
            return {"StaticID": sid, "IsFinish": finished, "IsRewarded": rewarded}

        self.client.account_state["QuestContainer"] = {"Quests": [
            quest("1_2", finished=False), quest("1_2_3"), quest("ChapterStar1_2_3"),
            quest("EXChapterStar1_2_1"), quest("GetSceneStar1"), quest("FantasyStar1"),
            quest("1_2_7", rewarded=True), quest("1_3_2", finished=False),
        ]}
        expected = iter(["ChapterStar1_2_3", "EXChapterStar1_2_1", "1_2_3", "1_2"])

        def settle(route, payload):
            sid = next(expected)
            self.assertEqual(route, "QuestHandler.RewardQuest")
            self.assertEqual(payload, {"RewardQuestInfos": [{"ID": sid, "Index": 0}], "CommodityID": ""})
            result = {"Quests": [quest(sid, rewarded=True)]}
            if sid == "1_2_3":
                result["Quests"].append(quest("1_2"))
            if sid == "1_2":
                result["Drop"] = {"Items": [{"Artifact": {"StaticID": "artifact"}}]}
            return {"Results": [result]}

        self.client.call.side_effect = settle
        account = SimpleNamespace(email="main-story-rewards-fixture", lock=Lock(), client=self.client)
        with patch.object(appcore, "_require", return_value=account), patch.object(appcore, "_status_snapshot", return_value={}):
            result = server._route_api("POST", "/api/main-story/rewards", {"account": account.email}, {})
            self.assertTrue(result["ok"])
            self.assertEqual(result["claimedIds"], ["ChapterStar1_2_3", "EXChapterStar1_2_1", "1_2_3", "1_2"])
            self.assertIn("1件神器", result["detail"])
            self.assertTrue(appcore.main_story_rewards(account.email)["skipped"])
        self.assertEqual(self.client.call.call_count, 4)

    def test_rewards_stop_when_batch_is_partially_confirmed(self):
        self.client.account_state["QuestContainer"] = {"Quests": [
            {"StaticID": sid, "IsFinish": True, "IsRewarded": False}
            for sid in ("ChapterStar1_2_1", "ChapterStar1_2_2", "1_2_3")
        ]}
        self.client.call.side_effect = None
        self.client.call.return_value = {"Results": [{"Quests": [
            {"StaticID": "ChapterStar1_2_1", "IsRewarded": True},
        ]}]}
        result = main_story.claim_rewards(self.client)
        self.assertFalse(result["ok"])
        self.assertEqual(result["claimedIds"], ["ChapterStar1_2_1"])
        self.client.call.assert_called_once()

    def test_current_scene_uses_first_star_and_skips_side_routes(self):
        self.assertEqual(main_story.options(self.client)["stage"]["id"], "1_1_1")
        sent = []

        def finish(route, payload):
            self.assertEqual(route, "SceneHandler.FinishScene")
            sent.append(payload)
            sid = payload["BattleEndData"]["StartBattleInfo"]["SceneData"]["StaticID"]
            return {"SceneData": {"StaticID": sid, "Stars": [1, 0, 0], "PassCount": 0}}

        self.client.call.side_effect = finish
        emitted = []

        def on_clear(entry):
            emitted.append(entry)
            self.cancel.set()

        progress = Mock()
        result = self.run_story(on_clear=on_clear, on_progress=progress)
        self.assertEqual(result["completedScenes"], ["1_1_1"])
        self.assertEqual(len(emitted), 1)
        battle_end = sent[0]["BattleEndData"]
        self.assertEqual(battle_end["StartBattleInfo"]["CampData1"]["PositionRoleMap"]["0"]["StaticID"], "H017")
        self.assertEqual(battle_end["FinishWave"], len(main_story.catalog()["1_1_1"]["Waves"]) - 1)
        self.assertEqual(len(battle_end["Camp2DeadList"]), len(main_story.catalog()["1_1_1"]["Waves"][-1]["Ms"]))
        self.battle.assert_not_called()
        progress.assert_not_called()

        self.cancel.clear()
        for number in range(2, 11):
            self.clear(f"1_1_{number}")
        self.assertEqual(main_story.options(self.client)["stage"]["id"], "1_2_1")
        self.assertEqual(main_story.options(self.client, include_side=True)["stage"]["id"], "1_1_11")

        side_emitted = []

        def stop_after_side(entry):
            side_emitted.append(entry)
            self.cancel.set()

        side_result = self.run_story(include_side=True, on_clear=stop_after_side)
        self.assertEqual(side_result["completedScenes"], ["1_1_11"])
        self.assertEqual(len(side_emitted), 1)
        self.assertEqual(main_story.options(self.client, include_side=True)["stage"]["id"], "1_1_12")

    def test_room_battles_use_roster_and_advance_after_confirmed_rewards(self):
        self.before_room()
        self.client.account_state["Teams"]["Settings"].insert(0, {"ID": "empty"})
        self.assertEqual([team["id"] for team in main_story.options(self.client)["teams"]], ["T"])
        support = {"PlayerRoleData": {"RoleData": {"StaticID": "H176"}}}

        def settle(client, info, *, scene, label, cancel_event, on_progress):
            sid = info["SceneData"]["StaticID"]
            self.assertEqual(info["CampData1"]["PositionRoleMap"]["0"]["StaticID"], "H017")
            self.assertEqual(info["Support"], support)
            self.assertEqual(info["SceneData"]["Stars"], [0, 0, 0])
            self.assertEqual(scene, main_story.catalog()[sid])
            self.assertEqual(label, "主线")
            self.assertIs(cancel_event, self.cancel)
            on_progress({"sceneId": sid, "wave": 0, "allies": [], "enemies": []})
            self.clear(sid)
            return {"ok": True, "confirmed": True, "lines": ["通关成功"]}

        self.battle.side_effect = settle
        cleared = []
        progress = []

        def stop_after_rooms(entry):
            self.assertIsNone(progress[-1])
            cleared.append(entry)
            if len(cleared) == 2:
                self.cancel.set()

        with patch.object(main_story, "_build_support", return_value=support):
            result = self.run_story(support_entry={"fixture": True}, on_clear=stop_after_rooms, on_progress=progress.append)
        self.assertEqual(result["completedScenes"], ["1_6_4", "1_6_5"])
        self.assertEqual([snapshot and snapshot["sceneId"] for snapshot in progress], ["1_6_4", None, "1_6_5", None])
        self.assertEqual(progress[0]["stageName"], "第 1 部 · 6-4")
        self.assertEqual(main_story.options(self.client)["stage"]["id"], "1_6_6")
        self.client.call.assert_not_called()

    def test_room_requirement_uses_earned_stars(self):
        self.before_room()
        sid = "1_6_4"
        self.client.apply_scene_reward({"SceneData": {"StaticID": sid, "Stars": [0, 0, 0], "PassCount": 1}})
        self.assertTrue(main_story.options(self.client)["stage"]["serverBattle"])

        self.client.apply_scene_reward({"SceneData": {"StaticID": sid, "Stars": [0, 1, 0], "PassCount": 0}})
        stage = main_story.options(self.client)["stage"]
        self.assertEqual(stage["id"], sid)
        self.assertFalse(stage["serverBattle"])

        def settle(client, info, scene):
            self.assertEqual(info["SceneData"]["StaticID"], sid)
            self.clear(sid)
            return {"ok": True, "confirmed": True}

        with patch.object(main_story, "finish_once", side_effect=settle) as normal_battle:
            result = self.run_story(on_clear=lambda entry: self.cancel.set())
        self.assertEqual(result["completedScenes"], [sid])
        normal_battle.assert_called_once()
        self.battle.assert_not_called()
        self.assertEqual(main_story.options(self.client)["stage"]["id"], "1_6_5")

    def test_replays_incomplete_stages_once_before_advancing(self):
        self.before_room()
        for sid, stars in {"1_1_1": [1, 1, 1], "1_1_11": [1, 0, 0], "1_6_4": [1, 0, 0]}.items():
            self.client.apply_scene_reward({"SceneData": {"StaticID": sid, "Stars": stars}})
        account = SimpleNamespace(email="main-story-fixture", lock=Lock(), client=self.client, push_log=Mock())
        stages = []

        def settle(route, payload):
            self.assertEqual(route, "SceneHandler.FinishScene")
            record = payload["BattleEndData"]["StartBattleInfo"]["SceneData"]
            sid = record["StaticID"]
            stages.append(sid)
            self.assertEqual(appcore.main_story_options(account.email, replay_incomplete=True)["stage"]["id"], sid)
            if sid == "1_6_4":
                self.assertEqual(record["Stars"], [1, 0, 0])
            return {"SceneData": {"StaticID": sid, "Stars": [1, 0, 0] if sid == "1_1_2" else [1, 1, 1]}}

        def settle_room(client, info, **kwargs):
            sid = info["SceneData"]["StaticID"]
            self.assertEqual(sid, "1_6_5")
            stages.append(sid)
            self.clear(sid)
            appcore.main_story_cancel(account.email)
            return {"ok": True, "confirmed": True}

        self.client.call.side_effect = settle
        self.battle.side_effect = settle_room
        with patch.object(appcore, "_require", return_value=account), patch.object(appcore, "_status_snapshot", return_value={}):
            route = "/api/main-story/options"
            self.assertEqual(server._route_api("GET", route, {}, {"account": account.email})["stage"]["id"], "1_6_5")
            query = {"account": account.email, "replayIncomplete": "1"}
            self.assertEqual(server._route_api("GET", route, {}, query)["stage"]["id"], "1_1_2")
            body = {"account": account.email, "teamId": "T", "replayIncomplete": True}
            result = server._route_api("POST", "/api/main-story/run", body, {})

        self.assertEqual(stages, result["completedScenes"])
        self.assertEqual(stages.count("1_1_2"), 1)
        self.assertNotIn("1_1_1", stages)
        self.assertNotIn("1_1_11", stages)
        self.assertEqual(stages[-2:], ["1_6_4", "1_6_5"])
        self.battle.assert_called_once()
        self.assertIn("本次补打仍未达三星", account.push_log.call_args_list[0].args[0]["lines"])

    def test_locked_chapter_waits_for_gate_and_prerequisite(self):
        for sid in main_story.catalog():
            if not sid.startswith("1_"):
                break
            if sid != "1_10_10":
                self.clear(sid)
        settings = self.client.account_state["ActivityDBSettingContainer"]["SettingList"]
        self.assertEqual(main_story.options(self.client)["stage"]["id"], "1_10_10")
        self.clear("1_10_10")
        self.assertIsNone(main_story.options(self.client)["stage"])
        settings.append({"ActivityID": "Version_Chapter11", "IsIgnoreTime": True})
        self.assertEqual(main_story.options(self.client)["stage"]["id"], "2_1_1")

    def test_unconfirmed_room_keeps_progress_and_requires_sync_before_retry(self):
        self.before_room()

        def lose_connection(client, info, *, on_progress, **kwargs):
            on_progress({"sceneId": info["SceneData"]["StaticID"], "wave": 0, "allies": [], "enemies": []})
            client._activity_pending = (client.account_state, info["SceneData"]["StaticID"])
            raise GameError("战斗连接已断开")

        self.battle.side_effect = lose_connection
        progress = []
        self.assertEqual(self.run_story(on_progress=progress.append)["completedScenes"], [])
        self.assertEqual(len(progress), 2)
        self.assertIsNone(progress[-1])
        self.assertEqual(main_story.options(self.client)["stage"]["id"], "1_6_4")
        self.assertTrue(main_story.options(self.client)["pending"])
        self.assertFalse(self.run_story()["ok"])
        self.battle.assert_called_once()

    def test_unconfirmed_normal_result_does_not_submit_the_next_stage(self):
        self.client.call.return_value = {}
        self.client.call.side_effect = None
        result = self.run_story()
        self.assertFalse(result["ok"])
        self.assertEqual(result["completedScenes"], [])
        self.assertIn("结算未确认", result["detail"])
        self.assertEqual(self.client.call.call_count, 1)
        self.assertTrue(main_story.options(self.client)["pending"])
        self.battle.assert_not_called()

    def test_cancelled_or_insufficient_stamina_does_not_open_room(self):
        self.before_room()
        self.client.account_state["ItemContainer"]["Items"][0]["Count"] = 0
        self.assertIn("体力不足", self.run_story()["detail"])
        self.cancel.set()
        self.assertIn("已停止", self.run_story()["detail"])
        self.battle.assert_not_called()

    def test_auto_sale_applies_only_to_drops_from_the_enabled_run(self):
        account = SimpleNamespace(email="main-story-fixture", lock=Lock(), client=self.client)
        self.client.account_state["EquipmentContainer"] = {"Datas": [weapon("existing")]}
        sold = []

        def push_log(entry, _prefix):
            if entry["id"] == "main_story":
                appcore.main_story_cancel(account.email)

        account.push_log = push_log

        def request(route, payload):
            if route == "EquipmentHandler.SellEquips":
                sold.extend(payload["IDs"])
                response = {"CostItems": [{"Equipment": weapon(key)} for key in payload["IDs"]]}
                self.client.apply_scene_reward(response)
                return response
            self.assertEqual(route, "SceneHandler.FinishScene")
            sid = payload["BattleEndData"]["StartBattleInfo"]["SceneData"]["StaticID"]
            return {"SceneData": {"StaticID": sid, "Stars": [1, 0, 0]},
                    "Drop": {"Items": [{"Equipment": weapon(sid)}, {"Equipment": weapon(f"{sid}-locked", IsLock=True)}]}}

        self.client.call.side_effect = request
        body = {"account": account.email, "teamId": "T"}
        with patch.object(appcore, "_require", return_value=account), patch.object(appcore, "_status_snapshot", return_value={}):
            server._route_api("POST", "/api/main-story/run", body, {})
            self.assertEqual(sold, [])
            result = server._route_api("POST", "/api/main-story/run", {**body, "saleRule": RULE}, {})

        self.assertEqual(sold, result["completedScenes"])
        self.assertEqual(sold, ["1_1_2"])
        inventory = self.client.account_state["EquipmentContainer"]["Datas"]
        self.assertEqual({entry["_id"]["$oid"] for entry in inventory}, {"existing", "1_1_1", "1_1_1-locked", "1_1_2-locked"})

    def test_same_account_run_is_rejected_and_cancel_targets_active_session(self):
        account = SimpleNamespace(email="main-story-fixture", lock=Lock(), client=self.client, push_log=Mock())

        def active_run(client, team_id, entry, *, include_side, replay_incomplete, cancel_event, on_clear, on_progress, on_stage, stage_turn):
            self.assertFalse(include_side)
            self.assertFalse(replay_incomplete)
            stage = {"id": "1_6_4", "name": "第 1 部 · 6-4", "serverBattle": True, "replay": False}
            on_stage(stage)
            on_progress({"sceneId": "1_6_4", "wave": 0, "stageName": "第 1 部 · 6-4",
                         "allies": [{"id": "1-0-0", "staticId": "H017", "hpPercent": 65}], "enemies": []})
            live = appcore._main_story_snapshot(account.email)
            self.assertTrue(live["running"])
            self.assertEqual(live["stage"], stage)
            ally = live["battle"]["allies"][0]
            self.assertEqual(ally["hpPercent"], 65)
            self.assertIn("avatar", ally)
            self.assertEqual(appcore._main_story_snapshot("other"), {"running": False, "battle": None, "stage": None})
            on_progress(None)
            self.assertEqual(appcore._main_story_snapshot(account.email), {"running": True, "battle": None, "stage": stage})
            with self.assertRaises(appcore.ApiError):
                appcore.main_story_run(account.email, team_id)
            self.assertTrue(appcore.main_story_cancel(account.email)["running"])
            self.assertTrue(cancel_event.is_set())
            return {"ok": False}

        with (
            patch.object(appcore, "_require", return_value=account),
            patch.object(appcore, "_status_snapshot", return_value={}),
            patch.object(main_story, "run", side_effect=active_run),
        ):
            self.assertFalse(appcore.main_story_run(account.email, "T")["ok"])
            self.assertFalse(appcore.main_story_cancel(account.email)["running"])
            self.assertEqual(appcore._main_story_snapshot(account.email), {"running": False, "battle": None, "stage": None})
