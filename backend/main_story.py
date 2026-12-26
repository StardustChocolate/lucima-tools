"""Main story discovery and server-confirmed room battles."""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
import re

import httpx

from . import config, game_clock, runtime_data as resources
from .abyss_battle import run_single_team_battle
from .abyss_state import metadata
from .activity_progress import cleared, finish_once, records, single_team_start_info
from .game_client import GameError, GameMessage
from .logutil import failure_message, network_error_message
from .game_data import activity_open, enabled
from .task_state import task_step, WaitCancelled
from .tasks import _build_support, _daily_quest_list, _format_drop_items, _localized_text, _merge_daily_quests, list_teams


COMPLETE = "主线关卡已全部通关"
CHAPTER_STARS = re.compile(r"(?:EX)?ChapterStar([1-9]\d*_\d+)_[1-9]\d*")
CHAPTER_QUEST = re.compile(r"([1-9]\d*_\d+)(_[1-9]\d*)?")


@resources.pinned
def claim_rewards(client) -> dict:
    claimed = []
    drops = []

    def finish(error=""):
        detail = f"已领取 {len(claimed)} 项主线奖励" if claimed else "暂无可领取的主线奖励"
        artifacts = sum(bool(row.get("Artifact")) for row in drops)
        labels = [f"{artifacts}件神器"] if artifacts else []
        rewards = _format_drop_items(drops, prefix="", extra_labels=labels)
        if rewards:
            detail += f"，获得 {rewards['detail']}"
        if error:
            detail = f"{detail}，{error}" if claimed else error
        return {"ok": not error, "skipped": not error and not claimed, "detail": detail, "claimedIds": claimed}

    # The client claims chapter stars, then stage tasks, then chapter completion.
    for phase in ("stars", "tasks", "completion"):
        batches = {}
        for row in _daily_quest_list(client.account_state or {}):
            if not isinstance(row, dict) or row.get("IsFinish") is not True or row.get("IsRewarded") is not False:
                continue
            sid = row.get("StaticID")
            if not isinstance(sid, str):
                continue
            if phase == "stars":
                match = CHAPTER_STARS.fullmatch(sid)
                if match:
                    # Normal and EX chapter stars are separate batches.
                    chapter = (sid.startswith("EX"), match[1])
                    batches.setdefault(chapter, []).append(sid)
            else:
                match = CHAPTER_QUEST.fullmatch(sid)
                if match and bool(match[2]) == (phase == "tasks"):
                    batches.setdefault(match[1], []).append(sid)

        for batch in batches.values():
            ids = dict.fromkeys(batch)
            try:
                response = client.call("QuestHandler.RewardQuest", client._auth_data({
                    "RewardQuestInfos": [{"ID": sid, "Index": 0} for sid in ids], "CommodityID": "",
                }))
            except (GameMessage, GameError, httpx.HTTPError) as error:
                return finish(failure_message("主线奖励领取失败", error))
            results = response.get("Results") if isinstance(response, dict) else None
            if not isinstance(results, list):
                return finish("领奖结果未确认，请同步账号后再试")
            _merge_daily_quests(client, results)
            confirmed = set()
            for result in results:
                if not isinstance(result, dict):
                    continue
                for row in result.get("Quests") or []:
                    if isinstance(row, dict) and row.get("StaticID") in ids and row.get("IsRewarded") is True:
                        confirmed.add(row["StaticID"])
                drops.extend((result.get("Drop") or {}).get("Items") or [])
            claimed.extend(sid for sid in ids if sid in confirmed)
            if len(confirmed) != len(ids):
                return finish("部分领奖结果未确认，请同步账号后再试")
    return finish()


@resources.cached
def catalog() -> dict:
    battle = metadata()
    scenes = battle["tables"].get("MainStory")
    if not scenes:
        bundled = resources.read_json("assets/main_story.json", {})
        if battle.get("table_sha256", {}).get("Scene") in bundled.get("sceneHashes", []):
            scenes = bundled.get("scenes")
    if not scenes:
        raise GameError("缺少主线关卡资料，请更新资源")
    return dict(sorted(scenes.items(), key=lambda item: tuple(map(int, item[0].split("_")))))


def _three_stars(record: dict) -> bool:
    return (record.get("Stars") or []).count(1) >= 3


def current_stage(state: dict, now: float, include_side: bool = False, *, replay_incomplete: bool = False,
                  replayed: set[str] | None = None) -> tuple[dict | None, str]:
    tables = metadata()["tables"]
    saved = records(state)
    scenes = {sid: scene for sid, scene in catalog().items() if include_side or not scene.get("sideStory")}
    next_uncleared = None
    for sid, scene in scenes.items():
        record = saved.get(sid) or {}
        is_cleared = cleared(record)
        replay = replay_incomplete and is_cleared and sid not in (replayed or ()) and not _three_stars(record)
        if not replay and (is_cleared or next_uncleared is not None):
            continue
        if not all(activity_open(gate, state, now=now, tables=tables) for gate in scene["ActivityIDs"]):
            continue
        if scene.get("PreScene") and not cleared(saved.get(scene["PreScene"])):
            continue
        part, chapter, stage = sid.split("_")
        number = _localized_text(scene.get("SceneNum", "")) or f"{chapter}-{stage}"
        has_pass = 1 in (record.get("Stars") or [])
        selected = {"id": sid, "name": f"第 {part} 部 · {number}",
                    "serverBattle": enabled(scene.get("ServerBattle")) and not has_pass, "replay": replay}
        if replay or not replay_incomplete:
            return selected, ""
        next_uncleared = selected
    if next_uncleared is not None:
        return next_uncleared, ""
    if all(cleared(saved.get(sid)) for sid in scenes):
        return None, COMPLETE
    return None, "当前没有已解锁的主线关卡"


def options(client, include_side: bool = False, *, replay_incomplete: bool = False,
            replayed: set[str] | None = None, active_scene=None) -> dict:
    state = client.account_state or {}
    stage, detail = current_stage(state, game_clock.now_ms(client) / 1000, include_side,
                                  replay_incomplete=replay_incomplete, replayed=replayed)
    teams = {str(team.get("ID")) for team in state.get("Teams", {}).get("Settings", [])
             if (team.get("TeamSetting") or {}).get("RolePosMap")}
    pending_battle = getattr(client, "_activity_pending", None)
    # 仅选项预览可忽略仍在进行的活动战斗。真正进入主线时在锁内重新检查结算。
    pending = bool(pending_battle and pending_battle[0] is state and pending_battle[1] != active_scene)
    if pending:
        detail = "上次战斗结算待确认，请先同步账号进度"
    return {"stage": stage, "detail": detail, "teams": [team for team in list_teams(client) if team["id"] in teams],
            "pending": pending}


@resources.pinned
def run(client, team_id: str, support_entry=None, *, include_side: bool = False, replay_incomplete: bool = False,
        cancel_event, on_clear=None, on_progress=None, on_stage=None, stage_turn=nullcontext) -> dict:
    support = _build_support(support_entry) if support_entry else None
    completed = []
    replayed = set()
    lines = []

    def result(detail, ok=False):
        return {"ok": ok, "detail": detail, "completedScenes": completed, "lines": lines}

    tables = metadata()["tables"]

    def run_one():
        nonlocal replay_incomplete
        state = client.account_state
        current = options(client, include_side, replay_incomplete=replay_incomplete, replayed=replayed)
        stage = current["stage"]
        if current["pending"] or not stage:
            return result(current["detail"], ok=current["detail"] == COMPLETE)
        if not any(team["id"] == team_id for team in current["teams"]):
            raise GameError("所选队伍不存在或没有配置角色，请检查队伍设置")
        sid = stage["id"]
        replay = stage["replay"]
        replay_incomplete = replay
        if on_stage:
            on_stage(stage)
        scene = catalog()[sid]
        energy = next((item for item in state.get("ItemContainer", {}).get("Items", []) if item.get("StaticID") == "3"), None)
        if energy is not None and int(energy.get("Count") or 0) < int(scene.get("Energy") or 0):
            return result("体力不足，自动推关已停止")
        if scene.get("EnterCost"):
            raise GameError("当前关卡有额外入场消耗，请在游戏客户端完成")
        waves = scene.get("Waves") or []
        if not waves or any(not wave.get("Ms") for wave in waves) or any(
                member.get("M") not in tables["Role"]
                for wave in [*waves, scene.get("MyCampTeam") or {}] for member in wave.get("Ms", [])):
            raise GameError(f"{stage['name']}的战斗配置不完整，请更新资源")
        record = deepcopy(records(state).get(sid) or {"StaticID": sid, "Stars": [0, 0, 0], "PassCount": 0})
        info = single_team_start_info(state, record, scene, team_id, support)
        room_battle = stage["serverBattle"]
        task_step("准备战斗" if room_battle else "等待结算", stage=stage["name"])
        progress = None
        if room_battle and on_progress is not None:
            progress = lambda battle: on_progress({**battle, "stageName": stage["name"]})
        try:
            outcome = (run_single_team_battle(client, info, scene=scene, label="主线", cancel_event=cancel_event,
                                              on_progress=progress)
                       if room_battle else finish_once(client, info, scene))
        except Exception as error:
            pending = getattr(client, "_activity_pending", None)
            suffix = "，请先同步账号进度" if pending and pending[0] is state else ""
            detail = network_error_message(error, "推关中断") or str(error)
            return result(f"{stage['name']} · {detail}{suffix}")
        finally:
            if progress is not None:
                on_progress(None)
        if not outcome.get("confirmed"):
            return result(f"{stage['name']} · 结算未确认，请先同步账号进度")
        if not outcome.get("ok"):
            client._activity_pending = None
            return result(f"{stage['name']} · {outcome['detail']}")
        updated = records(state).get(sid) or {}
        if not cleared(updated):
            return result(f"{stage['name']} · 账号进度尚未更新，请先同步账号进度")
        client._activity_pending = None
        completed.append(sid)
        drops = outcome.get("lines") or ["通关成功"]
        if replay:
            replayed.add(sid)
            if not _three_stars(updated):
                drops = ["本次补打仍未达三星", *drops]
        if on_clear:
            action = "补打 · " if replay else ""
            on_clear({"id": "main_story", "name": f"主线关卡 · {action}{stage['name']}", "ok": True, "lines": drops})
        else:
            lines.extend(drops)

    while not cancel_event.is_set():
        try:
            with stage_turn():
                outcome = run_one()
        except WaitCancelled as error:
            return result(str(error))
        if outcome is not None:
            return outcome
        if cancel_event.wait(config.request_delay_seconds()):
            break
    return result("自动推关已停止")
