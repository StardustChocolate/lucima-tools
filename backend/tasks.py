"""日常任务定义。

每个任务是一个函数 (client) -> 结果dict，并在 TASKS 里注册元信息。
新抓到的 route 只要在这里加一个函数即可扩展。
"""
from __future__ import annotations

from . import runtime_data as resources, game_clock, game_data
from .task_state import task_step, WaitCancelled

import inspect
import json
import math
import os
import random
import re
import time
import uuid
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Callable

from .game_client import DuplicateLoginError, GameClient, GameError, GameMessage, TaskDeferred
from .logutil import failure_message, network_error_message
from .secret_shop import Pending, ShopGuard, gold_balance, gold_price, slot_key
from .voting import status as voting_status, task as task_activity_vote
from .anniversary import status as anniversary_status, task as task_anniversary
from .chip_craft import task as task_chip_craft
from .activity_store import status as activity_store_status, task as task_activity_store


class UnknownEquipmentError(Exception):
    """装备的 StaticID 未收录在图鉴映射(backend/equip_ref.json)里。

    不允许用数值区间猜测等级/品质兜底——数据不全就该暴露问题、中止当前档位处理，
    而不是给出可能错的判定（错把非85传说当85去手选，或漏掉真正的85）。
    """

    def __init__(self, static_id: str):
        self.static_id = static_id
        super().__init__(f"未知装备 StaticID={static_id}，图鉴数据未收录，无法判定等级")

# 表示"已经做过/无需再做"的明文消息(视为成功)
_DONE_HINTS = ("Finish", "Already", "Received", "Repeat", "Done", "已", "重复")

# 运行资源内的官方中文本地化表。完整表由 tools/sync_assets.py 从 assets_full 同步，
# 旧的精简映射文件仍作为离线/旧安装包的兜底。
_LOCALIZATION = None
_ITEM_NAMES = None


def _localization() -> dict:
    """Read official CHS from the task's pinned game-data snapshot."""
    return _LOCALIZATION if _LOCALIZATION is not None else resources.read_json("assets/localization/loc_CHS_FINAL.json", {})


def _localized_text(key: str) -> str | None:
    value = _localization().get(key)
    if not isinstance(value, str):
        return None
    # 本地化表中少数名称带富文本标签；下拉框和日志只需要纯文本。
    value = re.sub(r"<[^>]*>", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value or None


def _item_names() -> dict:
    if _ITEM_NAMES is not None:
        return _ITEM_NAMES
    return _resource_item_names()


@resources.cached
def _resource_item_names() -> dict:
    result = dict(resources.read_json("backend/item_names.json", {}))
    prefix = "T_Item_Name_"
    for key, value in _localization().items():
        if key.startswith(prefix) and isinstance(value, str):
            sid = key[len(prefix):]
            text = _localized_text(key)
            if sid and text:
                result[sid] = text
    return result


def item_name(sid) -> str:
    return _item_names().get(str(sid), f"道具#{sid}")


def _fmt_items(counter: dict) -> str:
    """把 {StaticID: 总数} 拼成 '550体力、100金币' 这种可读串。"""
    if not counter:
        return "无产出"
    return "、".join(f"{cnt}{item_name(sid)}" for sid, cnt in counter.items())


def _collect_drop(mail: dict, counter: dict):
    """把一封邮件的 DropResult.Items 累加进 counter。"""
    for it in (mail.get("DropResult", {}) or {}).get("Items", []):
        item = it.get("Item", {}) or {}
        sid = item.get("StaticID")
        cnt = item.get("Count", 0)
        if sid is not None:
            counter[sid] = counter.get(sid, 0) + cnt


def _is_done_msg(msg: str) -> bool:
    return any(h.lower() in msg.lower() for h in _DONE_HINTS)


def _oid(v):
    return v.get("$oid") if isinstance(v, dict) else v


def _date_str(v):
    """把 {$date: ms} 转成游戏用的非补零字符串 '2024/2/1 10:52:49'。

    用 epoch+timedelta 计算，兼容 .NET 最小时间戳(-62135596800000, 即 0001/1/1)——
    Windows 上 datetime.fromtimestamp 对负值会抛 OSError。
    """
    if isinstance(v, dict):
        ms = v.get("$date")
    else:
        ms = v
    if ms is None:
        return v
    dt = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)
    return f"{dt.year:04d}/{dt.month}/{dt.day} {dt.hour}:{dt.minute}:{dt.second}"


def month_signin_status(runtime: dict | None = None, now_ms: int | None = None) -> dict:
    """月历、月卡与活动签到只在每次成功登录后检查一次。"""
    runtime = runtime or {}
    checked = runtime.get("checkedRevision") == runtime.get("loginRevision", 1)
    if checked:
        return {"nextMs": runtime.get("stateRefreshAtMs"), "ready": False,
                "note": "本次登录已签到，等待下次登录或刷新"}
    return {"nextMs": None, "ready": True}


def task_month_signin(c: GameClient, params: dict | None = None,
                      runtime: dict | None = None) -> dict:
    """合并月历、月卡和活动签到，重试只补本次登录未完成的步骤。"""
    runtime = runtime if runtime is not None else {}
    if not month_signin_status(runtime)["ready"]:
        return {"ok": True, "skipped": True, "detail": "本次登录已处理每日签到"}
    revision = runtime.get("loginRevision", 1)
    details, errors, raw = [], [], {}

    # 各领取步骤分别记成功版本，重试只补未完成的步骤。
    if runtime.get("calendarCheckedRevision") != revision:
        previous = c.account_state.get("MonthSignInData") if isinstance(c.account_state, dict) else None
        previous_day = previous.get("NowDay") if isinstance(previous, dict) else None
        previous_time = _ms(previous.get("LastSignInTime")) if isinstance(previous, dict) else None
        if _signin_is_today(previous_time, game_clock.now_ms(c)):
            runtime["calendarCheckedRevision"] = revision
            raw["calendar"] = {"skipped": True, "NowDay": previous_day}
            details.append("今日已完成月历签到")
        else:
            try:
                res = c.call("MonthSignInHandler.SignIn", c._auth_data())
                if not isinstance(res, dict):
                    raise GameError("月历签到响应格式异常")
            except GameMessage as message:
                raw["calendar"] = message.msg
                if _is_done_msg(message.msg):
                    runtime["calendarCheckedRevision"] = revision
                    details.append("今日已完成月历签到")
                else:
                    errors.append(f"月历签到失败：{message.msg}")
            except TaskDeferred:
                raise
            except Exception as error:
                errors.append(failure_message("月历签到失败", error))
            else:
                game_clock.sync(c, res)
                runtime["calendarCheckedRevision"] = revision
                runtime["pendingMailRevision"] = revision
                raw["calendar"] = res
                if isinstance(c.account_state, dict):
                    calendar = c.account_state.setdefault("MonthSignInData", {})
                    if isinstance(calendar, dict):
                        calendar.update({key: res[key] for key in ("_id", "NowDay", "LastSignInTime")
                                         if key in res})
                day = f"（第 {res['NowDay']} 天）" if res.get("NowDay") is not None else ""
                unchanged = (previous_day is not None and previous_day == res.get("NowDay")
                             and previous_time is not None and previous_time == _ms(res.get("LastSignInTime")))
                details.append(f"今日已完成月历签到{day}，本次未新增签到记录" if unchanged
                               else f"月历签到成功{day}，奖励已发至邮箱")

    if runtime.get("statusCheckedRevision") != revision:
        try:
            res = c.call("ServerStatusHandler.Query", c._auth_data())
            if not isinstance(res, dict):
                raise GameError("账户每日奖励响应格式异常")
        except TaskDeferred:
            raise
        except Exception as error:
            errors.append(failure_message("月卡日奖励查询失败", error))
        else:
            game_clock.sync(c, res)
            runtime["statusCheckedRevision"] = revision
            raw["accountStatus"] = res
            if res.get("HasMail"):
                runtime["pendingMailRevision"] = revision
            # Event=None、无 Drop.Items 都是正常响应，仍完成本次登录检查。
            drop = res.get("Drop")
            items: dict = {}
            _collect_items(drop.get("Items") or [] if isinstance(drop, dict) else [], items)
            details.append(f"月卡日奖励已到账：{_fmt_items(items)}" if items
                           else "月卡日奖励已检查，本次无直接奖励")

    activity_result = _task_activity_signins(c, runtime)
    raw["activities"] = activity_result["raw"]
    if activity_result["detail"]:
        (details if activity_result["ok"] else errors).append(activity_result["detail"])

    # 月历和活动签到成功后都需要查邮件，多项成功合并成一次邮箱查询。
    if runtime.get("pendingMailRevision") == revision:
        try:
            mails = _query_mail(c)
        except TaskDeferred:
            raise
        except Exception as error:
            errors.append(failure_message("奖励邮件查询失败", error))
        else:
            runtime.pop("pendingMailRevision", None)
            raw["mail"] = {"count": len(mails)}

    complete = (runtime.get("calendarCheckedRevision") == revision
                and runtime.get("statusCheckedRevision") == revision
                and runtime.get("activityCheckedRevision") == revision
                and runtime.get("pendingMailRevision") != revision)
    if complete and not errors:
        runtime["checkedRevision"] = revision
    if errors:
        errors.append(f"{TASK_RETRY_MS // 60_000} 分钟后重试未完成步骤")
    return {"ok": complete and not errors, "retryable": bool(errors),
            "detail": "；".join(details + errors), "raw": raw}


DAILY_QUEST_IDS = (
    "DailyScore10",
    "DailyScore20",
    "DailyScore30",
    "DailyScore50",
    "DailyScore80",
    "DailyScore100",
)
DAILY_QUEST_THRESHOLDS = {
    static_id: int(static_id.removeprefix("DailyScore"))
    for static_id in DAILY_QUEST_IDS
}
WEEKLY_QUEST_IDS = (
    "WeekScore20",
    "WeekScore40",
    "WeekScore60",
    "WeekScore80",
    "WeekScore100",
    "WeekScore120",
)
ACHIEVEMENT_GROUPS = {
    "daily": ("每日成就", DAILY_QUEST_IDS),
    "weekly": ("每周成就", WEEKLY_QUEST_IDS),
}


def achievement_options(params: dict | None = None) -> dict[str, bool]:
    params = params if isinstance(params, dict) else {}
    return {"daily": bool(params.get("daily", True)),
            "weekly": bool(params.get("weekly", True))}


def _daily_quest_list(state: dict, *, create: bool = False) -> list[dict]:
    if not isinstance(state, dict):
        return []
    container = state.get("QuestContainer")
    if isinstance(container, dict) and isinstance(container.get("Quests"), list):
        return container["Quests"]
    if isinstance(state.get("Quests"), list):
        return state["Quests"]
    if create:
        container = state.setdefault("QuestContainer", {})
        if isinstance(container, dict):
            container["Quests"] = []
            return container["Quests"]
    return []


def daily_achievement_status(state: dict) -> dict:
    """Read daily-score progress from the cached QuestContainer without a request."""
    return _score_achievement_status(state, DAILY_QUEST_IDS)


def weekly_achievement_status(state: dict) -> dict:
    """Read weekly-score progress from the cached QuestContainer without a request."""
    return _score_achievement_status(state, WEEKLY_QUEST_IDS)


def _score_achievement_status(state: dict, quest_ids: tuple[str, ...]) -> dict:
    records = {
        quest.get("StaticID"): quest
        for quest in _daily_quest_list(state)
        if isinstance(quest, dict) and quest.get("StaticID") in quest_ids
    }
    score = max((int(quest.get("Count") or 0) for quest in records.values()), default=0)
    claimable = [
        static_id for static_id in quest_ids
        if (records.get(static_id) or {}).get("IsFinish")
        and not (records.get(static_id) or {}).get("IsRewarded")
    ]
    claimed = [
        static_id for static_id in quest_ids
        if (records.get(static_id) or {}).get("IsRewarded")
    ]
    return {
        "available": bool(records),
        "score": score,
        "claimableIds": claimable,
        "claimedIds": claimed,
        "records": records,
    }


def _merge_daily_quests(c: GameClient, results: list[dict]) -> None:
    """Merge RewardQuest quest states into the cached QuestContainer."""
    state = c.account_state
    if not isinstance(state, dict):
        return
    quests = _daily_quest_list(state, create=True)
    by_id = {
        quest.get("StaticID"): quest
        for quest in quests
        if isinstance(quest, dict) and quest.get("StaticID")
    }
    for result in results:
        if not isinstance(result, dict):
            continue
        for quest in (result.get("Quests") or []):
            if not isinstance(quest, dict):
                continue
            static_id = quest.get("StaticID")
            if not static_id:
                continue
            current = by_id.get(static_id)
            if current is None:
                quests.append(dict(quest))
                by_id[static_id] = quests[-1]
            else:
                current.update(quest)


def task_daily_achievement(c: GameClient, params: dict | None = None) -> dict:
    """Claim only the selected daily/weekly score rewards, using cached progress."""
    options = achievement_options(params)
    results = [
        _claim_score_rewards(c, label, quest_ids)
        for period, (label, quest_ids) in ACHIEVEMENT_GROUPS.items()
        if options[period]
    ]
    if not results:
        return {"ok": True, "skipped": True, "detail": "未勾选每日或每周成就，跳过领取"}
    if len(results) == 1:
        return results[0]
    return {
        "ok": all(result["ok"] for result in results),
        "skipped": all(result.get("skipped") for result in results),
        "detail": "；".join(result["detail"] for result in results),
        "raw": [result["raw"] for result in results if "raw" in result],
    }


def _claim_score_rewards(client: GameClient, label: str, quest_ids: tuple[str, ...], *,
                         score_label: str = "积分") -> dict:
    status = _score_achievement_status(client.account_state or {}, quest_ids)
    if not status["available"]:
        return {"ok": True, "skipped": True,
                "detail": f"账号快照中没有{label}进度，跳过领取"}
    claimable = status["claimableIds"]
    if not claimable:
        return {
            "ok": True,
            "skipped": True,
            "detail": f"{label}{score_label} {status['score']}，暂无可领取阶段",
        }

    payload = client._auth_data({
        "RewardQuestInfos": [
            {"ID": static_id, "Index": 0}
            for static_id in claimable
        ],
        "CommodityID": "",
    })
    try:
        response = client.call("QuestHandler.RewardQuest", payload)
    except GameMessage as message:
        done = _is_done_msg(message.msg)
        return {
            "ok": done,
            "detail": (f"{label}奖励已领取或暂无可领取奖励"
                       if done else f"{label}领取失败：{message.msg}"),
            "raw": message.msg,
        }

    results = response.get("Results") or []
    _merge_daily_quests(client, results)
    claimed_ids = []
    items: dict = {}
    for result in results:
        if not isinstance(result, dict):
            continue
        for quest in (result.get("Quests") or []):
            if not isinstance(quest, dict):
                continue
            static_id = quest.get("StaticID")
            if (static_id in claimable and quest.get("IsRewarded")
                    and static_id not in claimed_ids):
                claimed_ids.append(static_id)
        _collect_items((result.get("Drop") or {}).get("Items"), items)

    if not claimed_ids:
        return {"ok": False,
                "detail": f"{label}领奖响应未确认任何阶段已领取", "raw": response}
    return {
        "ok": True,
        "detail": f"{label}{score_label} {status['score']}，已领取 {len(claimed_ids)} 项奖励：{_fmt_items(items)}",
        "raw": response,
    }


_ACTIVITY_SIGNIN_DATES = ("CreateTime", "LastLoginTime", "LastSignInTime", "LastContinuousSignInTime")
_ACTIVITY_SIGNIN_DAYS = 7  # catalog 115657 的全部 65 种签到均为 7 天。


def _signin_is_today(value, now_ms: int) -> bool:
    stamp = _ms(value)
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
        return False
    # 记录与服务器 Utc 使用同一 UTC 日期，北京时间 08:00 换日。
    return stamp // 86_400_000 == now_ms // 86_400_000


def _signin_timestamp(value) -> int | float:
    stamp = _ms(value)
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
        raise GameError("活动签到时间字段异常")
    return stamp


def _task_activity_signins(c: GameClient, runtime: dict) -> dict:
    """登录后跳过已签满七天或当天已签的活动，其余按快照提交。"""
    revision = runtime.get("loginRevision", 1)
    if runtime.get("activityCheckedRevision") == revision:
        return {"ok": True, "detail": "", "raw": []}
    if runtime.get("activityLoginRevision") != revision:
        runtime["activityLoginRevision"] = revision
        runtime["activityCompleted"] = {}
    completed = runtime["activityCompleted"]
    state = c.account_state or {}
    container = state.get("WeekSignInDataContainer") or {}
    if not isinstance(container, dict):
        return {"ok": False, "detail": "活动签到：容器格式异常", "raw": []}
    records = container.get("WeekSignInDataList", [])
    if not isinstance(records, list):
        return {"ok": False, "detail": "活动签到：列表格式异常", "raw": []}
    results, details, errors = [], [], []
    for index, record in enumerate(list(records)):
        try:
            if not isinstance(record, dict):
                raise GameError("活动签到记录格式异常")
            key = _oid(record.get("_id"))
            if not isinstance(key, str) or not key:
                raise GameError("活动签到记录缺少 ID")
            if completed.get(key) == revision:
                continue
            activity = record.get("ActivityID")
            if not isinstance(activity, str) or not activity.strip():
                raise GameError("活动签到记录缺少活动 ID")
            day = record.get("SignInDay")
            if type(day) is not int or day < 0:
                raise GameError("活动签到天数字段异常")
            if day >= _ACTIVITY_SIGNIN_DAYS:
                completed[key] = revision
                continue
            if _signin_is_today(record.get("LastSignInTime"), game_clock.now_ms(c)):
                completed[key] = revision
                continue
            data = {"_id": key, "SignInDay": day, "ActivityID": activity}
            for field in _ACTIVITY_SIGNIN_DATES:
                _signin_timestamp(record.get(field))
                data[field] = _date_str(record[field])
            try:
                response = c.call("WeekSignInHandler.SignIn", c._auth_data(data))
            except GameMessage as message:
                # 已有采集记录确认该精确消息表示奖励领完；其它错误仍重试。
                if message.msg.strip() != "Reward is Finish":
                    raise
                completed[key] = revision
                details.append("活动签到：奖励已全部领取")
                results.append({"activity": activity, "day": day,
                                "rewarded": False, "finished": True})
                continue
            if (not isinstance(response, dict) or response.get("ActivityID") != record["ActivityID"]
                    or _oid(response.get("_id")) != key or type(response.get("SignInDay")) is not int
                    or response["SignInDay"] < record["SignInDay"]):
                raise GameError("活动签到响应未确认对应记录")
            for field in _ACTIVITY_SIGNIN_DATES:
                _signin_timestamp(response.get(field))
            updated = {field: deepcopy(response[field])
                       for field in ("_id", "SignInDay", "ActivityID", *_ACTIVITY_SIGNIN_DATES)}
            records[index] = updated
            game_clock.sync(c, response)
            completed[key] = revision
            runtime["pendingMailRevision"] = revision
            advanced = response["SignInDay"] > record["SignInDay"]
            details.append(f"活动签到：第 {response['SignInDay']} 天奖励已发至邮箱" if advanced
                           else "活动签到：今日登录已记录，未新增签到奖励")
            results.append({"activity": record["ActivityID"], "day": response["SignInDay"],
                            "rewarded": advanced})
        except TaskDeferred:
            raise
        except Exception as error:
            errors.append(network_error_message(error, "活动签到失败") or f"活动签到：失败，{error}")
    if not errors:
        runtime["activityCheckedRevision"] = revision
    if not details and not errors:
        details.append("活动签到：已检查，暂无需处理的活动")
    return {"ok": not errors, "detail": "；".join(details + errors), "raw": results}


def _mail_id(m: dict):
    value = _oid(m.get("_id"))
    return value if isinstance(value, str) else None


def _mail_sent_ms(mail: dict):
    sent = _ms(mail.get("SentTime"))
    return sent if isinstance(sent, (int, float)) else 0


MEAL_TIMEZONE = timezone(timedelta(hours=8))
MEAL_BOUNDARY_GRACE_MS = game_clock.TASK_BOUNDARY_GRACE_MS
TASK_RETRY_MS = 5 * 60_000
MEAL_RETRY_MS = TASK_RETRY_MS


def _meal_window(now_ms: int) -> tuple[str, int, int]:
    """当前体力发放时段（东八区）；午夜至 08:00 仍属于前一天的夜间。"""
    current = datetime.fromtimestamp(now_ms / 1000, MEAL_TIMEZONE)
    start = current.replace(hour=8, minute=0, second=0, microsecond=0)
    if current.hour >= 20:
        start = start.replace(hour=20)
        meal_id = "Dinner"
    elif current.hour < 8:
        start = (start - timedelta(days=1)).replace(hour=20)
        meal_id = "Dinner"
    else:
        meal_id = "Lunch"
    start_ms = int(start.timestamp() * 1000)
    return meal_id, start_ms, start_ms + 12 * 3600_000


def _meal_sent_in_window(state: dict, start_ms: int, end_ms: int) -> bool:
    value = _ms((state.get("TimingMailData") or {}).get("LastSentMailTime"))
    return isinstance(value, (int, float)) and start_ms <= value < end_ms


def send_meal_status(state: dict, runtime: dict | None = None,
                     now_ms: int | None = None, *, local_now_ms: int | None = None) -> dict:
    """纯读取的餐食档期，供任务、调度、界面倒计时共用。

    上午跟随账号快照刷新；新登录、重新开启开关或手动刷新可立即检查当前餐次。
    夜间体力独立排在 20:00:05，不等下一次快照。查询失败只重试确认邮件。
    """
    runtime = runtime or {}
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    offset = 0 if local_now_ms is None else int(local_now_ms) - now_ms
    _meal_id, start_ms, end_ms = _meal_window(now_ms)
    confirming = runtime.get("pendingMailWindowMs") == start_ms
    delivered = (_meal_sent_in_window(state or {}, start_ms, end_ms)
                 or runtime.get("confirmedWindowMs") == start_ms)
    check_after = runtime.get("checkAfterMs", now_ms + offset) - offset
    fresh_check = _meal_window(int(check_after))[1] == start_ms

    current = datetime.fromtimestamp(now_ms / 1000, MEAL_TIMEZONE)
    morning = current.replace(hour=8, minute=10, second=0, microsecond=0)
    if current >= morning:
        morning += timedelta(days=1)
    refresh_ms = ((runtime["stateRefreshAtMs"] - offset) if runtime.get("stateRefreshAtMs")
                  else int(morning.timestamp() * 1000))
    dinner = current.replace(hour=20, minute=0, second=0, microsecond=0)
    dinner += timedelta(milliseconds=MEAL_BOUNDARY_GRACE_MS)
    if current >= dinner:
        dinner += timedelta(days=1)
    next_dinner_ms = int(dinner.timestamp() * 1000)

    retry_ms = ((runtime["nextRetryMs"] - offset if runtime.get("nextRetryMs") else 0)
                if runtime.get("retryWindowMs") == start_ms else 0)
    if confirming or (not delivered and (_meal_id == "Dinner" or fresh_check)):
        next_ms = max(start_ms + MEAL_BOUNDARY_GRACE_MS, retry_ms)
    else:
        # 当前时段已投递，或日间体力尚待今日快照。调度器会先刷新快照，再执行本任务。
        next_ms = min(refresh_ms, next_dinner_ms)
    return {"nextMs": next_ms + offset, "ready": now_ms >= next_ms,
            "confirming": confirming, "retrying": retry_ms > now_ms}


def _cached_mails(state: dict) -> dict:
    container = state.get("MailContainer") or {}
    return {mid: mail for mail in container.get("Mails") or []
            if isinstance(mail, dict) and (mid := _mail_id(mail))}


def _query_mail(c: GameClient, *, incremental: bool = False) -> list[dict]:
    """合并邮箱。自动收件用最新游标，手动和奖励确认保留较宽的查询窗口。"""
    state = c.account_state
    by_id = _cached_mails(state)
    recovery = getattr(c, "_mail_recovery_ids", set())
    choose = max if incremental and not recovery else min
    cursor = choose(by_id, key=lambda mid: (_mail_sent_ms(by_id[mid]), mid), default="")
    hint = getattr(c, "_mail_hint", None)
    response = c.call("MailHandler.QueryNewestMails", c._auth_data({"MailID": cursor}))
    if not isinstance(response, dict) or not (
        isinstance(response.get("Mails"), list) or (response.get("Mails") is None and "Utc" in response)
    ):
        raise GameError("邮箱查询响应异常")
    for mail in response.get("Mails") or []:
        if not isinstance(mail, dict) or not (mid := _mail_id(mail)):
            continue
        current = by_id.get(mid, {})
        by_id[mid] = {**current, **mail}
        if current.get("IsReceived"):
            by_id[mid]["IsReceived"] = True
        if isinstance(mail.get("IsReceived"), bool):
            recovery.discard(mid)
    mails = list(by_id.values())
    state["MailContainer"] = {**(state.get("MailContainer") or {}), "Mails": mails}
    c._mail_revision = getattr(c, "_mail_revision", 0) + 1
    c._mail_query_due_ms = int(time.time() * 1000) + random.randint(21 * 60_000, 30 * 60_000)
    if getattr(c, "_mail_hint", None) is hint:
        c._mail_hint = None
    callback = getattr(c, "mail_update_callback", None)
    if callable(callback):
        callback()
    return mails


def _meal_mail_matches(mail: dict, meal_id: str, start_ms: int, end_ms: int) -> bool:
    sent_ms = _ms(mail.get("SentTime"))
    if (mail.get("StaticID") != meal_id or not isinstance(sent_ms, (int, float))
            or not start_ms <= sent_ms < end_ms):
        return False
    items: dict = {}
    _collect_items((mail.get("DropResult") or {}).get("Items") or [], items)
    return items.get("3", 0) >= 50


def task_send_meal(c: GameClient, params: dict | None = None,
                   runtime: dict | None = None) -> dict:
    """投递当前餐次的 50 体力并查询邮件确认，不领取邮件，不处理月卡。"""
    runtime = runtime if runtime is not None else {}
    now_ms = game_clock.now_ms(c)
    status = send_meal_status(c.account_state or {}, runtime, now_ms,
                              local_now_ms=int(time.time() * 1000))
    if not status["ready"]:
        return {"ok": True, "skipped": True, "detail": "未到每日体力检查时间"}
    meal_id, start_ms, end_ms = _meal_window(now_ms)
    label = "日间" if meal_id == "Lunch" else "夜间"

    def retry(detail: str, raw=None) -> dict:
        runtime["nextRetryMs"] = int(time.time() * 1000) + MEAL_RETRY_MS
        runtime["retryWindowMs"] = start_ms
        return {"ok": False, "retryable": True,
                "detail": f"{detail}，{MEAL_RETRY_MS // 60_000} 分钟后重试", "raw": raw}

    if not status["confirming"]:
        try:
            response = c.call("TimingMealHandler.SentMeal", c._auth_data())
        except GameMessage as message:
            if not _is_done_msg(message.msg):
                return retry(f"{label}体力投递失败：{message.msg}", message.msg)
            response = {}
        except TaskDeferred:
            raise
        except Exception as error:
            return retry(failure_message(f"{label}体力投递失败", error))
        # 登录快照和接口响应的字段名不同，必须写回登录字段才可在下轮正确去重。
        timing = response.get("TimingMealData")
        if isinstance(timing, dict):
            c.account_state.setdefault("TimingMailData", {}).update(timing)
        if _meal_sent_in_window(c.account_state, start_ms, end_ms):
            runtime["pendingMailWindowMs"] = start_ms

    # 原客户端成功后无条件查邮件，HasMail=false 不能作为跳过依据。
    try:
        mails = _query_mail(c)
    except TaskDeferred:
        raise
    except Exception as error:
        return retry(failure_message(f"{label}体力邮件查询失败", error))
    match = next((mail for mail in mails
                  if _meal_mail_matches(mail, meal_id, start_ms, end_ms)), None)
    if match is None:
        return retry(f"尚未查询到{label}的 50 体力邮件")
    runtime["confirmedWindowMs"] = start_ms
    for field in ("pendingMailWindowMs", "nextRetryMs", "retryWindowMs"):
        runtime.pop(field, None)
    return {"ok": True, "detail": f"{label} 50 体力已发放至邮箱",
            "raw": {"meal": meal_id, "mailId": _mail_id(match)}}


def mail_claim_options(params: dict | None = None) -> dict:
    params = params if isinstance(params, dict) else {}
    try:
        hours = int(params.get("expiryHours", 8))
    except (TypeError, ValueError, OverflowError):
        hours = 8
    return {"reserveStamina": params.get("reserveStamina") is True,
            "expiryHours": max(1, min(999, hours))}


def mailbox_snapshot(c: GameClient) -> dict:
    """Display unreceived mail still within its validity period."""
    revision = getattr(c, "_mail_revision", 0)
    now = game_clock.now_ms(c)
    local_now = int(time.time() * 1000)
    message_keys = game_data.mail_message_keys()
    rows = []
    for mid, mail in _cached_mails(c.account_state or {}).items():
        if mail.get("IsReceived"):
            continue
        expiry = _ms(mail.get("ExpiryTime"))
        if isinstance(expiry, (int, float)) and math.isfinite(expiry):
            if expiry <= now:
                continue
        else:
            expiry = None
        sid = str(mail.get("StaticID") or "")
        message = _localized_text(message_keys.get(sid, f"T_Mail_Message_{sid}"))
        if message:
            args = mail.get("MessageArgs") or []
            for index, arg in enumerate(args):
                message = message.replace("{" + str(index) + "}", str(arg))
        else:
            message = sid or "邮件"
        items = {}
        _collect_drop(mail, items)
        rows.append({
            "id": mid, "message": message,
            "sentMs": _mail_sent_ms(mail),
            "expiryMs": int(expiry + local_now - now) if expiry is not None else None,
            "items": [{"id": str(item), "name": item_name(item), "count": count}
                      for item, count in items.items()],
        })
    rows.sort(key=lambda row: (-row["sentMs"], row["id"]))
    return {"revision": revision, "mails": rows}


def _claimable_mails(c: GameClient, now_ms: int, params: dict | None = None) -> tuple[dict, int, int, int | None]:
    recovery = getattr(c, "_mail_recovery_ids", set())
    options = mail_claim_options(params)
    valid, expired = {}, 0
    reserved, next_claim = 0, None
    for mid, m in _cached_mails(c.account_state or {}).items():
        if m.get("IsReceived"):
            continue
        exp = _ms(m.get("ExpiryTime"))
        if isinstance(exp, (int, float)) and math.isfinite(exp) and exp <= now_ms:
            expired += 1
            continue
        if mid in recovery:
            continue
        if options["reserveStamina"]:
            items = (m.get("DropResult") or {}).get("Items") or []
            contains_stamina = any(
                str((row.get("Item") or {}).get("StaticID")) == "3"
                for row in items if isinstance(row, dict)
            )
            if contains_stamina:
                if not isinstance(exp, (int, float)) or not math.isfinite(exp):
                    reserved += 1
                    continue
                claim_at = int(exp) - options["expiryHours"] * 3600_000
                if claim_at > now_ms:
                    reserved += 1
                    next_claim = claim_at if next_claim is None else min(next_claim, claim_at)
                    continue
        if m.get("ExpiryTime") is not None and (
                not isinstance(exp, (int, float)) or not math.isfinite(exp)):
            continue
        valid[mid] = m
    return valid, expired, reserved, next_claim


def _claim_cached_mails(c: GameClient, params: dict | None = None, *, mail_id: str | None = None) -> dict:
    valid, expired, _reserved, _next_claim = _claimable_mails(c, game_clock.now_ms(c), params)
    if mail_id is not None:
        if mail_id not in valid:
            return {"ok": True, "skipped": True, "detail": "该邮件已领取、已过期或不可领取"}
        valid = {mail_id: valid[mail_id]}
        expired = 0
    if not valid:
        tail = f"（{expired} 封已过期跳过）" if expired else ""
        return {"ok": True, "skipped": True, "detail": f"没有可领取的邮件{tail}", "raw": {"expired": expired}}

    def require_sync(ids):
        c._mail_recovery_ids = getattr(c, "_mail_recovery_ids", set()) | set(ids)
        c._mail_query_due_ms = 0
        callback = getattr(c, "mail_update_callback", None)
        if callable(callback):
            callback()

    try:
        res = c.call("MailHandler.ReceivedMails", c._auth_data({"MailIDList": list(valid)}))
    except TaskDeferred:
        raise
    except GameMessage as msg:
        require_sync(valid)
        return {"ok": False, "detail": f"领取失败：{msg.msg}", "raw": msg.msg}
    except Exception as error:
        require_sync(valid)
        return {"ok": False, "detail": failure_message("邮件领取未确认", error) + "，将先同步邮箱"}

    got = res.get("Results") if isinstance(res, dict) else None
    confirmed = {}
    counter: dict = {}
    for result in got if isinstance(got, list) else []:
        mail = result.get("Mail") if isinstance(result, dict) else None
        if not isinstance(mail, dict) or mail.get("IsReceived") is not True:
            continue
        mid = _mail_id(mail)
        if mid not in valid or mid in confirmed:
            continue
        valid[mid].update(mail)
        confirmed[mid] = result
        _collect_drop(valid[mid], counter)
    if confirmed:
        c._mail_revision = getattr(c, "_mail_revision", 0) + 1
    missing = valid.keys() - confirmed.keys()
    if missing:
        require_sync(missing)
    lines = [f"领取了 {_fmt_items(counter)}"] if counter else []
    summary = f"共领取 {len(confirmed)} 封邮件"
    if expired:
        summary += f"，跳过 {expired} 封已过期"
    if missing:
        summary += f"，另有 {len(missing)} 封领取未确认，将先同步邮箱"
    lines.append(summary)
    return {"ok": not missing, "detail": summary, "lines": lines, "raw": list(confirmed.values())}


def task_claim_mail(c: GameClient, params: dict | None = None) -> dict:
    """单封仅领取当前邮箱中指定的邮件。一键领取先补齐登录快照。"""
    if params is not None and params != {}:
        mid = params.get("mailId") if isinstance(params, dict) else None
        if not isinstance(mid, str) or not mid.strip():
            return {"ok": False, "detail": "邮件编号无效"}
        # A lost response may mean the reward was already granted. Reconcile before retrying.
        if mid in getattr(c, "_mail_recovery_ids", set()):
            _query_mail(c)
            if mid in c._mail_recovery_ids:
                return {"ok": False, "detail": "该邮件领取状态尚未确认，请稍后重试"}
        return _claim_cached_mails(c, mail_id=mid)
    try:
        _query_mail(c)
    except GameMessage:
        pass
    return _claim_cached_mails(c)


def auto_mail_status(c: GameClient, now_ms: int, server_now_ms: int, params: dict | None = None) -> dict:
    hint = getattr(c, "_mail_hint", None)
    due = getattr(c, "_mail_query_due_ms", 0)
    if hint:
        due = min(due, hint[0])
    valid, _expired, reserved, next_claim = _claimable_mails(c, server_now_ms, params)
    if next_claim is not None:
        due = min(due, now_ms + next_claim - server_now_ms)
    if valid:
        due = now_ms
    return {"ready": due <= now_ms, "nextMs": max(due, now_ms), "reservedCount": reserved}


def task_auto_claim_mail(c: GameClient, params: dict | None = None) -> dict:
    enabled = getattr(c, "auto_mail_enabled", lambda: True)
    current_params = getattr(c, "auto_mail_params", lambda: params)
    now_ms = int(time.time() * 1000)
    hint = getattr(c, "_mail_hint", None)
    query_due = now_ms >= getattr(c, "_mail_query_due_ms", 0) or (hint and now_ms >= hint[0])
    recovery = bool(getattr(c, "_mail_recovery_ids", None))
    result = {"ok": True, "skipped": True}
    if not enabled():
        return result
    if not recovery or not query_due:
        result = _claim_cached_mails(c, current_params())
        if not result["ok"]:
            return result
    if not query_due or not enabled():
        return result
    try:
        _query_mail(c, incremental=True)
    except TaskDeferred:
        if not result.get("skipped"):
            return result
        raise
    except Exception as error:
        detail = failure_message("邮件查询失败", error)
        return {"ok": False, "detail": detail, "lines": [*result.get("lines", []), detail]}
    if not enabled():
        return result
    try:
        after = _claim_cached_mails(c, current_params())
    except TaskDeferred:
        if not result.get("skipped"):
            return result
        raise
    if result.get("skipped"):
        return after
    if after.get("skipped"):
        return result
    return {**after, "lines": [*result.get("lines", []), *after.get("lines", [])]}


def _collect_items(items: list, counter: dict):
    """把一组 Drop.Items（[{Item:{StaticID,Count}}]）累加进 counter。"""
    for it in items or []:
        item = it.get("Item", {}) or {}
        sid = item.get("StaticID")
        cnt = item.get("Count", 0)
        if sid is not None:
            counter[sid] = counter.get(sid, 0) + cnt


# 动力转换领取的最短累积阈值：达到即视为满 100%
REACTOR_FULL_HOURS = 12
REACTOR_GRACE_MS = game_clock.TASK_BOUNDARY_GRACE_MS


def _ms(v):
    """{$date: ms} 或 数字 -> 毫秒。"""
    if isinstance(v, dict):
        return v.get("$date")
    return v


def task_reactor(c: GameClient) -> dict:
    """动力转换：按服务器时钟，满 12 小时后再留 5 秒余量。"""
    reactor = (c.account_state or {}).get("ArkReactorData", {}) or {}
    last_ms = _ms(reactor.get("LastMoneyReceivedTime"))
    now_ms = game_clock.now_ms(c)

    if last_ms is not None:
        elapsed_h = (now_ms - last_ms) / 3600_000
        remaining_ms = reactor_next_ms(reactor) - now_ms
        if remaining_ms > 0:
            seconds = math.ceil(remaining_ms / 1000)
            h, seconds = divmod(seconds, 3600)
            m, seconds = divmod(seconds, 60)
            return {
                "ok": True,
                "skipped": True,
                "lines": [f"动力转换尚未到领取时间（距上次领取 {elapsed_h:.1f}h），还需 {h} 小时 {m} 分 {seconds} 秒，跳过"],
                "detail": f"动力转换还需 {h}h{m}m{seconds}s",
            }

    try:
        res = c.call("ArkReactorHandler.RewardArkReactor", c._auth_data())
    except GameMessage as m:
        ok = _is_done_msg(m.msg)
        return {"ok": ok, "detail": ("动力转换已领取" if ok else f"领取失败：{m.msg}"), "raw": m.msg}

    counter: dict = {}
    _collect_items((res.get("Drop", {}) or {}).get("Items", []), counter)
    crit = (res.get("Drop", {}) or {}).get("IsReactorCritical")
    # 写回刷新后的动力转换状态：否则同会话内下次巡检仍读登录时的旧 LastMoneyReceivedTime，
    # 会误判"又满了"重复领取（服务器虽会拒，但徒增无效请求与日志噪音）。
    new_reactor = res.get("ArkReactorData")
    if new_reactor is not None and c.account_state is not None:
        c.account_state["ArkReactorData"] = new_reactor
    got = _fmt_items(counter)
    line = f"领取了 {got}" + ("（暴击 x3）" if crit else "")
    return {"ok": True, "lines": [line], "detail": line, "raw": res}


def reactor_next_ms(reactor: dict):
    last_ms = _ms(reactor.get("LastMoneyReceivedTime"))
    return last_ms + REACTOR_FULL_HOURS * 3600_000 + REACTOR_GRACE_MS if last_ms is not None else None


# 生产中心三个定时产出：NextCanReceive*Time 后再留 5 秒余量。
# (显示名, 计时字段, 领取route)
STARFORCE_REWARDS = [
    ("成长药剂", "NextCanReceivePotionTime", "ArkStarForceLabHandler.RewardPotion"),
    ("升星水晶", "NextCanReceiveStarForceTime", "ArkStarForceLabHandler.RewardStarForce"),
    ("技能模块", "NextCanReceiveTesseractTime", "ArkStarForceLabHandler.RewardTesseract"),
]


def _fmt_clock(ms) -> str:
    """毫秒时间戳 -> 本地 'MM-DD HH:MM'。"""
    if ms is None:
        return "未知"
    dt = datetime.fromtimestamp(ms / 1000)
    return dt.strftime("%m-%d %H:%M")


TESSERACT_MAX_CHARGES = 3
TESSERACT_CHARGE_MS = 86_400_000


def _starforce_next_ms(lab: dict, time_field: str):
    next_ms = _ms(lab.get(time_field))
    if time_field == "NextCanReceiveTesseractTime" and next_ms is not None:
        # ArkStarForceLabData.ChargedCanReceiveTesseractTime: the base timestamp
        # stays unchanged by a charge; each used charge subtracts one day.
        next_ms -= int(lab.get("TesseractChargeCount") or 0) * TESSERACT_CHARGE_MS
    return next_ms


def _starforce_claim_ms(lab: dict, time_field: str):
    next_ms = _starforce_next_ms(lab, time_field)
    return next_ms + game_clock.TASK_BOUNDARY_GRACE_MS if next_ms is not None else None


def tesseract_charge_status(lab: dict, now_ms: int) -> dict:
    used = int(lab.get("TesseractChargeCount") or 0)
    charge = {"used": used, "max": TESSERACT_MAX_CHARGES,
              "exhausted": used >= TESSERACT_MAX_CHARGES,
              "nextMs": None, "ready": False}
    done_ms = _starforce_next_ms(lab, "NextCanReceiveTesseractTime")
    cooldown_ms = _ms(lab.get("NextCanChargeTime"))
    if charge["exhausted"]:
        return charge
    if done_ms is None or cooldown_ms is None:
        charge["note"] = "加速状态未同步"
    elif done_ms <= now_ms:
        charge["note"] = "已完成，等待领取"
    elif done_ms - now_ms <= TESSERACT_CHARGE_MS:
        charge["note"] = "剩余生产时间不超过24小时，等待领取"
    elif max(now_ms, cooldown_ms + game_clock.TASK_BOUNDARY_GRACE_MS) >= done_ms - TESSERACT_CHARGE_MS:
        charge["note"] = "本周期无需再加速"
    else:
        # Keep the raw production deadline for the >24h limit; only pad cooldown.
        next_ms = cooldown_ms + game_clock.TASK_BOUNDARY_GRACE_MS
        charge.update(nextMs=next_ms, ready=now_ms >= next_ms)
    return charge


def _make_starforce_task(display: str, time_field: str, route: str):
    def _task(c: GameClient) -> dict:
        lab = (c.account_state or {}).get("ArkStarForceLabData", {}) or {}
        next_ms = _starforce_claim_ms(lab, time_field)
        now_ms = game_clock.now_ms(c)

        if next_ms is not None and now_ms < next_ms:
            return {
                "ok": True,
                "skipped": True,
                "lines": [f"未到领取时间，下次可领 {_fmt_clock(next_ms)}，跳过"],
                "detail": f"{display}未到时间，下次 {_fmt_clock(next_ms)}",
            }

        try:
            res = c.call(route, c._auth_data())
        except GameMessage as m:
            ok = _is_done_msg(m.msg)
            return {"ok": ok, "detail": (f"{display}已领取" if ok else f"领取失败：{m.msg}"), "raw": m.msg}

        counter: dict = {}
        _collect_items((res.get("Drop", {}) or {}).get("Items", []), counter)
        # 掉落是随机稀有度，用真实物品名（如"传说成长药剂"）；解析不到才回退建筑名
        got = _fmt_items(counter) if counter else display
        # 写回刷新后的实验室状态：同会话内下次巡检据新的 NextCanReceive*Time 判断，
        # 避免读登录旧值重复领取。
        new_lab = res.get("ArkStarForceLabData")
        if new_lab is not None and c.account_state is not None:
            c.account_state["ArkStarForceLabData"] = new_lab
        new_next = _starforce_claim_ms(new_lab or {}, time_field)
        nxt = f"（下次 {_fmt_clock(new_next)}）" if new_next else ""
        return {"ok": True, "lines": [f"领取了 {got}{nxt}"], "detail": f"领取了 {got}", "raw": res}

    return _task


task_potion = _make_starforce_task(*STARFORCE_REWARDS[0])
task_starforce = _make_starforce_task(*STARFORCE_REWARDS[1])
_claim_tesseract = _make_starforce_task(*STARFORCE_REWARDS[2])


# ---- 技能模块的额外机制：生产途中可"加速" ----
# 官方文案(loc UI_Ark_SeedFarmTips): "每7天可生产 1 个技能模块，可以透过加速来缩短生产
# 时间，且生产途中可以加速 3 次"；UI_Ark_24HDecreased = "减少24小时" → 每次 -24h。
# 客户端 ArkStarForceLabData: 加速只增加 TesseractChargeCount 并更新冷却；
# 实际完成时间按原始时间减去次数×24h 计算。剩余时间必须 >24h 才能再加速。
# 次数按生产周期计，领取后由服务器重置，不在本地推算新周期。


def _charge_tesseract(c: GameClient) -> tuple[str, str]:
    """尝试给技能模块加速一次。返回 (结果, 日志行)。

    结果 "quiet"  = 额度用尽/冷却未到，没发请求（不该进巡检日志）
        "charged" = 加速成功
        "reject"  = 发了请求但被服务器拒（要让用户看见）
    """
    lab = (c.account_state or {}).get("ArkStarForceLabData", {}) or {}
    now_ms = game_clock.now_ms(c)
    status = tesseract_charge_status(lab, now_ms)
    used = status["used"]
    quota = f"{used}/{TESSERACT_MAX_CHARGES}"
    if not status["ready"]:
        if status["exhausted"]:
            return "quiet", f"本周期加速已用完（{quota}），跳过"
        if status.get("note"):
            return "quiet", status["note"]
        return "quiet", f"加速冷却中（已用 {quota}），下次可加速 {_fmt_clock(status['nextMs'])}"

    try:
        res = c.call("ArkStarForceLabHandler.ChargeTesseract", c._auth_data())
    except GameMessage as m:
        # Account.run_due records the tool's retryAtMs separately from the
        # authoritative lab snapshot, just as for the other automatic tasks.
        return "reject", f"加速被拒：{m.msg}（{TASK_RETRY_MS // 60_000} 分钟后再试）"

    # 写回刷新后的实验室状态：同会话内下次巡检据新的 NextCanChargeTime/次数判断
    new_lab = res.get("ArkStarForceLabData")
    if new_lab is not None and c.account_state is not None:
        c.account_state["ArkStarForceLabData"] = new_lab
    lab = new_lab or {}
    now_used = int(lab.get("TesseractChargeCount") or used + 1)
    done_ms = _starforce_next_ms(lab, "NextCanReceiveTesseractTime")
    tail = f"，预计 {_fmt_clock(done_ms)} 完成" if done_ms else ""
    return "charged", f"已加速 1 次（-24 小时，{now_used}/{TESSERACT_MAX_CHARGES}）{tail}"


def task_tesseract(c: GameClient) -> dict:
    """技能模块：完成后留 5 秒再领；未到点则顺手加速（每周期 3 次、每次 -24h）。

    加速后按服务器返回的新状态重新检查领取时间。
    """
    res = _claim_tesseract(c)
    if not res.get("skipped"):
        return res                      # 已领到（或领取失败）→ 新周期刚开始，无从加速

    kind, note = _charge_tesseract(c)
    if kind == "quiet":
        # 领取和加速都没发出请求 → 仍算跳过（不入巡检日志），两条原因都留在 detail 里
        return {**res, "lines": [*(res.get("lines") or []), note],
                "detail": f"{res.get('detail', '')}；{note}"}
    if kind == "reject":
        return {"ok": False, "lines": [note], "detail": note}

    after = _claim_tesseract(c)
    if after.get("skipped"):
        return {"ok": True, "lines": [note], "detail": note, "raw": after.get("raw")}
    return {"ok": after.get("ok", True),
            "lines": [note, *(after.get("lines") or [])],
            "detail": f"{note}；{after.get('detail', '')}",
            "raw": after.get("raw")}


# ============派遣任务（ArkHighCommand）============
# 固定 4 人小队 + 固定任务槽循环：FinishTime 后留 5 秒 → RewardQuest 领 → 用同一批
# DispatchedHeroIDs 立即 DispatchQuest 续派。体力(StaticID=3)不足时只领不续派。
def task_dispatch(c: GameClient) -> dict:
    hc = (c.account_state or {}).get("ArkHighCommandData", {}) or {}
    quests = hc.get("DispatchedQuests") or []
    now_ms = game_clock.now_ms(c)

    if not quests:
        return {"ok": True, "skipped": True,
                "lines": ["当前没有进行中的派遣任务，跳过"], "detail": "无派遣任务"}

    lines: list[str] = []
    counter: dict = {}
    redispatched = 0
    reward_failed = False
    no_stamina = False
    latest_hc = None  # 最新一次响应带回的 ArkHighCommandData，循环后写回

    for q in quests:
        sid = q.get("StaticID")
        heroes = q.get("DispatchedHeroIDs") or []
        finish_ms = _ms(q.get("FinishTime"))
        if not sid:
            continue
        if finish_ms is not None and now_ms < finish_ms + game_clock.TASK_BOUNDARY_GRACE_MS:
            lines.append(f"{sid}：未完成（{_fmt_clock(finish_ms)} 完成），跳过")
            continue

        # 1) 领取已完成的派遣
        try:
            res = c.call("ArkHighCommandHandler.RewardQuest",
                         c._auth_data({"QuestStaticID": sid}))
        except GameMessage as m:
            reward_failed = True
            lines.append(f"{sid}：领取失败（{m.msg}）")
            continue
        if res.get("ArkHighCommandData") is not None:
            latest_hc = res["ArkHighCommandData"]
            c.account_state["ArkHighCommandData"] = latest_hc
        got = {}
        _collect_items((res.get("Drop", {}) or {}).get("Items", []), got)
        for k, v in got.items():
            counter[k] = counter.get(k, 0) + v
        lines.append(f"{sid}：领取 {_fmt_items(got) if got else '完成'}")

        # 2) 原队立即续派（复用同一批角色）。FinishTime 客户端只传占位，服务器重算。
        payload = c._auth_data({"Quest": {
            "StaticID": sid,
            "FinishTime": _date_str(q.get("FinishTime")),
            "DispatchedHeroIDs": heroes,
        }})
        try:
            dres = c.call("ArkHighCommandHandler.DispatchQuest", payload)
            redispatched += 1
            if dres.get("ArkHighCommandData") is not None:
                latest_hc = dres["ArkHighCommandData"]
                c.account_state["ArkHighCommandData"] = latest_hc
            # 用响应里的新完成时间提示
            newq = next((x for x in (dres.get("ArkHighCommandData", {}) or {}).get("DispatchedQuests", [])
                         if x.get("StaticID") == sid), None)
            nxt = _fmt_clock(_ms(newq.get("FinishTime"))) if newq else "?"
            lines.append(f"{sid}：原队续派成功（{nxt} 完成）")
        except GameMessage as m:
            # 体力不足等：只领不派，不阻塞其它任务
            no_stamina = no_stamina or ("体力" in m.msg or "Stamina" in m.msg)
            lines.append(f"{sid}：续派跳过（{m.msg}）")

    # 写回刷新后的派遣状态：否则同会话内下次巡检仍读登录时的旧 DispatchedQuests
    # （已领的槽 FinishTime 还停在过去），会重复领已领过的任务。
    if latest_hc is not None and c.account_state is not None:
        c.account_state["ArkHighCommandData"] = latest_hc

    if not counter and redispatched == 0:
        if reward_failed:
            return {"ok": False, "retryable": True, "lines": lines,
                    "detail": "部分派遣奖励领取失败"}
        return {"ok": True, "skipped": True, "lines": lines or ["无可领取的派遣"],
                "detail": "派遣无可领取"}
    detail = (f"派遣领取 {_fmt_items(counter)}" if counter else "派遣处理完成")
    if no_stamina:
        detail += "（体力不足，部分未续派）"
    return {"ok": not reward_failed, "retryable": reward_failed,
            "lines": lines, "detail": detail, "raw": None}


# ============ 秘密商店 ============
SECRET_STORE_ID = "SecretShop"
STAR_SOURCE_COMMODITY_ID = "RainbowStarSourceBox10"
STAR_SOURCE_STORE_ID = "RainbowStarSource"
CUSTOMIZED_EQUIP_PART_TO_SLOT = {
    "Weapon": "weapon", "Helmet": "helmet", "Armor": "armor",
    "Necklace": "necklace", "Ring": "ring", "Shoes": "boots",
}
CUSTOMIZED_EQUIP_SLOT_TO_PART = {slot: part for part, slot in CUSTOMIZED_EQUIP_PART_TO_SLOT.items()}
CUSTOMIZED_EQUIP_MAIN_STATS = {
    "weapon": {"AttackValue"},
    "helmet": {"HPValue"},
    "armor": {"DefenceValue"},
    "necklace": {
        "AttackValue", "AttackRate", "DefenceValue", "DefenceRate",
        "HPValue", "HPRate", "CriticalRate", "CriticalDamageRate",
    },
    "ring": {
        "AttackValue", "AttackRate", "DefenceValue", "DefenceRate",
        "HPValue", "HPRate", "EffectHitRate", "ResistanceRate",
    },
    "boots": {
        "AttackValue", "AttackRate", "DefenceValue", "DefenceRate",
        "HPValue", "HPRate", "SpeedValue",
    },
}
# 可自动购买的目标 —— **唯一真源**，前端 /api/tasks 取此表渲染勾选框。
# ⚠️ 别在前端再写一份：曾经前后端各存一份默认值（前端缺省全选、后端缺省只有 5/6），
# 结果界面显示"强化芯片"打勾、后端却从不买芯片，用户报"免费刷商店漏买芯片"。
# key=存档用的稳定标识（改了会让已存的账号配置失效）；ids=该项展开的物品 StaticID；
# stat=日志统计用的短名（label 带部位说明，汇总里太长）。
SHOP_CHIP_PARTS = [
    {"id": "EC11", "label": "武器"}, {"id": "EC21", "label": "头盔"},
    {"id": "EC31", "label": "铠甲"}, {"id": "EC41", "label": "项链"},
    {"id": "EC51", "label": "戒指"}, {"id": "EC61", "label": "鞋子"},
]
BUY_TARGETS = [
    {"key": "recruit", "label": "招募契约", "stat": "招募契约", "ids": ["5"]},
    {"key": "mystery", "label": "神秘契约", "stat": "神秘契约", "ids": ["6"]},
    {"key": "chip", "label": "强化芯片", "grade": "下级", "stat": "下级强化芯片",
     "ids": [part["id"] for part in SHOP_CHIP_PARTS], "parts": SHOP_CHIP_PARTS},
]
# 缺省 = 全部目标（与前端"未配置时全选"一致）。account 的 params 为空时用它。
DEFAULT_SHOP_WANTED = [sid for t in BUY_TARGETS for sid in t["ids"]]

# 装备品阶（ClassLV，对应客户端装备筛选面板）。
LEGENDARY_CLASSLV = 4
CLASSLV_TIER = {0: "一般", 1: "高级", 2: "稀有", 3: "史诗", 4: "传说"}

# 部位（图鉴 slot 键）-> 中文
SLOT_CN = {
    "weapon": "武器", "helmet": "头盔", "armor": "铠甲",
    "necklace": "项链", "ring": "戒指", "boots": "鞋子",
}

# 套装英文 -> 中文（与图鉴 equipment_rules.js 校正一致）
SET_CN = {
    "Attack": "攻击", "Defense": "防御", "Critical": "暴击", "Health": "生命",
    "Speed": "速度", "Hit": "命中", "Resist": "抗性", "Lifesteal": "吸血",
    "Counter": "反击", "Destruction": "暴伤", "Immunity": "免疫", "Penetration": "贯穿",
    "Revenge": "复仇", "Injury": "创伤", "Pinch": "追击", "Rage": "暴怒", "Torrent": "飞流",
}

# 套装英文 -> 图标文件名（与图鉴 equipment_rules.js SETS.icon 一致；Torrent 图标叫 Riptide）
SET_ICON = {
    "Attack": "Attack", "Defense": "Defense", "Critical": "Critical", "Health": "Health",
    "Speed": "Speed", "Hit": "Hit", "Resist": "Resist", "Lifesteal": "Lifesteal",
    "Counter": "Counter", "Destruction": "Destruction", "Immunity": "Immunity",
    "Penetration": "Penetration", "Revenge": "Revenge", "Injury": "Injury",
    "Pinch": "Pinch", "Rage": "Rage", "Torrent": "Riptide",
}

# 定制装备在活动数据缺少 StaticID 图鉴映射时的图片兜底。
# 每个晶石系列的六个基础部位资源顺序固定：武器、头盔、铠甲、项链、戒指、鞋子。
CUSTOMIZED_EQUIP_CRYSTAL_IMAGES = {
    "fire": {"weapon": "E0061", "helmet": "E0062", "armor": "E0063", "necklace": "E0064", "ring": "E0065", "boots": "E0066"},
    "nature": {"weapon": "E0121", "helmet": "E0122", "armor": "E0123", "necklace": "E0124", "ring": "E0125", "boots": "E0126"},
    "ice": {"weapon": "E0181", "helmet": "E0182", "armor": "E0183", "necklace": "E0184", "ring": "E0185", "boots": "E0186"},
    "dark": {"weapon": "E0241", "helmet": "E0242", "armor": "E0243", "necklace": "E0244", "ring": "E0245", "boots": "E0246"},
    "brilliant": {"weapon": "E0301", "helmet": "E0302", "armor": "E0303", "necklace": "E0304", "ring": "E0305", "boots": "E0306"},
}
CUSTOMIZED_EQUIP_SET_CRYSTAL = {
    "Critical": "fire", "Hit": "fire", "Speed": "fire",
    "Attack": "nature", "Health": "nature", "Defense": "nature",
    "Resist": "ice", "Destruction": "ice", "Lifesteal": "ice", "Counter": "ice",
    "Pinch": "dark", "Immunity": "dark", "Rage": "dark",
    "Revenge": "brilliant", "Injury": "brilliant", "Penetration": "brilliant", "Torrent": "brilliant",
}


def _customized_equip_image(set_id: str, slot: str) -> str | None:
    crystal = CUSTOMIZED_EQUIP_SET_CRYSTAL.get(set_id)
    image_id = CUSTOMIZED_EQUIP_CRYSTAL_IMAGES.get(crystal, {}).get(slot)
    return f"/assets/equip/{image_id}.png" if image_id else None

# 属性类型 -> (中文, 是否百分比)。百分比类别展示时加 "%"（攻击力% 等）。
PROP_CN = {
    "AttackValue": ("攻击力", False), "AttackRate": ("攻击力", True),
    "DefenceValue": ("防御力", False), "DefenceRate": ("防御力", True),
    "HPValue": ("生命值", False), "HPRate": ("生命值", True),
    "CriticalRate": ("暴击率", True), "CriticalDamageRate": ("暴击伤害", True),
    "SpeedValue": ("速度", False), "EffectHitRate": ("效果命中", True),
    "ResistanceRate": ("效果抵抗", True),
}

# 副属性分数换算系数（参考 wiki Equipment_Stats/Auxiliary Score）。
# 百分比类按整数百分点计（18% -> 18），白值按原值。总分四舍五入(.5 舍去)。
AUX_FACTOR = {
    "AttackValue": 0.17, "AttackRate": 1.8,
    "DefenceValue": 0.2, "DefenceRate": 1.8,
    "HPValue": 0.05, "HPRate": 1.5,
    "SpeedValue": 3.5, "CriticalRate": 2.0, "CriticalDamageRate": 1.8,
    "EffectHitRate": 1.25, "ResistanceRate": 1.25,
}

# staticID -> {level,name}，发布数据位于 backend/equip_ref.json
_EQUIP_REF = None


def _equip_ref() -> dict:
    return _EQUIP_REF if _EQUIP_REF is not None else _resource_equip_ref()


@resources.cached
def _resource_equip_ref() -> dict:
    # 按资源版本复用装备表，避免浏览背包时为每一件装备重新解析文件路径。
    return resources.read_json("backend/equip_ref.json", {})


def _aux_score(subs: list) -> int:
    """副属性分数：Σ(值×系数)，百分比按整数百分点。四舍五入(.5舍去)。"""
    total = 0.0
    for sp in subs:
        f = AUX_FACTOR.get(sp.get("PropertyType"))
        if f is None:
            continue
        v = sp.get("Value", 0)
        # Rate 类（系数≥1.25 且属性名以 Rate 结尾）按百分点
        if sp.get("PropertyType", "").endswith("Rate"):
            v = v * 100
        total += v * f
    # 传统四舍五入但 .5 舍去
    import math
    return int(math.ceil(total - 0.5))


def _is_level_85_legendary(equip: dict) -> bool:
    """严格判定 85 级传说：ClassLV==4 且 staticID 映射等级==85。

    StaticID 在图鉴映射(backend/equip_ref.json)里找不到时，不猜测、不兜底——
    直接抛 UnknownEquipmentError，让上层暴露这个数据缺口而不是悄悄给出可能错误的判定。
    """
    if equip.get("ClassLV") != LEGENDARY_CLASSLV:
        return False
    sid = equip.get("StaticID", "")
    ref = _equip_ref().get(sid)
    if ref is None:
        raise UnknownEquipmentError(sid)
    return ref.get("level") == 85


def _safe_is_85(equip: dict):
    """展示用的宽松 85 判定：图鉴查不到返回 None(不判定)，不抛异常。

    与 _is_level_85_legendary 的区别：那个用于商店"要不要进手选"的严格决策，查不到必须
    fail-fast 报错暴露数据缺口；这个只用于掉落卡片展示 tierName/level，查不到留空即可。
    """
    try:
        return _is_level_85_legendary(equip)
    except UnknownEquipmentError:
        return None


def _prop_text(prop: dict) -> dict:
    """{PropertyType,Value} -> {label, text}。Rate 显示百分比，Value 显示整数。"""
    pt = prop.get("PropertyType", "")
    label, is_pct = PROP_CN.get(pt, (pt, False))
    val = prop.get("Value", 0)
    if is_pct:
        text = f"{round(val * 100)}%"
    else:
        text = str(int(round(val)))
    return {"type": pt, "label": label, "text": text}


def parse_equipment(equip: dict) -> dict:
    """将背包、商店、定制及掉落的 Equipment 统一为装备卡片数据。"""
    cl = equip.get("ClassLV")
    enhance = equip.get("Enhance")
    if enhance is None:
        enhance = equip.get("EnhanceLevel", equip.get("LV", 0))
    try:
        enhance = max(0, int(round(float(enhance))))
    except (TypeError, ValueError):
        enhance = 0
    main = _prop_text(equip.get("MainProp", {}) or {})
    raw_subs = (equip.get("SubProps") or {}).get("SourceValues") or []
    subs = [_prop_text(s) for s in raw_subs]
    st = equip.get("Set", "")
    sid = equip.get("StaticID")
    ref = _equip_ref().get(sid or "", {})
    slot = ref.get("slot")
    image = f"/assets/equip/{os.path.basename(ref['img'])}" if ref.get("img") else None
    # Downloaded table snapshots may predate packaged images. Resolve only an
    # exact local file; equipment level/slot still come from the pinned table.
    if not image and isinstance(sid, str) and re.fullmatch(r"E\d{4}", sid):
        root = Path(os.environ.get("ARK_ASSET_ROOT") or Path(__file__).resolve().parents[1])
        if (root / "assets" / "equip" / f"{sid}.png").is_file():
            image = f"/assets/equip/{sid}.png"
    # 名称优先用官方 loc（全中文），回退到 equip_ref（部分英文），再回退 staticID
    name = _item_names().get(sid or "") or ref.get("name") or sid
    return {
        "staticID": sid,
        "name": name,
        "level": ref.get("level"),
        "slot": slot,
        "slotCN": SLOT_CN.get(slot, slot),
        "img": image,
        "classLV": cl,
        "enhance": enhance,
        "locked": bool(equip["IsLock"]) if equip.get("IsLock") in (0, 1) else None,
        "tierName": CLASSLV_TIER.get(cl, f"品阶{cl}"),
        "isLegendary": cl == LEGENDARY_CLASSLV,
        # 掉落展示用：图鉴查不到时不判定(None)，不阻断展示。
        # 注意：商店 85 过滤的严格判定走 _is_level_85_legendary 直接调用(仍 fail-fast)，此处仅展示。
        "is85Legendary": _safe_is_85(equip),
        "set": st,
        "setCN": SET_CN.get(st, st),
        "setIcon": f"/assets/sets/{SET_ICON[st]}.png" if st in SET_ICON else None,
        "mainProp": main,
        "subProps": subs,
        "auxScore": _aux_score(raw_subs),       # 副属性分数（wiki 换算规则）
    }


def _filter_prop_value(prop: dict) -> float | None:
    """把游戏属性值转成过滤器使用的单位：Rate 小数转为整数百分点。"""
    try:
        value = float(prop.get("Value"))
    except (TypeError, ValueError):
        return None
    if str(prop.get("PropertyType") or "").endswith("Rate"):
        value *= 100
    return value


def _equipment_matches_rule(equip: dict, rule: dict) -> bool:
    """判断一件装备是否命中一条细则。空主属性表示不限制主属性。"""
    if not isinstance(rule, dict):
        return False
    allowed_sets = rule.get("sets")
    if not isinstance(allowed_sets, list) or not allowed_sets or equip.get("Set") not in allowed_sets:
        return False

    raw_subs = (equip.get("SubProps") or {}).get("SourceValues") or []
    actual_score = _aux_score(raw_subs)
    if rule.get("forceScoreEnabled"):
        try:
            force_score = int(rule.get("forceScore") or 0)
        except (TypeError, ValueError):
            return False
        # 强制命中仍受当前部位和“应用于”套装约束，但跳过主/副属性组合。
        if actual_score > force_score:
            return True

    expected_main = str(rule.get("main") or "")
    actual_main = str((equip.get("MainProp") or {}).get("PropertyType") or "")
    if expected_main and actual_main != expected_main:
        return False

    actual_subs = {
        str(prop.get("PropertyType") or ""): _filter_prop_value(prop)
        for prop in raw_subs if isinstance(prop, dict) and prop.get("PropertyType")
    }
    fixed = []
    mixed = []
    for condition in rule.get("subs") or []:
        if not isinstance(condition, dict):
            continue
        stat = str(condition.get("stat") or "")
        if not stat:
            continue
        try:
            threshold = float(condition.get("value"))
        except (TypeError, ValueError):
            return False
        target = mixed if condition.get("mode") == "mixed" else fixed
        target.append((stat, threshold))

    def condition_hit(condition: tuple[str, float]) -> bool:
        stat, threshold = condition
        actual = actual_subs.get(stat)
        return actual is not None and actual + 1e-9 >= threshold

    if not all(condition_hit(condition) for condition in fixed):
        return False

    remaining_slots = max(0, 4 - len(fixed))
    if len(mixed) == 1:
        mixed_required = 1 if remaining_slots else 0
    elif len(mixed) >= 2:
        max_required = max(0, min(len(mixed) - 1, remaining_slots))
        try:
            requested = int(rule.get("mixRequired") or 0)
        except (TypeError, ValueError):
            requested = 0
        mixed_required = requested if 1 <= requested <= max_required else max_required
    else:
        mixed_required = 0
    if sum(1 for condition in mixed if condition_hit(condition)) < mixed_required:
        return False

    if rule.get("scoreEnabled"):
        try:
            min_score = int(rule.get("minScore") or 0)
        except (TypeError, ValueError):
            return False
        if actual_score < min_score:
            return False
    return True


def equipment_matches_filter_scheme(equip: dict, scheme: dict) -> bool:
    """任一当前部位细则命中即视为方案命中；未配置该部位时不命中。"""
    if not isinstance(scheme, dict):
        return False
    if not _is_level_85_legendary(equip):
        return False
    sid = str(equip.get("StaticID") or "")
    slot = (_equip_ref().get(sid) or {}).get("slot")
    rules = ((scheme.get("slots") or {}).get(slot) or []) if slot else []
    return any(_equipment_matches_rule(equip, rule) for rule in rules)


def _to_send_format(obj):
    """把服务器下发的对象递归转成购求所需格式：
    {$oid:X}->X, {$date:ms}->日期字符串, bool->0/1, 整数值的float->int。

    整数值 float→int：游戏客户端(C#)序列化时整数值不带 .0(如 167 而非 167.0)，
    Python json 默认给 float 写 .0。整数值转 int 与客户端字节对齐，且避免把 55.0
    发给服务器 int 字段可能触发的严格解析报错(int→float 服务器可安全放宽，反之危险)。
    """
    if isinstance(obj, dict):
        if "$oid" in obj and len(obj) == 1:
            return obj["$oid"]
        if "$date" in obj and len(obj) == 1:
            return _date_str(obj)
        return {k: _to_send_format(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_send_format(v) for v in obj]
    if isinstance(obj, bool):
        return 1 if obj else 0
    if isinstance(obj, float) and obj.is_integer():
        return int(obj)
    return obj


def _record_goods_sid(rec: dict):
    """取一档货架卖的道具 StaticID（装备档无 Item，返回 None）。"""
    items = (rec.get("DropResult", {}) or {}).get("Items", [])
    if not items:
        return None
    return (items[0].get("Item") or {}).get("StaticID")


def _record_equipment(rec: dict):
    """取一档货架卖的装备对象（道具档返回 None）。"""
    items = (rec.get("DropResult", {}) or {}).get("Items", [])
    if not items:
        return None
    return items[0].get("Equipment")


def secret_shop_records(state: dict) -> list:
    """从账号状态取当前秘密商店 6 档货架。"""
    recs = (state or {}).get("StoreRecordContainer", {}).get("Records", [])
    return [r for r in recs if r.get("Store") == SECRET_STORE_ID]


def secret_shop_has_stock(state: dict) -> bool:
    """登录快照中是否有尚未售出的秘密商店商品。"""
    return any(not r.get("BuyCount") and (r.get("DropResult") or {}).get("Items")
               for r in secret_shop_records(state))


# 秘密商店免费刷新：游戏冷却为 1 小时，工具额外等待 1 秒再发请求。
# 依据（两侧互相印证，不是猜的）：用户在游戏内刷新后看到冷却显示 59 分钟（秒数进位即 1h）；
# 抓包侧 IsUseGold=0 成功时货架年龄为 1.01h / 2.78h，而刚刷完 5 分钟内再免费刷必被拒。
# 拒绝时服务器回明文 `CantReset`（2026-07-30 在真实账号上连发 3 次实测：第 1 次成功、
# 第 2/3 次均 CantReset，不扣钻不扣金币）。
SHOP_FREE_COOLDOWN_MS = (60 * 60 + 1) * 1000


def secret_shop_next_free(state: dict) -> int | None:
    """下次可免费刷新秘密商店的时刻（毫秒）。货架记录缺失时返回 None（视为可刷）。

    取 6 档里最新的 LastResetTime —— 它们本该同值（同一次刷新写的），
    取 max 是为了万一某档滞后也不会把档期算早、导致每轮空发请求换回 CantReset。
    """
    stamps = [
        ms for ms in (_ms(r.get("LastResetTime")) for r in secret_shop_records(state))
        if ms is not None and ms > 0        # C# DateTime.MinValue 是负数，代表"从未刷过"
    ]
    if not stamps:
        return None
    return max(stamps) + SHOP_FREE_COOLDOWN_MS


def _buy_payload(c: GameClient, rec: dict, count: int = 1, extra: dict | None = None) -> dict:
    """StoreHandler.BuyCommodity 的请求体（已与真实客户端字节级对齐，见 _to_send_format）。"""
    data = {
        "Record": _to_send_format(rec),
        "Count": count,
        "ItemIndex": -1,
        "Platform": "WebGLPlayer",
        "LoginType": "Erolabs",
        "NewErolabs": 0,
        "SelectRoleID": "",
    }
    if extra:
        data.update(extra)
    return c._auth_data(data)


def shop_free_options(params):
    params = params or {}
    wanted = params.get("wanted")
    wanted = {str(sid) for sid in wanted} if isinstance(wanted, list) else set(DEFAULT_SHOP_WANTED)
    scheme = params.get("equipmentScheme") if params.get("equipmentEnabled", True) else None
    mode = "auto" if params.get("equipmentMode") == "auto" else "display"
    return wanted, scheme if isinstance(scheme, dict) else None, mode


def sync_shop_selection(guard, source, records, wanted, auto_equipment=None):
    """用当前配置核对待购项。即使关掉了定时任务，取消勾选也应立即生效。"""
    guard.reconcile(records)
    matches = _equipment_matches_in_shelf(records, auto_equipment) if auto_equipment else []
    selected = {c["index"] for c in matches}
    guard.deselect(source, wanted, {slot_key(records[i], i) for i in selected})
    return matches


def _buy_from_shelf(c, records, wanted, counter, guard, source, *, auto_equipment=None):
    """两个入口均在换货前后调用。只买本入口授权的目标，任一目标待购都保留整架。"""
    matches = sync_shop_selection(guard, source, records, wanted, auto_equipment)
    targets = {}
    for i, rec in enumerate(records):
        sid = _record_goods_sid(rec)
        if sid is not None and str(sid) in wanted:
            item = rec["DropResult"]["Items"][0]["Item"]
            targets[i] = (str(sid), f"{item_name(sid)} ×{item.get('Count') or 1}")
    # 延续原先道具优先、装备其次的顺序，单档缺钱时其余目标仍可购买。
    for card in matches:
        label = "·".join(str(x) for x in (card.get("setCN"), card.get("slotCN")) if x)
        targets[card["index"]] = (None, label or "命中装备")

    equipment_bought = 0
    errors = []
    for i, (sid, label) in targets.items():
        rec = records[i]
        key = slot_key(rec, i)
        if rec.get("BuyCount") or key in guard.skipped:
            continue
        previous = next((p for p in guard.pending if p.key == key), None)
        if previous and previous.reason == "unknown":
            continue
        price = gold_price(rec)
        gold = gold_balance(getattr(c, "account_state", None))
        owner = previous.source if previous else source
        if price and gold is not None and gold < price:
            guard.retain(Pending(key, owner, sid, label, price, "gold"))
            continue
        if source == "auto" and previous and previous.reason != "retry" and not previous.affordable(gold):
            continue
        task_step(f"购买第 {i + 1} 档")
        payload = _buy_payload(c, rec)
        try:
            response = c.call("StoreHandler.BuyCommodity", payload)
        except (DuplicateLoginError, TaskDeferred, WaitCancelled):
            raise
        except GameMessage as message:
            # 余额或旧版价格表缺失时，仍以游戏明确的裁决为准。
            shortage = re.search(r"notenoughgold|goldnotenough|insufficientgold|金币不足",
                                 re.sub(r"[\s_-]", "", message.msg), re.I)
            guard.retain(Pending(key, owner, sid, label, price, "gold" if shortage else "rejected", gold))
            errors.append(f"第 {i + 1} 档({label})购买失败：{message.msg}")
            continue
        except Exception:
            # 请求可能已经在游戏侧成功，禁止两个入口按旧快照重买或换货。
            guard.retain(Pending(key, owner, sid, label, price, "unknown"))
            raise
        guard.purchased(key)
        if sid is None:
            equipment_bought += 1
        else:
            _collect_items((response.get("Drop") or {}).get("Items", []), counter)
    return equipment_bought, errors


def _equipment_matches_in_shelf(records: list, scheme: dict | None) -> list[dict]:
    """返回当前秘密商店货架中命中方案的 85 级传说装备卡片。"""
    if not isinstance(scheme, dict):
        return []
    matches = []
    for idx, rec in enumerate(records):
        if rec.get("BuyCount"):
            continue
        equip = _record_equipment(rec)
        if equip is None or not _is_level_85_legendary(equip):
            continue
        if equipment_matches_filter_scheme(equip, scheme):
            card = parse_equipment(equip)
            card["index"] = idx
            matches.append(card)
    return matches


def shop_reset(c: GameClient, use_gold: bool, auto_buy_sids: list,
               equipment_scheme: dict | None = None, *, guard: ShopGuard | None = None) -> dict:
    """主动刷新。先补购当前货架，实际换货成功才计一次刷新。"""
    guard = guard or ShopGuard()
    state = getattr(c, "account_state", None) or {}
    records = secret_shop_records(state)
    wanted = {str(sid) for sid in (auto_buy_sids or [])}
    counter = {}
    _, errors = _buy_from_shelf(c, records, wanted, counter, guard, "manual")
    result = {"ok": True, "refreshed": False, "records": records, "bought": counter,
              "preBoughtLines": [f"补购 {_fmt_items(counter)}"] if counter else [],
              "boughtLines": [], "buyErrors": errors, "legendaries": [], "legendaryMatches": []}
    if guard.pending:
        return {**result, "hold": guard.view(state)}

    task_step("刷新货架")
    try:
        res = c.call("StoreHandler.ResetRandomStore",
                     c._auth_data({"StoreID": SECRET_STORE_ID, "IsUseGold": 1 if use_gold else 0}))
    except GameMessage as m:
        return {**result, "ok": False, "error": m.msg}

    guard.refresh()
    records = [r for r in res.get("Records", []) if r.get("Store") == SECRET_STORE_ID]
    result.update(refreshed=True, records=records)
    fresh = {}
    _, errors = _buy_from_shelf(c, records, wanted, fresh, guard, "manual")
    for sid, count in fresh.items():
        counter[sid] = counter.get(sid, 0) + count
    result.update(buyErrors=errors, boughtLines=[f"购买 {_fmt_items(fresh)}"] if fresh else [])
    if guard.pending:
        result["hold"] = guard.view(state)
    for idx, rec in enumerate(records):
        equip = _record_equipment(rec)
        if rec.get("BuyCount") or equip is None:
            continue
        try:
            if not _is_level_85_legendary(equip):
                continue
        except UnknownEquipmentError as e:
            return {**result, "ok": False, "error":
                    f"货架第 {idx + 1} 档装备 StaticID={e.static_id} 不在图鉴数据中，"
                    f"无法判定是否为85级传说，已中止本次刷新——请补充 backend/equip_ref.json"}
        card = parse_equipment(equip)
        card["index"] = idx
        result["legendaries"].append(card)
        if isinstance(equipment_scheme, dict) and equipment_matches_filter_scheme(equip, equipment_scheme):
            result["legendaryMatches"].append(card)
    return result


def shop_buy_index(c: GameClient, records: list, index: int) -> dict:
    """按 index 购买缓存货架里的某一档（用于传说装备手动购买）。"""
    if not records or index < 0 or index >= len(records):
        return {"ok": False, "detail": "货架已失效，请重新刷新"}
    rec = records[index]
    payload = c._auth_data({
        "Record": _to_send_format(rec), "Count": 1, "ItemIndex": -1,
        "Platform": "WebGLPlayer", "LoginType": "Erolabs",
        "NewErolabs": 0, "SelectRoleID": "",
    })
    try:
        res = c.call("StoreHandler.BuyCommodity", payload)
    except GameMessage as m:
        return {"ok": False, "detail": f"购买失败：{m.msg}"}
    # 装备档：给出品阶+套装描述；道具档：物品名
    equip = _record_equipment(rec)
    if equip is not None:
        card = parse_equipment(equip)
        name = f"{card['tierName']}·{card['setCN']}装备({card['staticID']})"
    else:
        counter: dict = {}
        _collect_items((res.get("Drop", {}) or {}).get("Items", []), counter)
        name = _fmt_items(counter)
    return {"ok": True, "detail": f"购买了 {name}", "name": name}


def _star_source_refresh_result(res: dict, scheme: dict) -> dict:
    """解析星源商店刷新响应，并按装备过滤方案检查本轮新装备。"""
    data = res.get("Data") if isinstance(res.get("Data"), dict) else res
    drops = data.get("CustomEquipDropList") or []
    cards = []
    matches = []
    for shop_index, drop in enumerate(drops):
        equip = (drop or {}).get("Equipment") if isinstance(drop, dict) else None
        if not isinstance(equip, dict):
            continue
        card = parse_equipment(equip)
        # DropIndex is always 0 in the real response. StoreHandler.BuyCommodity
        # instead expects the equipment's position in CustomEquipDropList.
        card["shopIndex"] = shop_index
        cards.append(card)
        if equipment_matches_filter_scheme(equip, scheme):
            matches.append(card)
    return {
        "ok": True,
        "cards": cards,
        "matches": matches,
        "refreshCount": data.get("RefreshCount"),
        "revertTime": data.get("RevertTime"),
    }


def star_source_query(c: GameClient) -> dict:
    """进入星源商店以同步跨日次数；Query 返回的历史货架不参与筛选。"""
    try:
        res = c.call(
            "CustomEquipHandler.Query",
            c._auth_data({"CommodityID": STAR_SOURCE_COMMODITY_ID}),
        )
    except GameMessage as m:
        return {
            "ok": False, "error": m.msg, "refreshCount": None,
        }
    data = res.get("Data") if isinstance(res.get("Data"), dict) else res
    return {
        "ok": True,
        "refreshCount": data.get("RefreshCount"),
        "revertTime": data.get("RevertTime"),
    }


def star_source_refresh(c: GameClient, scheme: dict) -> dict:
    """刷新一次星源商店，并按装备过滤方案返回本轮命中的装备。"""
    try:
        res = c.call(
            "CustomEquipHandler.RefreshEquip",
            c._auth_data({"CommodityID": STAR_SOURCE_COMMODITY_ID}),
        )
    except GameMessage as m:
        return {
            "ok": False, "error": m.msg, "cards": [], "matches": [],
            "refreshCount": None,
        }

    return _star_source_refresh_result(res, scheme)


def star_source_buy(c: GameClient, shop_index: int) -> dict:
    """Buy one item from the current star-source shelf by its zero-based index."""
    if isinstance(shop_index, bool) or not isinstance(shop_index, int) or not 0 <= shop_index < 3:
        return {"ok": False, "detail": "购买失败：装备位置无效"}

    state = c.account_state or {}
    records = (state.get("StoreRecordContainer") or {}).get("Records") or []
    record = next(
        (item for item in records if item.get("StaticID") == STAR_SOURCE_COMMODITY_ID),
        None,
    )
    if record is None:
        # The official client also creates an empty CommodityRecord locally
        # when this static shelf has never been purchased on the account.
        record = _synth_record(STAR_SOURCE_COMMODITY_ID, STAR_SOURCE_STORE_ID)

    try:
        response = c.call(
            "StoreHandler.BuyCommodity",
            _buy_payload(c, record, 1, {"ItemIndex": shop_index}),
        )
    except GameMessage as message:
        return {"ok": False, "detail": f"购买失败：{message.msg}"}

    spent: dict = {}
    _collect_items(response.get("CostItems", []), spent)
    detail = "购买成功"
    if spent:
        detail += f"，花费 {_fmt_items(spent)}"
    return {"ok": True, "detail": detail, "shopIndex": shop_index}


# ============ 装备活动（定制装备） ============
def _customized_equip_payload(response: dict) -> tuple[dict, dict]:
    """返回 (响应主体, CustomizedEquipData)，兼容查询与操作接口的两种包裹结构。"""
    payload = response.get("Data") if isinstance(response.get("Data"), dict) else response
    customized = payload.get("CustomizedEquipData") if isinstance(payload.get("CustomizedEquipData"), dict) else payload
    return payload, customized


def _customized_equip_state(response: dict, scheme: dict | None = None) -> dict:
    payload, customized = _customized_equip_payload(response)
    equip = customized.get("CustomizedEquip") if isinstance(customized.get("CustomizedEquip"), dict) else {}
    static_id = str(equip.get("StaticID") or "")
    slot = (_equip_ref().get(static_id) or {}).get("slot") if static_id else None
    set_id = str(equip.get("Set") or "")
    main = str(customized.get("MainProp") or "")
    if not main or main == "None":
        main = str((equip.get("MainProp") or {}).get("PropertyType") or "")
        if main == "HP" and not static_id:
            main = ""

    current_card = None
    if static_id:
        current_card = parse_equipment(equip)
        if not current_card.get("img"):
            current_card["img"] = _customized_equip_image(set_id, slot)
        if not (equip.get("MainProp") or {}).get("PropertyType"):
            current_card["mainProp"] = {"type": "", "label": "尚未选择", "text": "—"}

    copy_props = customized.get("SubPropsCopy")
    candidate_card = None
    candidate_equip = None
    if static_id and isinstance(copy_props, dict) and copy_props.get("SourceValues"):
        candidate_equip = {**equip, "SubProps": copy_props}
        candidate_card = parse_equipment(candidate_equip)
        if not candidate_card.get("img"):
            candidate_card["img"] = _customized_equip_image(set_id, slot)

    evaluated_equip = candidate_equip
    # 初次 RefreshSubProp 会直接生成当前副属性，不产生 SubPropsCopy。
    if evaluated_equip is None and (equip.get("SubProps") or {}).get("SourceValues"):
        evaluated_equip = equip
    matches = bool(
        evaluated_equip is not None
        and isinstance(scheme, dict)
        and equipment_matches_filter_scheme(evaluated_equip, scheme)
    )

    costs = []
    for entry in payload.get("CostItems") or []:
        item = entry.get("Item") if isinstance(entry, dict) else None
        if not isinstance(item, dict):
            continue
        costs.append({"staticID": item.get("StaticID"), "count": item.get("Count")})

    return {
        "ok": True,
        "stage": str(customized.get("Stage") or ""),
        "set": set_id,
        "setCN": SET_CN.get(set_id, set_id),
        "setIcon": f"/assets/sets/{SET_ICON[set_id]}.png" if set_id in SET_ICON else None,
        "slot": slot,
        "part": CUSTOMIZED_EQUIP_SLOT_TO_PART.get(slot, ""),
        "slotCN": SLOT_CN.get(slot, slot or ""),
        "main": main,
        "currentCard": current_card,
        "candidateCard": candidate_card,
        "card": candidate_card or current_card,
        "hasCandidate": candidate_card is not None,
        "matches": matches,
        "costs": costs,
    }


def _customized_equip_call(
    c: GameClient, route: str, data: dict | None = None, scheme: dict | None = None,
) -> dict:
    try:
        response = c.call(route, c._auth_data(data or {}))
    except GameMessage as message:
        return {"ok": False, "error": message.msg}
    return _customized_equip_state(response, scheme)


def customized_equip_query(c: GameClient, scheme: dict | None = None) -> dict:
    return _customized_equip_call(
        c, "CustomizedEquipHandler.QueryCustomizedEquipData", scheme=scheme,
    )


def customized_equip_choose_set(c: GameClient, set_id: str) -> dict:
    if set_id not in SET_CN:
        return {"ok": False, "error": "无效的套装"}
    return _customized_equip_call(c, "CustomizedEquipHandler.ChooseSet", {
        "SetString": set_id, "Part": "Weapon", "MainProp": "None", "IsChangeSubProps": 0,
    })


def customized_equip_choose_part(c: GameClient, part: str) -> dict:
    if part not in CUSTOMIZED_EQUIP_PART_TO_SLOT:
        return {"ok": False, "error": "无效的装备部位"}
    return _customized_equip_call(c, "CustomizedEquipHandler.ChoosePart", {
        "Part": part, "MainProp": "None", "IsChangeSubProps": 0,
    })


def customized_equip_choose_main(c: GameClient, part: str, main_prop: str) -> dict:
    slot = CUSTOMIZED_EQUIP_PART_TO_SLOT.get(part)
    if slot is None or main_prop not in CUSTOMIZED_EQUIP_MAIN_STATS.get(slot, set()):
        return {"ok": False, "error": "当前部位不支持该主属性"}
    return _customized_equip_call(c, "CustomizedEquipHandler.ChooseProp", {
        # 抓包中 ChooseProp 的 Part 固定为 Weapon，实际选择由之前的 ChoosePart 状态决定。
        "Part": "Weapon", "MainProp": main_prop, "IsChangeSubProps": 0,
    })


def customized_equip_reset(c: GameClient, level: str) -> dict:
    reset_flags = {
        "set": {"IsResetSet": 1, "IsResetPart": 0, "IsResetMainProp": 0},
        "part": {"IsResetSet": 0, "IsResetPart": 1, "IsResetMainProp": 0},
        "main": {"IsResetSet": 0, "IsResetPart": 0, "IsResetMainProp": 1},
    }
    if level not in reset_flags:
        return {"ok": False, "error": "无效的重置层级"}
    return _customized_equip_call(
        c, "CustomizedEquipHandler.ResetCustomizedEquipStage", reset_flags[level],
    )


def customized_equip_refresh(c: GameClient, scheme: dict) -> dict:
    if not isinstance(scheme, dict):
        return {"ok": False, "error": "筛选方案格式无效"}
    return _customized_equip_call(c, "CustomizedEquipHandler.RefreshSubProp", scheme=scheme)


def customized_equip_choose_sub(c: GameClient, accept: bool) -> dict:
    return _customized_equip_call(c, "CustomizedEquipHandler.ChooseSubProp", {
        "Part": "Weapon", "MainProp": "None", "IsChangeSubProps": int(bool(accept)),
    })


def customized_equip_reward(c: GameClient) -> dict:
    """领取当前定制装备，并由响应中的 Stage=Rewarded 标记为已领取。"""
    return _customized_equip_call(c, "CustomizedEquipHandler.RewardEquip")


def task_shop_free(c: GameClient, params: dict | None = None, runtime: dict | None = None) -> dict:
    """先处理当前货架，仅在免费额度到期时刷新并处理新货架。"""
    wanted, equipment_scheme, equipment_mode = shop_free_options(params)
    runtime = runtime if runtime is not None else {}
    guard = runtime.setdefault("guard", ShopGuard())
    was_pending = bool(guard.pending)
    state = c.account_state or {}
    next_free = secret_shop_next_free(state)
    if next_free is None:
        # 无服务器时间戳时仍遵守账号上一次免费刷新的本地兜底时间。
        refresh_due = int(time.time() * 1000) >= (runtime or {}).get("fallbackNextMs", 0)
    else:
        refresh_due = game_clock.now_ms(c) >= next_free

    counter: dict = {}
    errors = []
    equipment_bought = 0
    legendary_matches = []
    records = secret_shop_records(state)
    note = ""
    refreshed = False

    def buy_targets(shelf):
        nonlocal equipment_bought
        bought, buy_errors = _buy_from_shelf(
            c, shelf, wanted, counter, guard, "auto",
            auto_equipment=equipment_scheme if equipment_mode == "auto" else None)
        equipment_bought += bought
        errors.extend(buy_errors)

    try:
        buy_targets(records)
        attempted = refresh_due and not guard.pending
        if attempted:
            task_step("免费刷新货架")
            try:
                res = c.call("StoreHandler.ResetRandomStore",
                             c._auth_data({"StoreID": SECRET_STORE_ID, "IsUseGold": 0}))
            except GameMessage as m:
                # 游戏客户端可能已经刷新过。保留当前购买结果，避免重复购买。
                if "cantreset" not in m.msg.replace(" ", "").lower():
                    raise
            else:
                refreshed = True
                guard.refresh()
                records = [r for r in res.get("Records", []) if r.get("Store") == SECRET_STORE_ID]
                if res.get("CostItems"):
                    note = "（注意：本次刷新产生了扣费）"
                buy_targets(records)

        # 仅展示仍可手动购买的最终货架，索引必须和缓存的 records 一致。
        if equipment_mode == "display" and isinstance(equipment_scheme, dict):
            legendary_matches = _equipment_matches_in_shelf(records, equipment_scheme)
    except UnknownEquipmentError as error:
        return {"ok": False,
                "error": f"装备 StaticID={error.static_id} 不在图鉴数据中，无法判定是否为85级传说",
                "bought": counter, "boughtLines": [], "legendaryMatches": [], "records": records,
                "detail": "装备筛选失败"}

    lines = []
    if counter:
        action = "补购" if was_pending and not refreshed else "购买"
        lines.append(f"{action} {_fmt_items(counter)}{note}")
    elif refreshed and not guard.pending and not errors and not equipment_bought:
        lines.append(f"本次无可购买的目标道具{note}")
    lines.extend(errors)
    if equipment_bought:
        lines.append(f"自动购买 {equipment_bought} 件85级传说装备{note if not counter else ''}")
    hold = guard.view(state)
    if hold:
        lines.append(hold["message"])
    elif was_pending and not lines:
        lines.append("当前货架已无待购商品")
    if attempted and not refreshed and lines:
        lines.append("免费刷新冷却中（服务器：CantReset），本轮跳过")
    if legendary_matches:
        lines.append(f"命中 {len(legendary_matches)} 件85级传说装备，等待查看")
    return {"ok": True, "skipped": not lines, "lines": lines, "detail": "；".join(lines),
            "records": records, "refreshAttempted": attempted, "refreshed": refreshed, "hold": hold,
            "equipmentMode": equipment_mode, "legendaryMatches": legendary_matches,
            "legendaries": legendary_matches}


# ============ 商店购买（静态货架） ============
# 与秘密商店不同：这些货架是**静态档位**，商品内容不随机，所以账号快照里的
# 记录(StoreRecordContainer)只带购买计数、不带 DropResult —— "这档卖什么/多少钱"
# 全在客户端静态表里，流量里看不到。故本模块的货架 = 四个来源合并：
#   ① backend/commodity_names.json —— 官方档位名，提供"叫什么"
#   ② backend/commodity_catalog.json —— 从 sd_Commodity.txt 自动生成的限购周期与次数
#   ③ COMMODITY_PRICE —— 实抓/官方表验证过的价格与产出
#   ④ 账号快照的 StoreRecordContainer.Records —— 提供购买必需的 `_id` 与已购次数
# ⚠️ 缺 ③ 的档位一律**不可选**：商店里有整套角色降临礼包（loc 标"每个帐号只能购买
# 1次""无法于招募中获得"），极可能是真钱 IAP 档，价格未知就点下去风险不可控。
BUY_STORES = [
    {"id": "VIPGift", "name": "VIP 礼包", "currency": "1"},
    {"id": "FriendShip", "name": "友情", "currency": "24"},
    {"id": "MedalHonor", "name": "荣誉勋章", "currency": "26"},
    {"id": "Normal", "name": "一般", "currency": "25"},
    {"id": "OathCertificate", "name": "誓约之证", "currency": "22"},
]

# 货架白名单（用户定：只放这些档，其余不进 UI）。
#   cost: (货币StaticID, 单价)    gain: [(产出StaticID, 单份数量)]
# 限购规则不在这里维护，统一读取自动生成的 commodity_catalog.json。
# 原有价格与产出来自 game.ero-labs.tech_buy.har 实抓（2026-07-29）：
# 每条都是"请求 Count=N → 响应 CostItems/Drop"换算出的单份值，MedalHonor2 是
# Count=3 花 90 得 120能源 → 单价 30、单份 40。
# 新增星源粉末/誓约之证档位直接读取并核对 sd_Commodity.txt 的价格与产出字段。
# 新增友情商品由 2026-10-28 的两次抓包验证，并与 sd_Commodity.txt 交叉确认。
# ⚠️ VIPQuick4 未实抓，价格按用户确认"与前三个同价"、产出按"比 3 多五张快速战斗券"。
COMMODITY_PRICE = {
    "VIPGIFT_VIPQuick1": {"cost": ("1", 500), "gain": [("110", 10), ("3", 30)]},
    "VIPGIFT_VIPQuick2": {"cost": ("1", 500), "gain": [("110", 15), ("3", 30)]},
    "VIPGIFT_VIPQuick3": {"cost": ("1", 500), "gain": [("110", 20), ("3", 30)]},
    "VIPGIFT_VIPQuick4": {"cost": ("1", 500), "gain": [("110", 25), ("3", 30)]},
    "FriendShip3": {"cost": ("24", 100), "gain": [("3", 40)]},
    "FriendShip4": {"cost": ("24", 100), "gain": [("4", 5)]},
    "FriendShip5": {"cost": ("24", 1000), "gain": [("102", 1)]},
    "FriendShip6": {"cost": ("24", 100), "gain": [("72", 20)]},
    "FriendShip7": {"cost": ("24", 100), "gain": [("73", 20)]},
    "FriendShip10": {"cost": ("24", 1000), "gain": [("1", 100000)]},
    "FriendShip11": {"cost": ("24", 100), "gain": [("110", 5)]},
    "FriendShip12": {"cost": ("24", 1000), "gain": [("77", 1)]},
    "MedalHonor2": {"cost": ("26", 30), "gain": [("3", 40)]},
    # MedalHonor1 = 技能模块，价格与产出已经由 sd_Commodity.txt 交叉确认。
    # name: loc 未收录该档时的显示名（我们自己起的标签，非官方文案）。
    "MedalHonor1": {"cost": ("26", 150), "gain": [("34", 1)], "name": "技能模块"},
    # 以下档位来自 sd_Commodity.txt，并由 game.ero-labs.art-buycommodity.har 验证购买结构。
    "Normal22": {"cost": ("25", 10000), "gain": [("B057", 1)]},
    "OathCertificate3": {"cost": ("22", 15), "gain": [("34", 1)]},
    "OathCertificate12": {"cost": ("22", 12), "gain": [("B057", 1)]},
    "OathCertificate5": {"cost": ("22", 4), "gain": [("AC01", 1)]},
    "OathCertificate6": {"cost": ("22", 12), "gain": [("AC02", 1)]},
    "OathCertificate7": {"cost": ("22", 3), "gain": [("EC41", 1)]},
    "OathCertificate8": {"cost": ("22", 9), "gain": [("EC42", 1)]},
    "OathCertificate9": {"cost": ("22", 3), "gain": [("EC51", 1)]},
    "OathCertificate10": {"cost": ("22", 9), "gain": [("EC52", 1)]},
}

# 每家商店要显示的档位与顺序（白名单，用户定）
STORE_GOODS = {
    "VIPGift": ["VIPGIFT_VIPQuick1", "VIPGIFT_VIPQuick2",
                "VIPGIFT_VIPQuick3", "VIPGIFT_VIPQuick4"],
    "FriendShip": ["FriendShip3", "FriendShip4", "FriendShip11", "FriendShip10",
                   "FriendShip12", "FriendShip6", "FriendShip7", "FriendShip5"],
    "MedalHonor": ["MedalHonor1", "MedalHonor2"],
    "Normal": ["Normal22"],
    "OathCertificate": ["OathCertificate3", "OathCertificate12",
                        "OathCertificate5", "OathCertificate6",
                        "OathCertificate7", "OathCertificate8",
                        "OathCertificate9", "OathCertificate10"],
}

# 卡片上要不要单独列"礼包内容"。只有 VIP 礼包需要——它的档名是礼包名（"VIP快速战斗
# 应援2"），看不出给什么；友情/荣誉勋章的档名本身就是官方写的产出描述（"40点能源"
# "10万金币"），再列一行是重复（用户定）。
STORE_SHOW_GAIN = {"VIPGift"}

# 账号快照里没有该档记录时的提示（不同商店原因不同）：
# VIP 礼包有 VIP 等级门槛（loc UI_VIPGIFT_VIPLess="须达到VIP{0}才可购买!"），
# 其余静态货架没有记录时通常只是"还没生成"，仍然尝试购买并由服务器裁决。
NO_RECORD_HINT = {
    "VIPGift": "账号上找不到该礼包，可能是 VIP 等级不足",
    "FriendShip": "账号上还没有该档记录，可直接尝试购买",
    "MedalHonor": "账号上还没有该档记录，可直接尝试购买",
}

_COMMODITY_NAMES = None
_COMMODITY_CATALOG = None


def _commodity_names() -> dict:
    return _COMMODITY_NAMES if _COMMODITY_NAMES is not None else resources.read_json("backend/commodity_names.json", {})


def _commodity_catalog() -> dict:
    if _COMMODITY_CATALOG is not None:
        return _COMMODITY_CATALOG
    return resources.read_json("backend/commodity_catalog.json", {}).get("commodities", {})


def _gain_text(gain: list) -> str:
    return "、".join(f"{cnt}{item_name(sid)}" for sid, cnt in gain)


# 服务器下发记录里"从未购买"的时间戳（C# DateTime.MinValue）。合成记录时照用，
# 与真实记录的字节形态一致（_to_send_format 会转成 "0001/1/1 0:0:0"）。
_NEVER_MS = -62135596800000


def _store_of(sid: str) -> str:
    """档位 StaticID -> 所属商店（白名单反查）。"""
    for store, ids in STORE_GOODS.items():
        if sid in ids:
            return store
    raise GameError(f"档位 {sid} 不在货架白名单内")


def _synth_record(sid: str, store: str) -> dict:
    """给账号快照里还没有的档位合成一条初始货架记录。

    为什么需要：购买请求必须回传整条 Record，而 `StoreRecordContainer` 只包含
    "服务器已经为该账号建过"的档位——实测同一账号 LV41 快照里 FriendShip 只有 3 档，
    但游戏内 10万金币 那档明明可买（用户报的 bug）。客户端打开商店界面不发任何请求，
    说明它是**用静态表 + 默认值自己拼记录**发出去的，我们照做。
    `_id` 留空串（服务器按 StaticID+Store 定位/建档），计数归零、时间取 MinValue。
    """
    return {
        "_id": "", "StaticID": sid, "Store": store,
        "BuyCount": 0, "FreeBuyCount": 0, "GuaranteedCount": 0,
        "SummonRoleID": "", "SummonRoleIDs": [],
        "LastBuyTime": {"$date": _NEVER_MS},
        "LastResetTime": {"$date": _NEVER_MS},
    }


def store_shelves(state: dict) -> list[dict]:
    """静态商店货架（白名单档位 × 账号快照）。供前端渲染卡片。

    每档：{id, name, tip, icon, gainText, cost:{item,name,count}, resetType,
           bought, limit, remain, lastResetTime, hasRecord, hint}
    货架档位由 STORE_GOODS 白名单固定（用户只要这些档），所以每档都有价格与产出。
    **不返回"能否购买"的判断**——用户定：售罄/快照缺记录都照发请求，由服务器裁决，
    把它的原话显示出来。本地拦人只会像 FriendShip10 那样误判（快照没记录≠不能买）。
    """
    recs: dict[str, dict] = {}
    for r in (state or {}).get("StoreRecordContainer", {}).get("Records", []):
        sid = r.get("StaticID")
        if sid:
            recs[str(sid)] = r

    catalog = _commodity_names()
    rules = _commodity_catalog()
    out = []
    for store in BUY_STORES:
        goods = []
        for sid in STORE_GOODS.get(store["id"], []):
            meta = catalog.get(sid, {})
            rule = rules.get(sid)
            if not isinstance(rule, dict) or rule.get("store") != store["id"]:
                raise GameError(f"商品 {sid} 的官方限购规则缺失或商店不匹配")
            price = COMMODITY_PRICE[sid]
            rec = recs.get(sid)
            gain = price["gain"]
            limit = rule.get("limit")
            bought = int((rec or {}).get("BuyCount") or 0)

            goods.append({
                "id": sid,
                # 优先官方 loc 名，其次我们的显式标签，最后退化成产出描述
                "name": meta.get("name") or price.get("name") or _gain_text(gain),
                "tip": meta.get("tip", ""),
                "icon": gain[0][0],
                # 只有需要单独展示内容的商店才给 gainText（见 STORE_SHOW_GAIN）
                "gainText": (_gain_text(gain) if store["id"] in STORE_SHOW_GAIN else ""),
                "cost": {"item": price["cost"][0],
                         "name": item_name(price["cost"][0]),
                         "count": price["cost"][1]},
                "bought": bought,
                "limit": limit,
                "resetType": rule.get("resetType"),
                "lastResetTime": _ms((rec or {}).get("LastResetTime")),
                # 剩余可购次数（游戏内"购买 N/M"的 N 是**剩余**而非已买，用户确认）
                "remain": (max(0, limit - bought) if limit is not None else None),
                "hasRecord": rec is not None,
                # 卡片一律可点：售罄/缺记录都照发请求，由服务器裁决并把它的原话显示出来
                # （用户定：不靠本地判断拦人，避免像 10万金币 那样误判成不可买）
                "hint": ("" if rec is not None or store["id"] != "VIPGift"
                         else NO_RECORD_HINT["VIPGift"]),
            })
        out.append({**store, "currencyName": item_name(store["currency"]),
                    "goods": goods})
    return out


def store_buy(c: GameClient, picks: list[dict]) -> dict:
    """按前端选择批量购买。picks = [{"id": 档位StaticID, "count": 份数}]。

    逐档独立处理：某档失败（缺货币/超限购）只记一条错误，不影响其余档——已经花掉
    货币买到的东西不能因为后面一档报错就从结果里消失（同 _buy_from_shelf 的教训）。
    """
    state = c.account_state or {}
    recs = {str(r.get("StaticID")): r
            for r in state.get("StoreRecordContainer", {}).get("Records", [])
            if r.get("StaticID")}

    got: dict = {}
    spent: dict = {}
    lines: list[str] = []
    errors: list[str] = []
    done = 0
    for pick in picks or []:
        sid = str(pick.get("id") or "")
        count = max(1, int(pick.get("count") or 1))
        meta = _commodity_names().get(sid, {})
        price = COMMODITY_PRICE.get(sid, {})
        name = meta.get("name") or price.get("name") or (
            _gain_text(price.get("gain") or []) if price else sid
        )

        if sid not in COMMODITY_PRICE:
            errors.append(f"{name}：不在货架白名单内，已跳过")
            continue
        # 快照缺记录时用合成记录尝试（见 _synth_record）；服务器不认就报它的原话
        rec = recs.get(sid) or _synth_record(sid, _store_of(sid))
        try:
            res = c.call("StoreHandler.BuyCommodity", _buy_payload(c, rec, count))
        except GameMessage as m:
            errors.append(f"{name}：购买失败（{m.msg}）")
            continue
        _collect_items((res.get("Drop", {}) or {}).get("Items", []), got)
        _collect_items(res.get("CostItems", []), spent)
        done += 1

    if got:
        line = f"购买 {done} 档：获得 {_fmt_items(got)}"
        if spent:
            line += f"，花费 {_fmt_items(spent)}"
        lines.append(line)
    elif not errors:
        lines.append("没有选择任何可购买的商品")
    lines.extend(errors)
    return {
        "ok": not errors or done > 0,
        "lines": lines,
        "detail": "；".join(lines),
        "bought": got,
        "spent": spent,
        "errors": errors,
    }


# ============ 虚拟幻境（Abyss）快速扫荡 ============
# 官方名"虚拟幻境" = 场景族 Abyss_N（loc T_Chapter_Name_Abyss）；扫荡 route
# SceneHandler.PurityScene，消耗意识同步器(StaticID 39)、产出星源粉末(25)+金币(1)。
# loc T_GuidePage_Content_CombatContent08：「根据虚拟幻境完成的层数，可获得的奖励也会
# 逐步增加。使用快速扫荡功能时，会消耗你持有的意识同步器」——消耗量=当前持有量，
# 请求体里没有数量字段，由服务器结算（实抓：持有 3 个 → CostItems 3 个、余额归 0）。
_ABYSS_RE = re.compile(r"^Abyss_(\d+)$")
# 虚构深渊与虚拟幻境是两个独立玩法，不能将 Abyss_N 当作战斗关卡兼容。
_ABYSS_BATTLE_RE = re.compile(r"^MysteriousRealm_(\d+)$")
ABYSS_REWARD_QUEST_IDS = tuple(f"FantasyStar{index}" for index in range(1, 11))
# 门槛层数（用户定）：不到这一层不扫，免得把同步器浪费在低层低产出上
ABYSS_MIN_FLOOR = 80
SYNC_ITEM_SID = "39"          # 意识同步器
ABYSS_SWEEP_ROUTE = "SceneHandler.PurityScene"


def abyss_claim_rewards(c: GameClient) -> dict:
    """Batch the finished FantasyStar stages, matching the client's reward button."""
    return _claim_score_rewards(c, "虚构深渊", ABYSS_REWARD_QUEST_IDS, score_label="星数")


def _abyss_scene_records(state: dict | None, *, now=None) -> dict[str, dict]:
    """Select open stages, including a first attempt without a saved SceneData.

    Scene.PreScene names the required cleared stage. Missing SceneData uses the
    client's observed first-attempt defaults; it is not persisted until settlement.
    """
    if not state:
        return {}
    from .abyss_state import activity_open, metadata

    records = {}
    for scene in (state or {}).get("SceneDataContainer", {}).get("Scenes", []):
        if isinstance(scene, dict) and scene.get("StaticID"):
            records.setdefault(str(scene["StaticID"]), scene)
    cleared = {sid for sid, scene in records.items()
               if isinstance(scene.get("Stars"), list) and scene["Stars"] and scene["Stars"][0]}
    tables = metadata()["tables"]
    now = time.time() if now is None else now
    result = {}
    for sid, definition in tables["Scene"].items():
        if not _ABYSS_BATTLE_RE.fullmatch(sid) or not tables["Fantasy"].get(sid):
            continue
        prerequisites = str(definition.get("PreScene") or "").split("~")
        if sid not in records and any(pre and pre not in cleared for pre in prerequisites):
            continue
        if not all(activity_open(identifier, state, now=now, tables=tables)
                   for identifier in str(definition.get("ActivityIDs") or "").split("~")):
            continue
        if not any(all(activity_open(identifier, state, now=now, tables=tables)
                       for identifier in row["ActivityIDs"]) for row in tables["Fantasy"][sid]):
            continue
        result[sid] = records.get(sid) or {"StaticID": sid, "Stars": [0, 0, 0], "PassCount": 0}
    return result


def abyss_scenes(state: dict | None, *, now=None) -> list[dict]:
    """Return current Fictional Abyss stages allowed by progress and activity."""
    result = []
    for sid, scene in _abyss_scene_records(state, now=now).items():
        floor = int(_ABYSS_BATTLE_RE.fullmatch(sid).group(1))
        stars = scene.get("Stars")
        result.append({
            "id": sid,
            "floor": floor,
            "name": f"第 {floor} 关",
            "stars": list(stars) if isinstance(stars, list) else [],
            "passCount": int(scene.get("PassCount") or 0),
            "cleared": bool(stars and stars[0]),
        })
    return sorted(result, key=lambda scene: scene["floor"])


def abyss_scene_effects(state: dict, scene_id: str, *, now=None) -> dict:
    """Describe the two waves using the same active Fantasy row as battle."""
    from .abyss_state import fantasy_config

    fantasy = fantasy_config(scene_id, state, now=now)
    result = {}
    for index, wave in enumerate(("upper", "lower")):
        buffs = fantasy["Waves"][index].get("Buffs") or {}
        groups = {}
        for source, group in (("Bs", "bonuses"), ("DBs", "restrictions")):
            groups[group] = []
            for buff in buffs.get(source) or []:
                identifier = buff["B"]
                description = _localized_text(f"T_Status_Description_{identifier}")
                groups[group].append({"id": identifier,
                                      "description": description or "效果说明暂缺",
                                      "descriptionMissing": description is None})
        result[wave] = groups
    return result


def abyss_role_briefs(state: dict | None) -> list[dict]:
    """Project warehouse roles for the Abyss team picker.

    ``roleId`` is the per-instance database id used by RolePosMap and battle
    payloads.  ``staticId`` is kept separately for avatar/name lookup; using it as
    the reference would be ambiguous for accounts owning duplicate instances.
    """
    result = []
    roles = (state or {}).get("RoleDataContainer", {}).get("Roles", [])
    for role in roles:
        if not isinstance(role, dict):
            continue
        role_id = _oid(role.get("_id"))
        static_id = str(role.get("StaticID") or "")
        if not role_id or not static_id:
            continue
        skills = []
        for skill in (role.get("Skills") or {}).get("Skills", []):
            if isinstance(skill, dict) and skill.get("StaticID"):
                skills.append({"staticId": str(skill["StaticID"]),
                               "level": int(skill.get("Level") or 0)})
        result.append({
            "roleId": str(role_id),
            "staticId": static_id,
            "name": item_name(static_id),
            "level": role.get("LV"),
            "star": role.get("Star"),
            "imprint": role.get("ImprintLV"),
            "awaken": role.get("AwakenLV"),
            "skills": skills,
        })
    result.sort(key=lambda row: (-int(row.get("star") or 0),
                                 -int(row.get("level") or 0), row["staticId"], row["roleId"]))
    return result


def normalize_abyss_config(state: dict | None, scene_id, waves, *, now=None) -> dict:
    """Validate and normalize the two-wave Abyss team configuration."""
    scene_id = str(scene_id or "").strip()
    scene = next((s for s in abyss_scenes(state, now=now) if s["id"] == scene_id), None)
    if scene is None:
        raise GameError("请选择账号已解锁的虚构深渊关卡")

    if isinstance(waves, dict):
        source = [waves.get("upper"), waves.get("lower")]
    elif isinstance(waves, list):
        source = list(waves[:2])
    else:
        raise GameError("上下半队伍配置格式无效")
    if len(source) != 2:
        raise GameError("虚构深渊必须配置上半和下半两队")

    by_id = {
        str(_oid(role.get("_id"))): role
        for role in ((state or {}).get("RoleDataContainer", {}).get("Roles", []))
        if isinstance(role, dict) and _oid(role.get("_id"))
    }
    by_static: dict[str, list[str]] = {}
    for role_id, role in by_id.items():
        by_static.setdefault(str(role.get("StaticID") or ""), []).append(role_id)
    used: set[str] = set()
    normalized = []
    for label, row in zip(("upper", "lower"), source):
        if isinstance(row, dict):
            slots = [row.get(str(i), row.get(i)) for i in range(4)]
        elif isinstance(row, list):
            slots = list(row[:4]) + [None] * max(0, 4 - len(row))
        else:
            slots = [None] * 4
        output = []
        for value in slots[:4]:
            if value in (None, ""):
                output.append(None)
                continue
            if isinstance(value, dict):
                value = value.get("roleId") or value.get("id") or value.get("staticId")
            role_id = str(value)
            # Accept StaticID for convenience when an account has one instance;
            # duplicate instances must use the explicit roleId exposed by options.
            if role_id not in by_id and len(by_static.get(role_id, [])) == 1:
                role_id = by_static[role_id][0]
            if role_id not in by_id:
                raise GameError(f"{label}队伍包含不属于当前账号的角色")
            if role_id in used:
                raise GameError("同一角色不能同时编入上下半")
            used.add(role_id)
            output.append(role_id)
        if not any(output):
            raise GameError(f"{label}队伍至少需要 1 名角色")
        normalized.append(output)
    return {"sceneId": scene_id, "waves": {"upper": normalized[0], "lower": normalized[1]}}


def _item_count(state: dict, sid: str) -> int:
    for it in (state or {}).get("ItemContainer", {}).get("Items", []):
        if str(it.get("StaticID")) == sid:
            return int(it.get("Count") or 0)
    return 0


def abyss_progress(state: dict) -> dict:
    """虚拟幻境进度：已通关最高层 + 该层场景记录 + 意识同步器持有量。

    ⚠️ `SceneDataContainer.Scenes` 里**只有打过的层才有条目**，且已通关的层
    `Stars[0]==1`（两个号实测：LV13 号只有 Abyss_1..3、满级号能扫的 Abyss_80
    都是 Stars[1,0,0]）。故"已通关最高层" = 现存条目中 Stars[0]==1 的最大层号；
    Stars[0] 不为 1 的条目一律不算通关——宁可判低也不误判高，判高会让工具在没
    资格的层上白扔同步器。
    """
    best_floor, best_rec = 0, None
    for s in (state or {}).get("SceneDataContainer", {}).get("Scenes", []):
        m = _ABYSS_RE.match(str(s.get("StaticID", "")))
        if not m:
            continue
        stars = s.get("Stars") or []
        if not (stars and stars[0]):      # 进过但没通关，不计入
            continue
        floor = int(m.group(1))
        if floor > best_floor:
            best_floor, best_rec = floor, s
    return {
        "floor": best_floor,
        "record": best_rec,
        "sync": _item_count(state, SYNC_ITEM_SID),
    }


def task_abyss_sweep(c: GameClient) -> dict:
    """虚拟幻境快速扫荡：背包有意识同步器时，扫荡已通关的最高层。

    扫最高层而非固定第 80 层：奖励随"完成的层数"递增，用已通关的最高层去扫不会
    比第 80 层差；门槛仍是必须已通关 ABYSS_MIN_FLOOR 层。
    """
    state = c.account_state or {}
    prog = abyss_progress(state)
    floor, rec = prog["floor"], prog["record"]

    if floor < ABYSS_MIN_FLOOR:
        cur = f"当前最高 {floor} 层" if floor else "尚无通关记录"
        return {
            "ok": True, "skipped": True,
            "lines": [f"未通关第 {ABYSS_MIN_FLOOR} 层（{cur}），不扫荡以免浪费意识同步器"],
            "detail": f"未通关第 {ABYSS_MIN_FLOOR} 层（{cur}）",
        }
    if prog["sync"] <= 0:
        return {
            "ok": True, "skipped": True,
            "lines": ["没有意识同步器，跳过"],
            "detail": "没有意识同步器",
        }

    try:
        res = c.call(ABYSS_SWEEP_ROUTE, c._auth_data(_to_send_format(rec)))
    except GameMessage as m:
        return {"ok": False, "detail": f"扫荡失败：{m.msg}", "raw": m.msg}

    counter: dict = {}
    _collect_items((res.get("Drop", {}) or {}).get("Items", []), counter)
    cost: dict = {}
    _collect_items(res.get("CostItems", []), cost)
    line = f"第 {floor} 层扫荡：获得 {_fmt_items(counter)}"
    if cost:
        line += f"（消耗 {_fmt_items(cost)}）"
    return {"ok": True, "lines": [line], "detail": line, "raw": res}


def task_abyss_auto(c: GameClient, params: dict | None = None) -> dict:
    """Run the two-wave battle through the client-derived decision engine."""
    # Keep the import local: the executor shares battle snapshot helpers here.
    from .abyss_battle import run_abyss_battle
    from .abyss_state import enabled, metadata
    from . import config

    params = params or {}
    if not enabled(params.get("autoAdvance")):
        return run_abyss_battle(c, params)

    tables = metadata()["tables"]
    sequence = sorted((sid for sid in tables["Scene"]
                       if _ABYSS_BATTLE_RE.fullmatch(sid) and tables["Fantasy"].get(sid)),
                      key=lambda sid: int(_ABYSS_BATTLE_RE.fullmatch(sid).group(1)))
    selected = str(params.get("sceneId") or "")
    if selected not in sequence:
        raise GameError("请选择有效的虚构深渊关卡")
    waves = deepcopy(params.get("waves") or {})
    cancel = params.get("_cancel_event")
    completed, lines = [], []
    last_result = {}
    last_scene_id = ""

    def finish(ok, detail):
        return {**last_result, "ok": ok, "detail": detail, "lines": [*lines, detail],
                "completedScenes": completed, "lastSceneId": last_scene_id}

    for index, scene_id in enumerate(sequence[sequence.index(selected):]):
        label = f"第 {int(_ABYSS_BATTLE_RE.fullmatch(scene_id).group(1))} 关"
        try:
            if cancel is not None and cancel.is_set():
                raise GameError("自动推关已中止")
            if index:
                seconds = config.request_delay_seconds()
                if cancel is not None:
                    if cancel.wait(seconds):
                        raise GameError("自动推关已中止")
                elif seconds:
                    time.sleep(seconds)
            with params.get("_stage_turn", nullcontext)():
                task_step("准备战斗", stage=label)
                game_now = game_clock.now_ms(c) / 1000
                normalized = normalize_abyss_config(c.account_state or {}, scene_id, waves, now=game_now)
                last_scene_id = scene_id
                last_result = run_abyss_battle(c, {**params, **normalized})
                if not last_result.get("ok"):
                    lines.append(f"{label}：战斗失败")
                    return finish(False, f"自动推关已停止：{label}挑战失败，已通关 {len(completed)} 关")
                scene = next((row for row in abyss_scenes(c.account_state or {}, now=game_now)
                              if row["id"] == scene_id), None)
                if not scene or not scene["cleared"]:
                    raise GameError(f"未确认{label}的通关结算")
                completed.append(scene_id)
                lines.append(f"{label}：已通关")
        except WaitCancelled as error:
            return finish(False, f"{error}，已通关 {len(completed)} 关")
        except GameError as error:
            detail = (f"自动推关已中止，已通关 {len(completed)} 关" if cancel is not None and cancel.is_set()
                      else f"自动推关已停止：{label}，{error}")
            return finish(False, detail)
    return finish(True, f"自动推关完成：已通关 {len(completed)} 关，已到达最后一关")


# ============ 每日免费招募（常规招募的免费额度） ============
# 常规招募档 = StoreRecordContainer 里 Store=="Summon" 且 StaticID=="NormalSummon"。
# 基础免费额度加上仍有效的 SummonTimes 状态，再减去 FreeBuyCount。
# 免费批量请求每批最多 10 次；必须确认整批计数和零消耗才能继续。
# ⚠️ 服务器不会因为"免费额度已用"而拒绝请求——额度用完再调同一个 route 就变成花
# 招募契约抽。所以"是否免费"完全靠本地严格判定，判错就是直接扣道具。
SUMMON_STORE_ID = "Summon"
NORMAL_SUMMON_SID = "NormalSummon"


def _summon_record(state: dict):
    for r in (state or {}).get("StoreRecordContainer", {}).get("Records", []):
        if r.get("Store") == SUMMON_STORE_ID and r.get("StaticID") == NORMAL_SUMMON_SID:
            return r
    return None


def free_summon_status(state: dict, runtime: dict | None = None, *, now_ms=None) -> dict:
    from . import gacha
    entry = {"nextMs": None, "ready": False}
    if (runtime or {}).get("pendingSnapshot") == id(state):
        return {**entry, "blocked": "等待登录同步刷新", "waiting": "等待登录同步刷新"}
    rec = _summon_record(state)
    if rec is None:
        return {**entry, "blocked": "账号快照里没有常规招募档位，请刷新后再试"}
    try:
        if not rec.get("_id") or isinstance(rec["_id"], dict) and not rec["_id"].get("$oid"):
            raise GameError("常规招募记录标识未确认，请重新登录同步")
        if "FreeBuyCount" not in rec:
            raise GameError("免费招募已用次数未确认，请重新登录同步")
        pool = gacha.catalog().get("pools", {}).get(NORMAL_SUMMON_SID)
        if not pool:
            raise GameError("常规招募资料缺失，请更新游戏数据")
        quota = gacha.free_quota(state, pool, now_ms=now_ms)
    except GameError as error:
        return {**entry, "blocked": str(error)}
    note = (f"免费招募 {quota['used']}/{quota['total']}，剩余 {quota['remaining']} 次"
            if quota["remaining"] else f"今日免费额度已用尽（{quota['used']} 次）")
    return {**entry, "ready": quota["remaining"] > 0, "note": note, **quota}


def task_free_summon(c: GameClient, params=None, runtime: dict | None = None) -> dict:
    """Use only confirmed free draws, in batches of at most ten."""
    from . import config, gacha
    if runtime is None:
        runtime = getattr(c, "_free_summon_runtime", None)
        if runtime is None:
            runtime = c._free_summon_runtime = {}
    lines, responses, completed = [], [], 0
    while True:
        state = c.account_state or {}
        view = free_summon_status(state, runtime, now_ms=game_clock.now_ms(c))
        if view.get("blocked"):
            return {"ok": bool(view.get("waiting")), "skipped": bool(view.get("waiting")) and not completed,
                    "detail": view["blocked"], "lines": lines, "raw": responses, "retryManaged": True}
        if not view["ready"]:
            detail = (lines[-1] if len(lines) == 1 else f"免费招募完成：共抽取 {completed} 次") if completed else view["note"]
            return {"ok": True, "skipped": completed == 0, "detail": detail,
                    "lines": lines, "raw": responses, "count": completed}
        if completed:
            delay = config.get_request_delay_config()
            seconds = delay.get("ms", 0) / 1000 if delay.get("enabled") else 0
            seconds *= random.uniform(1 - delay.get("jitter", 0) / 100, 1 + delay.get("jitter", 0) / 100)
            if seconds:
                time.sleep(seconds)
                # A bonus may have expired while respecting request pacing.
                view = free_summon_status(state, runtime, now_ms=game_clock.now_ms(c))
                if not view["ready"]:
                    continue
        rec = deepcopy(_summon_record(state))
        count = min(10, view["remaining"])
        pool = gacha.catalog()["pools"][NORMAL_SUMMON_SID]
        # The official spelling is SelcetCostItemID; an empty value leaves
        # settlement to the server, so Count must never exceed the free quota.
        payload = _buy_payload(c, rec, count, {"SelcetCostItemID": ""})
        runtime["pendingSnapshot"] = id(state)
        try:
            res = c.call("StoreHandler.BuyCommodity", payload)
        except (GameMessage, TaskDeferred) as error:
            runtime.pop("pendingSnapshot", None)
            if isinstance(error, TaskDeferred):
                if not completed:
                    raise
                return {"ok": True, "deferred": True, "detail": f"已免费招募 {completed} 次，{error}",
                        "lines": lines, "raw": responses}
            return {"ok": False, "detail": f"免费招募失败：{error.msg}", "lines": lines,
                    "raw": [*responses, error.msg]}
        except Exception as error:
            detail = failure_message("免费招募结果未确认", error) + "，等待登录同步刷新"
            # 有前一批掉落时前端只显示 lines，保留本批的异常提示。
            if lines:
                lines.append(detail)
            return {"ok": False, "detail": detail,
                    "lines": lines, "raw": responses, "retryManaged": True}
        responses.append(res)
        try:
            found = gacha.settle_free(res, pool, rec, count)
        except gacha.Unconfirmed as error:
            return {"ok": False, "detail": f"{error}，等待登录同步刷新",
                    "lines": lines, "raw": responses, "retryManaged": True}
        gacha.record_confirmed_draws(c, pool, res, found)
        c._apply_commodity_record(res)
        game_clock.sync(c, res)
        runtime.pop("pendingSnapshot", None)
        completed += count
        parts = [gacha.result_label(row) for row in found]
        counter = {}
        _collect_items((res.get("Drop") or {}).get("Items", []), counter)
        if counter:
            parts.append(_fmt_items(counter))
        line = f"免费招募（{count} 次）：获得 " + "、".join(parts)
        mileage = res["CommodityRecord"].get("GuaranteedCount")
        if mileage is not None:
            line += f"，保底计数 {mileage}"
        lines.append(line)


# ============ 讨伐扫荡 ============
# 讨伐属性顺序与界面一致。账号快照只会为已解锁关卡生成 Scenes 记录；其中可能包含
# 尚未通关的下一关，仍允许用户选择并交给服务器正常校验、返回错误。
HUNT_ELEMENTS = [
    {"id": "fire", "name": "火", "system": "HuntFire"},
    {"id": "wood", "name": "木", "system": "HuntEarth"},
    {"id": "water", "name": "水", "system": "HuntIce"},
    {"id": "dark", "name": "暗", "system": "HuntDark"},
    {"id": "light", "name": "光", "system": "HuntLight"},
]
_HUNT_RE = re.compile(r"^(Hunt(?:Fire|Earth|Ice|Dark|Light))_(\d+)$")


def hunt_sweep_scenes(state: dict) -> list[dict]:
    """返回账号已解锁的全部讨伐关卡，属性内按关卡号倒序。"""
    by_system: dict[str, list[tuple[int, str]]] = {
        element["system"]: [] for element in HUNT_ELEMENTS
    }
    for scene in (state or {}).get("SceneDataContainer", {}).get("Scenes", []):
        match = _HUNT_RE.match(str(scene.get("StaticID", "")))
        if not match or match.group(1) not in by_system:
            continue
        by_system[match.group(1)].append((int(match.group(2)), match.group(0)))

    result = []
    for element in HUNT_ELEMENTS:
        stages = sorted(by_system[element["system"]], reverse=True)
        result.extend({
            "id": scene_id,
            "system": element["system"],
            "element": element["id"],
            "floor": floor,
            "name": f"关卡{floor}",
        } for floor, scene_id in stages)
    return result


# 保留名称供旧调用方导入；实际选项由 hunt_sweep_scenes 根据账号快照生成。
HUNT_SWEEP_CANDIDATES: list[dict] = []

# 元素扫荡（游戏内“元素探索”，loc: T_Episode_Name_Elf）。账号快照只会为已解锁
# 场景生成 Scenes 记录，因此与讨伐相同，直接从快照读取并按属性、难度拆分展示。
# StaticID: ElfFire_1 初级 / _2 中级 / _3 上级 / _4 地狱级。
ELEMENT_SWEEP_ELEMENTS = [
    {"id": "fire", "name": "火", "system": "ElfFire"},
    {"id": "wood", "name": "木", "system": "ElfEarth"},
    {"id": "water", "name": "水", "system": "ElfIce"},
    {"id": "dark", "name": "暗", "system": "ElfDark"},
    {"id": "light", "name": "光", "system": "ElfLight"},
]
_ELF_RE = re.compile(r"^(Elf(?:Fire|Earth|Ice|Dark|Light))_(\d+)$")
_ELF_TIER_NAMES = {1: "初级", 2: "中级", 3: "上级", 4: "地狱级"}


def element_sweep_scenes(state: dict) -> list[dict]:
    """返回账号已解锁的全部元素探索关卡，属性内按难度倒序。"""
    by_system: dict[str, list[tuple[int, str]]] = {
        element["system"]: [] for element in ELEMENT_SWEEP_ELEMENTS
    }
    for scene in (state or {}).get("SceneDataContainer", {}).get("Scenes", []):
        match = _ELF_RE.match(str(scene.get("StaticID", "")))
        if not match or match.group(1) not in by_system:
            continue
        by_system[match.group(1)].append((int(match.group(2)), match.group(0)))

    result = []
    for element in ELEMENT_SWEEP_ELEMENTS:
        stages = sorted(by_system[element["system"]], reverse=True)
        result.extend({
            "id": scene_id,
            "system": element["system"],
            "element": element["id"],
            "floor": floor,
            "name": _ELF_TIER_NAMES.get(floor, f"关卡{floor}"),
        } for floor, scene_id in stages)
    return result


# 保留名称供旧调用方导入；实际选项由 element_sweep_scenes 根据账号快照生成。
ELEMENT_SWEEP_CANDIDATES: list[dict] = []

# 扫荡类任务的候选关卡集合，供 sweep_options 按 kind 选择。
SWEEP_KINDS = {
    "hunt": HUNT_SWEEP_CANDIDATES,
    "elf": ELEMENT_SWEEP_CANDIDATES,
}

# StaticID 末位数字 -> 战斗请求 EquipmentMap 的键名(抓包实测: 武1头2铠3项4戒5鞋6)。
_BATTLE_SLOT_KEY = {"1": "Weapon", "2": "Head", "3": "Body", "4": "Necklace", "5": "Ring", "6": "Shoes"}
_BATTLE_SLOT_NAME = {"weapon": "Weapon", "helmet": "Head", "armor": "Body",
                     "necklace": "Necklace", "ring": "Ring", "boots": "Shoes"}
_EQUIP_REF_CACHE: dict | None = None


def _battle_equip_slot(static_id: str) -> str | None:
    """Resolve equipment using the same snapshot as the battle definitions."""
    catalog = _EQUIP_REF_CACHE if _EQUIP_REF_CACHE is not None else _equip_ref()
    ref = catalog.get(str(static_id)) or {}
    slot = _BATTLE_SLOT_NAME.get(str(ref.get("slot") or "").lower())
    return slot or _BATTLE_SLOT_KEY.get(str(static_id)[-1:])


def _find_by_oid(items: list, target_id: str, id_field: str = "_id"):
    for it in items:
        if _oid(it.get(id_field)) == target_id:
            return it
    return None


def _build_role_for_battle(state: dict, role_id: str) -> dict:
    """把账号数据里某角色的属性+神器+全套装备拼成 FinishScene 请求要的角色快照。

    字段结构照抓包 CampData1.PositionRoleMap 里的角色对象还原：
    角色本体来自 RoleDataContainer，神器按 EquipRole 从 Artifacts 里找，
    装备按 EquipRole 从 EquipmentContainer 里找、再按 StaticID 末位归到对应部位键。
    """
    role = _find_by_oid(state.get("RoleDataContainer", {}).get("Roles", []), role_id)
    if role is None:
        raise GameError(f"角色 {role_id} 未在账号数据中找到，队伍设置可能已失效，请重新登录后再试")
    payload = _to_send_format(role)

    art = _find_by_oid(state.get("Artifacts", {}).get("Datas", []), role_id, id_field="EquipRole")
    if art:
        payload["ArtifactData"] = _to_send_format(art)

    eq_map = {}
    for eq in state.get("EquipmentContainer", {}).get("Datas", []):
        if _oid(eq.get("EquipRole")) != role_id:
            continue
        key = _battle_equip_slot(str(eq.get("StaticID", "")))
        if key:
            eq_map[key] = _to_send_format(eq)
    if eq_map:
        payload["EquipmentMap"] = eq_map
    return payload


def list_teams(c: GameClient) -> list[dict]:
    """账号已保存的队伍(供扫荡等功能选队伍用，前端只展示名称)。"""
    settings = (c.account_state or {}).get("Teams", {}).get("Settings", [])
    return [{"id": str(t.get("ID")), "name": t.get("Name") or f"队伍{t.get('ID')}"} for t in settings]


# 各关卡类型的"战斗元信息"照各自抓包请求原样复现(不跨类型套用——只 1~2 个样本，
# 不确定服务器校验哪些，先严格各按各的抓包值)。
#   讨伐扫荡/元素探索(扫荡按钮): IsRestart=0 IsRepeatAuto=1 FinishWave=1 且带 Camp2DeadList=[]
#   活动关卡(带助战):             IsRestart=1 IsRepeatAuto=0 FinishWave=0 且无 Camp2DeadList
_SWEEP_META = {"is_restart": 0, "is_repeat_auto": 1, "finish_wave": 1, "dead_list": True}
_ACTIVITY_META = {"is_restart": 1, "is_repeat_auto": 0, "finish_wave": 0, "dead_list": False}
_URGENT_META = {"is_restart": 0, "is_repeat_auto": 0, "finish_wave": 0, "dead_list": True}


def _cache_urgent_missions(c: GameClient, response: dict) -> dict | None:
    """FinishScene 有返回紧急任务容器时，用其覆盖本地快照；缺失时保留旧状态。"""
    container = response.get("UrgentMissionContainer")
    if not isinstance(container, dict):
        return None
    if isinstance(c.account_state, dict):
        c.account_state["UrgentMissionContainer"] = container
    return container


_SCENE_FAILURE_MESSAGES = {
    "NeedServerBattle": "挑战失败：该关卡需要实时战斗",
    "Battle failed. If this persists, submit feedback via the link at Settings > Customer Support.":
        "挑战失败：战力不足，请升等或穿戴些许装备后重试",
    "Artifact backpack is full": "挑战失败：羁绊背包已满",
}


def _scene_failure_detail(message: str, fail_label: str = "挑战") -> str:
    description = _SCENE_FAILURE_MESSAGES.get(message.strip())
    return f"{description}（{message}）" if description else f"{fail_label}失败：{message}"


def _format_scene_drop(reward: dict) -> dict:
    """把一次关卡掉落合成一条日志，保留装备详情卡片。无掉落时返回空字典。"""
    return _format_drop_items((reward.get("Drop") or {}).get("Items") or [])


def settle_scene_drop(reward: dict) -> dict:
    from .equipment_sale import record_drops
    record_drops((reward.get("Drop") or {}).get("Items") or [])
    return _format_scene_drop(reward)


def _format_drop_items(items, prefix="获得 ", *, extra_labels=()) -> dict:
    counter: dict = {}
    equips = []
    for it in items:
        eq = it.get("Equipment")
        if eq is not None:
            equips.append(parse_equipment(eq))
        else:
            _collect_items([it], counter)
    labels = list(extra_labels)
    if counter:
        labels.append(_fmt_items(counter))
    if not labels and not equips:
        return {}

    items_txt = "、".join(labels)
    if equips:
        eq_list = []
        for card in equips:
            tier = card.get("tierName") or ""
            lvl = card.get("level")
            lv_txt = f"{lvl}级" if lvl else ""
            eq_list.append({"text": f"{lv_txt}{tier}{card.get('name') or card.get('staticID')}",
                            "card": card})
        line = {"type": "drop", "text": items_txt, "equips": eq_list}
        if prefix != "获得 ":
            line["prefix"] = prefix
        detail = prefix + "、".join(([items_txt] if items_txt else []) + [e["text"] for e in eq_list])
    else:
        line = detail = prefix + items_txt
    return {"lines": [line], "detail": detail}


def _sweep_stamina_stop(c: GameClient, scene_id: str, reserve_urgent: bool) -> dict | None:
    from .game_data import sweep_energy
    costs = sweep_energy()
    pending = urgent_missions(c) if reserve_urgent else []
    try:
        cost = costs[scene_id]
        reserve = sum(costs[mission["SceneID"]] for mission in pending)
    except KeyError as error:
        return {"ok": False, "precheckStop": True, "detail": f"缺少关卡 {error.args[0]} 的体力配置，已停止"}
    current = c.resource_gauges()["stamina"]["current"]
    if reserve_urgent:
        reserve += 1  # 本场可能新增一个紧急任务。
    required = cost + reserve
    if current >= required:
        return None
    note = f"，含紧急任务预留 {reserve}" if reserve else ""
    detail = f"体力不足（{current}/{required}{note}），已停止扫荡"
    return {"ok": False, "precheckStop": True, "detail": detail}


def _finish_scene(c: GameClient, scene_id: str, team_id: str,
                  quick_battle: bool = True, support: dict | None = None,
                  meta: dict | None = None, fail_label: str = "扫荡",
                  scene_data: dict | None = None, dead_count: int = 0, reserve_urgent: bool = False) -> dict:
    """提交一次关卡结算(照抓包 SceneHandler.FinishScene 请求复现)。
    讨伐扫荡/元素探索/活动关卡共用；活动关卡多传 support(助战成员)+ 用 _ACTIVITY_META。

    - Camp2DeadList(战斗中被击杀的敌方单位标识)：扫荡带空列表、活动不带；
      紧急任务按场景敌人数生成随机 UUID（与抓包中的客户端临时 UUID 语义一致）。
    - 发送结算前检查体力；发送后以实际掉落判断本场是否成功。
    """
    m = meta or _SWEEP_META
    state = c.account_state or {}
    team = next((t for t in state.get("Teams", {}).get("Settings", [])
                 if str(t.get("ID")) == str(team_id)), None)
    if team is None:
        raise GameError(f"队伍 {team_id} 不存在，请检查队伍设置")
    scene = scene_data or next(
        (s for s in state.get("SceneDataContainer", {}).get("Scenes", [])
         if s.get("StaticID") == scene_id), None)
    if scene is None:
        raise GameError(f"关卡 {scene_id} 未在账号数据中找到(可能尚未解锁)")

    stop = _sweep_stamina_stop(c, scene_id, reserve_urgent)
    if stop:
        return stop

    role_pos_map = team.get("TeamSetting", {}).get("RolePosMap", {})
    if not role_pos_map:
        raise GameError(f"队伍 {team.get('Name') or team_id} 没有配置角色")
    position_role_map = {
        str(pos): _build_role_for_battle(state, role_id)
        for role_id, pos in role_pos_map.items()
    }

    # 按抓包字段顺序构建 StartBattleInfo(Support 在 IsRepeatAuto 之后、仅活动关卡带)
    start_info = {
        "SceneData": _to_send_format(scene),
        "CampData1": {"PositionRoleMap": position_role_map},
        "CampData2": {},
        "IsRestart": m["is_restart"],
        "Round": 0,
        "GM_Wave": 0,
        "IsRepeatAuto": m["is_repeat_auto"],
    }
    if support is not None:
        start_info["Support"] = support
    start_info["BattleCountDown"] = -1
    start_info["IsNPCPVP"] = 0

    battle_end = {"StartBattleInfo": start_info}
    if m["dead_list"]:
        battle_end["Camp2DeadList"] = [str(uuid.uuid4()) for _ in range(max(0, dead_count))]
    battle_end["Result"] = "Win"
    battle_end["TurnRole"] = 0
    battle_end["FinishWave"] = m["finish_wave"]
    payload = {
        "BattleEndData": battle_end,
        "IsQuickBattle": 1 if quick_battle else 0,   # 勾选=用快速战斗券
    }
    try:
        res = c.call("SceneHandler.FinishScene", c._auth_data(payload))
    except GameMessage as m:
        return {"ok": False, "detail": _scene_failure_detail(m.msg, fail_label)}

    urgent_container = _cache_urgent_missions(c, res)
    urgent_result = ({"urgentMissionContainer": urgent_container}
                     if urgent_container is not None else {})

    drop = settle_scene_drop(res)
    if not drop:
        return {"ok": False, "detail": "未检测到掉落（可能是网络问题/体力不足/背包已满），已停止",
                **urgent_result}
    return {"ok": True, **drop, "raw": None, **urgent_result}


@resources.pinned
def sweep_once(c: GameClient, scene_id: str, team_id: str, quick_battle: bool = True) -> dict:
    """讨伐扫荡/元素探索一次(无助战)。见 _finish_scene。"""
    return _finish_scene(c, scene_id, team_id, quick_battle, support=None, fail_label="扫荡")


# ============ 活动关卡(角色活动 Branch*) ============
# 场景 StaticID = BH<角色号>_章_关(如 BH188_1_13)。与讨伐/元素同走 FinishScene，
# 唯一区别: 请求带 StartBattleInfo.Support(助战成员)。活动限时、换期即换 BH 族。
_ACTIVITY_RE = re.compile(r"^(BH\d+)_(\d+)_(\d+)$")
_ACTIVITY_NAMES: dict | None = None


def _activity_names() -> dict:
    if _ACTIVITY_NAMES is not None:
        return _ACTIVITY_NAMES
    return _resource_activity_names()


@resources.cached
def _resource_activity_names() -> dict:
    result = dict(resources.read_json("backend/activity_names.json", {}))
    prefix = "T_Chapter_Name_Branch"
    for key in _localization():
        if key.startswith(prefix):
            family = key[len(prefix):]
            text = _localized_text(key)
            if family and text:
                result["BH" + family[1:] if family.startswith("H") else family] = text
    return result


def _activity_schedule(state: dict) -> dict:
    """服务器下发的活动排期表: ActivityID -> 排期条目。

    来自登录快照顶层 ActivityDBSettingContainer(263 条, 覆盖所有类型活动)，
    每条 {ActivityID, StartTime:{$date}, EndTime:{$date}, IsIgnoreTime, IsRepeat, ...}。
    """
    return {a.get("ActivityID"): a
            for a in state.get("ActivityDBSettingContainer", {}).get("SettingList", [])
            if a.get("ActivityID")}


def _is_activity_live(entry: dict | None, now_ms: int) -> bool:
    """排期条目是否处于当期。无条目=不在当期(排期表只保留当期+上一期 Branch)。

    IsIgnoreTime=True 表示该活动不受时间窗约束(服务器语义，如 Version_* 那类
    时间窗只有一天却长期生效的条目)，直接视为有效。
    """
    if not entry:
        return False
    if entry.get("IsIgnoreTime"):
        return True
    start = _ms(entry.get("StartTime")) or 0
    end = _ms(entry.get("EndTime")) or 0
    return start <= now_ms <= end


# 活动关卡的**难度槽位**(段号 = StaticID 第三段)。
# 破解依据(用满级号 23 个 BH 族 + 官方 loc 对照): loc 键后缀 = 段号 − 1
# (T_Scene_Name_BranchH001_0/2/4.. 这些"有名字的剧情关"正好落在 Stars=[1,1,1] 的
# 段号 1/3/5..)，故 loc 的 `_11 Hard / _12 Elite / _13 Hell`
# (= 困难难度/精英难度/地狱难度) 对应段号 12/13/14。
# 关键佐证: BH112 的段号是 1..9 然后**直接跳到 12,13** —— 12/13 是固定难度槽位，
# 不是"最后一关"，所以只能按段号查表，不能按"第几关"推。
# 段号 ≤11 = 剧情关(无难度标签); 14(地狱) 在现有全部快照里从未出现过。
_ACTIVITY_TIERS = {12: "困难", 13: "精英", 14: "地狱"}


def activity_scenes(state: dict, *, now_ms=None) -> list[dict]:
    """从账号快照抽出当期活动的全部已解锁关卡，每个活动内按关卡倒序。

    SceneDataContainer 里存在记录即视为已解锁，不检查 Stars；未通关关卡仍允许选择，
    执行时交给服务器正常校验。展示名包含活动名与关卡编号，特殊难度槽位追加难度。

    ⚠️ 必须按排期过滤: 活动结束后 SceneDataContainer 里的 BH 关卡记录**不会**可靠清理
    (实测 BH187 结束 8 天后仍在，满级号积压 22 个历史族)，全列出来用户会选到已过期的
    活动(如水纪 BranchH604 07-22 结束)。族标识 BH### 对应 ActivityID Branch H###，
    只保留排期表判定为当期的族，其余一律不展示。
    """
    fam_stages: dict[str, list[tuple]] = {}
    for s in state.get("SceneDataContainer", {}).get("Scenes", []):
        m = _ACTIVITY_RE.match(str(s.get("StaticID", "")))
        if not m:
            continue
        fam_stages.setdefault(m.group(1), []).append(
            (int(m.group(2)), int(m.group(3)), m.group(0)))
    names = _activity_names()
    sched = _activity_schedule(state)
    now_ms = int(datetime.now(tz=timezone.utc).timestamp() * 1000) if now_ms is None else int(now_ms)
    out = []
    for fam in sorted(fam_stages):
        # BH188 -> BranchH188。排期表非当期(含查不到)的族直接跳过。
        if not _is_activity_live(sched.get("Branch" + fam[1:]), now_ms):
            continue
        hero = item_name("H" + fam[2:])           # BH188 -> H188 -> 角色名
        activity_name = names.get(fam) or fam
        for chapter_no, stage_no, scene_id in sorted(fam_stages[fam], reverse=True):
            tier = _ACTIVITY_TIERS.get(stage_no)
            scene_key = f"T_Scene_Name_Branch{fam[1:]}"
            if stage_no != 1:
                scene_key += f"_{stage_no}"
            stage_label = _localized_text(scene_key) or f"关卡{stage_no}"
            if chapter_no != 1:
                stage_label = f"第{chapter_no}章 · {stage_label}"
            if tier:
                stage_label += f"（{tier}）"
            out.append({
                "id": scene_id,
                "family": fam,
                "name": f"{activity_name} · {stage_label}",
                "hero": hero,
                "chapter": chapter_no,
                "stage": stage_no,
                "tier": tier,
            })
    return out


def _support_role(entry: dict) -> dict | None:
    """展示、收藏和出战共用同一选择。优先队长，否则取服务端顺序中的首个有效栏位。"""
    if not isinstance(entry, dict):
        return None
    first = None
    for slot in entry.get("RoleDataList") or ():
        if not isinstance(slot, dict) or not slot.get("SupportJob"):
            continue
        role = slot.get("Role")
        if not isinstance(role, dict) or not role.get("StaticID"):
            continue
        if slot["SupportJob"] == "Captain":
            return slot
        if first is None:
            first = slot
    return first


# 助战成员 PlayerInfo 只保留这些字段(照抓包 Support.PlayerRoleData.PlayerInfo)。
_SUPPORT_PINFO_KEYS = ["Name", "CUID", "LV", "Dialog", "Frame", "LeaderSID",
                       "LoginTime", "CreateTime", "GuildSubInfo"]


def support_brief(entry: dict) -> dict | None:
    """推荐、名片和收藏共用的助战卡片，头像与潜能字形由 appcore 补上。"""
    slot = _support_role(entry)
    if slot is None:
        return None
    pi = entry.get("PlayerInfo")
    cuid = pi.get("CUID") if isinstance(pi, dict) else None
    if not cuid:
        return None
    role = slot["Role"]
    hid = str(role.get("StaticID", ""))
    return {
        "cuid": cuid,
        "name": pi.get("Name") or "",
        "isFriend": bool(entry.get("IsFriend")),
        "hero": {
            "id": hid,
            "name": item_name(hid),
            "level": role.get("LV"),
            "star": role.get("Star"),
            "imprint": int(role.get("ImprintLV") or 0),
        },
    }


def trim_support_entry(entry: dict) -> dict:
    """收藏与名片缓存只留玩家简介和实际出战的一个职业，兼容旧队长快照。"""
    slot = _support_role(entry)
    if slot is None:
        raise GameError("该玩家未设置可用的助战角色")
    pi = entry.get("PlayerInfo") or {}
    return {
        "IsFriend": 1 if entry.get("IsFriend") else 0,
        "PlayerInfo": {k: pi[k] for k in _SUPPORT_PINFO_KEYS if k in pi},
        "RoleDataList": [slot],
    }


def query_support_friends(c: GameClient) -> tuple[list[dict], dict]:
    """战斗推荐同时包含好友和非好友。名片查询独立缓存，不受此列表轮换影响。"""
    res = c.call("SupportFriendHandler.QueryBattleSupportDataList", c._auth_data())
    friends = []
    raw: dict = {}
    own = str(((c.account_state or {}).get("Info") or {}).get("CUID"))
    for entry in res.get("Datas") or ():
        brief = support_brief(entry)
        if brief is None or str(brief["cuid"]) == own or str(brief["cuid"]) in raw:
            continue
        friends.append(brief)
        raw[str(brief["cuid"])] = trim_support_entry(entry)
    return friends, raw


def query_support_players(c: GameClient, name: str | None = None) -> dict[str, dict]:
    """好友名单和昵称搜索只返回账号简介，LeaderSID 仅用于显示账号头像。"""
    if name is None:
        res = c.call("FriendHandler.QueryFriendContainer", c._auth_data({"Type": "FriendList"}))
    else:
        res = c.call("FriendHandler.SearchFriendList", c._auth_data({"Name": name}))
    # 实抓空名单只返回 Utc。拒绝异常回包，避免把请求失败当成全员已删除。
    if not isinstance(res, dict) or (name is None and "FriendInfos" not in res and set(res) != {"Utc"}):
        raise GameError("好友列表加载失败，请重试")
    infos = res.get("FriendInfos", [])
    if not isinstance(infos, list):
        raise GameError("玩家列表数据异常，请重试")
    own = str(((c.account_state or {}).get("Info") or {}).get("CUID"))
    players = {}
    for pi in infos:
        if not isinstance(pi, dict) or not pi.get("CUID"):
            raise GameError("玩家资料不完整，请重试")
        cuid = str(pi["CUID"])
        if cuid != own:
            players[cuid] = {"cuid": cuid, "name": pi.get("Name") or "", "leader": pi.get("LeaderSID")}
    return players


def query_support_card(c: GameClient, cuid: str, friends: dict) -> dict:
    """名片即使是正式好友也返回 IsFriend=false，关系以该账号的好友名单为准。"""
    res = c.call("AccountHandler.QueryPlayerCardData", c._auth_data({"CUID": int(cuid)}))
    entry = res.get("BattleSupportData") if isinstance(res, dict) else None
    pi = entry.get("PlayerInfo") if isinstance(entry, dict) else None
    if not isinstance(pi, dict) or str(pi.get("CUID")) != cuid:
        raise GameError("未找到该 UID 对应的玩家")
    return trim_support_entry({**entry, "IsFriend": cuid in friends})


def _build_support(entry: dict) -> dict:
    """保留实际选中栏位的职业，普通关与房间战共用。"""
    slot = _support_role(entry)
    if slot is None:
        raise GameError("该玩家未设置可用的助战角色")
    role = slot["Role"]
    pi = entry.get("PlayerInfo", {})
    player_info = {k: _to_send_format(pi[k]) for k in _SUPPORT_PINFO_KEYS if k in pi}
    return {
        "PlayerRoleData": {
            "PlayerInfo": player_info,
            "RoleData": _to_send_format(role),
        },
        "IsFriend": 1 if entry.get("IsFriend") else 0,
        "Job": slot["SupportJob"],
        "IsNPC": 0,
    }


def activity_once(c: GameClient, scene_id: str, team_id: str,
                  support_entry: dict | None = None, quick_battle: bool = True, *, reserve_urgent=False) -> dict:
    """活动关卡一次。support_entry=助战列表原始条目(None=不用助战)。"""
    support = _build_support(support_entry) if support_entry else None
    return _finish_scene(c, scene_id, team_id, quick_battle, support=support,
                         meta=_ACTIVITY_META, fail_label="活动关卡", reserve_urgent=reserve_urgent)


# ============ 紧急任务（由活动关卡自动清理） ============
_URGENT_RE = re.compile(r"^URG_\d+_\d+_([1-4])$")
_URGENT_NAMES = {
    "1": "星源任务",
    "2": "赏金任务",
    "3": "催化剂任务",
    "4": "成长药剂任务",
}
_URGENT_SPECIALIZATIONS = {"gold": "2", "catalyst": "3"}

# sd_Scene 中绝大多数紧急关卡有 5 名敌人；这里只记录例外。CampData2 本身与抓包
# 一致保持为空，Camp2DeadList 则按实际人数生成随机 UUID，表达本场全灭。
_URGENT_ENEMY_COUNT_EXCEPTIONS = {
    **{f"URG_1_{chapter}_{kind}": 3
       for chapter in range(4, 7) for kind in range(1, 5)},
    "URG_2_1_1": 4, "URG_2_1_2": 2, "URG_2_1_4": 4,
    "URG_2_2_1": 3, "URG_2_2_4": 3,
    "URG_2_3_3": 3,
    "URG_2_4_4": 3,
    "URG_2_5_3": 3,
    "URG_2_6_2": 3,
    "URG_2_7_2": 3, "URG_2_7_3": 3,
    "URG_2_8_1": 3, "URG_2_8_2": 3, "URG_2_8_3": 3,
    "URG_2_9_1": 3,
    "URG_2_10_1": 3, "URG_2_10_3": 3, "URG_2_10_4": 3,
    "URG_3_3_1": 3, "URG_3_3_3": 3,
    "URG_3_4_1": 3, "URG_3_4_2": 3, "URG_3_4_3": 3, "URG_3_4_4": 3,
}


def urgent_mission_name(scene_id: str) -> str:
    match = _URGENT_RE.match(str(scene_id or ""))
    return _URGENT_NAMES.get(match.group(1), "紧急任务") if match else "紧急任务"


def _urgent_mission_end(mission: dict) -> int:
    try:
        return int(_ms(mission.get("EndTime")) or 0)
    except (TypeError, ValueError):
        return 0


def urgent_missions(c: GameClient) -> list[dict]:
    """返回尚未过期的紧急任务，并从本地快照移除已过期项。"""
    state = c.account_state or {}
    container = state.get("UrgentMissionContainer")
    if not isinstance(container, dict):
        return []
    now_ms = game_clock.now_ms(c)
    source = container.get("Missions") or []
    missions = [m for m in source
                if isinstance(m, dict)
                and _URGENT_RE.match(str(m.get("SceneID") or ""))
                and (not _urgent_mission_end(m) or _urgent_mission_end(m) > now_ms)]
    if len(missions) != len(source):
        if missions:
            container["Missions"] = missions
        else:
            container.pop("Missions", None)
    return sorted(missions, key=lambda m: (_urgent_mission_end(m), str(m.get("SceneID"))))


def urgent_mission_briefs(c: GameClient) -> list[dict]:
    return [{
        "sceneId": mission.get("SceneID"),
        "name": urgent_mission_name(mission.get("SceneID")),
        "endTime": _urgent_mission_end(mission) or None,
    } for mission in urgent_missions(c)]


def _remove_cached_urgent_mission(c: GameClient, scene_id: str) -> None:
    state = c.account_state or {}
    container = state.get("UrgentMissionContainer")
    if not isinstance(container, dict):
        return
    remaining = [m for m in (container.get("Missions") or [])
                 if m.get("SceneID") != scene_id]
    if remaining:
        container["Missions"] = remaining
    else:
        container.pop("Missions", None)


def urgent_mission_once(c: GameClient, scene_id: str, team_id: str,
                        support_entry: dict | None = None) -> dict:
    """完成一场紧急任务；紧急任务不支持快速战斗券。"""
    match = _URGENT_RE.match(str(scene_id or ""))
    if not match:
        raise GameError(f"无效的紧急任务 {scene_id}")

    state = c.account_state or {}
    scene = next((s for s in state.get("SceneDataContainer", {}).get("Scenes", [])
                  if s.get("StaticID") == scene_id), None)
    # 新出现且从未打过的紧急关卡可能尚无账号侧 _id；官方客户端也只需提交静态场景信息。
    if scene is None:
        scene = {"StaticID": scene_id, "Stars": [0, 0, 0], "PassCount": 0}
    support = _build_support(support_entry) if support_entry else None
    name = urgent_mission_name(scene_id)
    result = _finish_scene(
        c, scene_id, team_id, False, support=support,
        meta=_URGENT_META, fail_label=f"紧急任务·{name}", scene_data=scene,
        dead_count=_URGENT_ENEMY_COUNT_EXCEPTIONS.get(scene_id, 5),
    )
    result.update({"sceneId": scene_id, "urgentName": name})
    if result.get("ok"):
        # 正常响应会带权威容器；若某版本省略该字段，成功完成也足以确认该任务已消失。
        if "urgentMissionContainer" not in result:
            _remove_cached_urgent_mission(c, scene_id)
        result["detail"] = f"{name}：{result.get('detail') or '已完成'}"
    return result


def cleanup_urgent_missions(c: GameClient, team_id: str,
                            support_entry: dict | None = None,
                            specializations: list[str] | tuple[str, ...] | set[str] | str | None = None,
                            clear_all: bool = False) -> dict:
    """按特化策略清理，或在活动循环结束后清空全部紧急任务。"""
    modes = [specializations] if isinstance(specializations, str) else list(specializations or [])
    unknown = [mode for mode in modes if mode not in _URGENT_SPECIALIZATIONS]
    if not clear_all and unknown:
        raise GameError("未知的紧急任务特化类型")
    target_suffixes = {_URGENT_SPECIALIZATIONS[mode] for mode in modes
                       if mode in _URGENT_SPECIALIZATIONS}

    results = []
    while True:
        missions = urgent_missions(c)
        if not missions:
            break
        if clear_all:
            candidate = missions[0]
            reason = "最终清理"
        else:
            targets = [m for m in missions
                       if str(m.get("SceneID") or "").rsplit("_", 1)[-1]
                       in target_suffixes]
            if targets:
                candidate = targets[0]
                reason = "特化命中"
            elif len(missions) > 2:
                candidate = missions[0]
                reason = "释放任务栏位"
            else:
                break

        scene_id = str(candidate.get("SceneID"))
        result = urgent_mission_once(c, scene_id, team_id, support_entry)
        result["reason"] = reason
        results.append(result)
        if not result.get("ok"):
            break
        # 防止异常响应没有推进状态造成死循环；成功项由本地兜底移除。
        if any(m.get("SceneID") == scene_id for m in urgent_missions(c)):
            _remove_cached_urgent_mission(c, scene_id)

    return {"ok": all(r.get("ok") for r in results),
            "results": results, "remaining": urgent_mission_briefs(c)}


# ============ 竞技场 NPC(HellNPC) ============
# 一次扫荡 = 两个请求(与 FinishScene 系完全不同的一条链):
#   ① PVPHandler.PVPCheckTicket {NPCSceneID, IsRevenge:0} -> {LogID}  **扣 1 面旗帜**
#   ② PVPHandler.NPCPVPBattleEnd {NPCSceneID, IsRevenge:0, EnemyLogID:①的LogID, EndData}
#      -> {IsWin, AddScore, Drop, NPCInfo{_id,NPCID,NextTime}}  NextTime=该 NPC 新冷却
# 场景族三档难度 NormalNPC_/HardNPC_/HellNPC_<1..10>，本功能只做地狱级(用户定)。
ARENA_NPC_COUNT = 10
ARENA_CHECK_ROUTE = "PVPHandler.PVPCheckTicket"
ARENA_END_ROUTE = "PVPHandler.NPCPVPBattleEnd"
ARENA_FLAG_ID = "4"          # 旗帜(每次挑战扣 1，MaxCount 5，随时间恢复)
ARENA_MIN_FLAGS = 1          # 每次挑战消耗 1 面旗帜，有 1 面即可发起。


def arena_flag_status(c: GameClient) -> dict:
    """Read the projected flag balance and its exact eligibility time locally."""
    sampled = c.resource_gauges()["flag"]
    gauge = sampled.get("spendable", sampled)
    count = gauge.get("current") or 0
    if count >= ARENA_MIN_FLAGS:
        return {"ready": True, "nextMs": None}
    recovery = gauge.get("recovery") or {}
    next_ms = None
    if (recovery and (gauge.get("max") or 0) >= ARENA_MIN_FLAGS):
        next_ms = int(sampled["sampledAtMs"] + recovery["nextInMs"]
                      + (ARENA_MIN_FLAGS - count - 1) * recovery["intervalMs"])
    return {"ready": False, "nextMs": next_ms}

# 竞技场战斗元信息：**与扫荡/活动都不同的第三套**，照抓包原样(别跨类型套用)。
#   扫荡 IsRepeatAuto=1/FinishWave=1；活动 IsRestart=1；竞技场全 0 且 IsNPCPVP=1。
# SceneData 也不是从 SceneDataContainer 取，抓包里固定是 PVP 这一条。
_ARENA_META = {"IsRestart": 0, "Round": 0, "GM_Wave": 0, "IsRepeatAuto": 0,
               "BattleCountDown": -1, "IsNPCPVP": 1}
_ARENA_SCENE_DATA = {"StaticID": "PVP", "Stars": [0, 0, 0], "PassCount": 0}

_ARENA_DATA: dict | None = None


def _arena_data() -> dict:
    """读取随应用发布的竞技场队名表与敌方阵容模板。"""
    global _ARENA_DATA
    if _ARENA_DATA is None:
        p = os.path.join(os.path.dirname(__file__), "arena_npc.json")
        try:
            with open(p, encoding="utf-8") as f:
                _ARENA_DATA = json.load(f)
        except Exception:
            _ARENA_DATA = {}
    return _ARENA_DATA


def arena_npc_name(n: int) -> str:
    """第 n 号 NPC 的队伍中文名。查不到就抛错(名字表是打包必需项，缺了要暴露)。"""
    name = (_arena_data().get("names") or {}).get(str(n))
    if not name:
        raise GameError(
            f"NPC{n} 的队伍名未收录，请更新 backend/arena_npc.json")
    return name


def arena_scene_id(n: int) -> str:
    return f"HellNPC_{n}"


def arena_npcs() -> list[dict]:
    """10 个地狱级 NPC 的清单(供前端展开页渲染)。"""
    return [{"n": n, "sceneId": arena_scene_id(n), "name": arena_npc_name(n)}
            for n in range(1, ARENA_NPC_COUNT + 1)]


def arena_ready_time(snapshot_ms=None, runtime_ms=None) -> int:
    """Pad confirmed NPC cooldowns once; local retry timestamps stay separate."""
    cooldown_ms = max(snapshot_ms or 0, runtime_ms or 0)
    return cooldown_ms + game_clock.TASK_BOUNDARY_GRACE_MS if cooldown_ms > 0 else 0


def arena_next_times(state: dict) -> dict[str, int]:
    """从登录快照算出每个 NPC 的**权威可挑战时刻**。返回 {sceneId: 毫秒}。

    数据源 `PVPData.NPCPVPInfoList`：30 条 = 10 个 NPC × 普通/困难/地狱三难度，
    每条只有 `{_id, NPCID, NextTime}`、**没有难度字段**。

    **三个难度共享同一个冷却**(用户在游戏内确认)，所以同一 NPCID 的三条里
    **取 NextTime 最大值**就是该 NPC 的真实下次可挑战时刻——挑战任一难度只会更新
    它自己那条，另两条留在更早的旧值/占位值上，故最大值 = 最近一次挑战产生的那条。
    实测验证：账号A 有 7 个 NPC 的地狱级 _id 是扫荡响应 `NPCInfo` 实测确认的，
    `max(三条)` 与那 7 条**逐个吻合**(7/7)。
    (顺带解释了"数组第 0 条"之谜：冷却共享 ⇒ 最近被挑战的那条就是最大值，
     服务器把最近更新的排在最前，所以第 0 条恰好等于 max——但别依赖顺序，直接取 max。)

    这样就**不需要**知道哪条是地狱级，也**不需要**额外请求 `QueryPVPData`：
    登录快照里已经有了。查不到某 NPC 的条目 = 从未挑战过 ⇒ 不设闸门(可立即挑战)。
    """
    out: dict[str, int] = {}
    for e in (state or {}).get("PVPData", {}).get("NPCPVPInfoList") or []:
        try:
            n = int(e.get("NPCID"))
        except (TypeError, ValueError):
            continue
        if not 1 <= n <= ARENA_NPC_COUNT:
            continue
        ms = _ms(e.get("NextTime"))
        if ms is None:
            continue
        sid = arena_scene_id(n)
        prev = out.get(sid)
        if prev is None or ms > prev:
            out[sid] = ms
    return out


def _build_arena_enemy() -> tuple[dict, list[str]]:
    """构建 CampData2(敌方阵容) + Camp2DeadList(全灭=胜)。返回 (campData2, deadList)。

    **一份模板打全部 10 个 NPC**——用户点破的关键: 敌方 UUID 是**客户端每场随机生成**
    的(同一个 HellNPC_8 在两个账号的抓包里 StaticID 相同、UUID 完全不同)，而 NPC 阵容
    在**服务器侧本来就是固定的**，所以服务器不可能拿我们发的 CampData2 去校验是哪个 NPC。
    旁证: _finish_scene 给讨伐/元素/活动发 `CampData2:{}` 空对象也能过。
    因此不需要"每 NPC 一张阵容表"(抓包缺 NPC2/4/6 也不影响)。
    UUID 每次 uuid4() 现生成，Camp2DeadList 列全 4 个 = 全灭 = 胜。
    """
    tpl = _arena_data().get("enemyTemplate") or {}
    roles = tpl.get("PositionRoleMap") or {}
    if not roles:
        raise GameError(
            "竞技场敌方阵容模板缺失，请更新 backend/arena_npc.json 的 enemyTemplate")
    pos_map = {}
    dead = []
    for pos, role in roles.items():
        uid = str(uuid.uuid4())
        pos_map[pos] = {"_id": uid, **role}
        dead.append(uid)
    return {"Name": tpl.get("Name", ""), "PositionRoleMap": pos_map}, dead


def arena_sweep_once(c: GameClient, n: int, team_id: str) -> dict:
    """挑战一次地狱级 NPC n。返回 {ok, detail, nextMs, oid, ...}。

    领券即扣旗帜，结算时才检查 NPC 冷却。结果无法确认或冷却被拒时返回
    waitingForLogin=True，暂停该 NPC，等待成功登录后的权威快照同步。
    """
    state = c.account_state or {}
    scene_id = arena_scene_id(n)
    name = arena_npc_name(n)

    def wait_for_login(reason: str) -> dict:
        return {"ok": False, "waitingForLogin": True, "sceneId": scene_id,
                "detail": f"{name}：{reason}，等待登录同步刷新", "raw": reason}

    team = next((t for t in state.get("Teams", {}).get("Settings", [])
                 if str(t.get("ID")) == str(team_id)), None)
    if team is None:
        raise GameError(f"队伍 {team_id} 不存在，请检查队伍设置")
    role_pos_map = (team.get("TeamSetting") or {}).get("RolePosMap") or {}
    if not role_pos_map:
        raise GameError(f"队伍 {team.get('Name') or team_id} 没有配置角色")

    # 先构建并检查阵容，避免本地配置错误发生在领券扣旗之后。
    position_role_map = {
        str(pos): _build_role_for_battle(state, role_id)
        for role_id, pos in role_pos_map.items()
    }
    camp2, dead_list = _build_arena_enemy()
    payload = {
        "NPCSceneID": scene_id,
        "IsRevenge": 0,
        "EndData": {
            "StartBattleInfo": {
                "SceneData": dict(_ARENA_SCENE_DATA),
                "CampData1": {
                    "Name": (state.get("Info") or {}).get("Name") or "",
                    "PositionRoleMap": position_role_map,
                },
                "CampData2": camp2,
                **_ARENA_META,
            },
            "Camp2DeadList": dead_list,
            "Result": "Win",
            "TurnRole": 0,
            "FinishWave": 0,
        },
    }
    # ① 领战斗券(扣旗帜) -> LogID。网络异常时不能确定是否已经扣旗。
    try:
        chk = c.call(ARENA_CHECK_ROUTE,
                     c._auth_data({"NPCSceneID": scene_id, "IsRevenge": 0}))
    except GameMessage as m:
        if "cooldown" in m.msg.lower() or "冷却" in m.msg:
            return wait_for_login(m.msg)
        if m.msg.strip() == "Item not enough":
            c.note_resource_empty(ARENA_FLAG_ID)
            return {"ok": False, "waitingForFlags": True,
                    "detail": f"{name}：旗帜不足（{m.msg}），等待旗帜恢复", "raw": m.msg}
        detail = m.msg
        return {"ok": False, "detail": f"{name}：{detail}", "raw": m.msg}
    except TaskDeferred:
        raise
    except Exception as error:
        return wait_for_login(failure_message("领券结果无法确认", error))
    log_id = chk.get("LogID") if isinstance(chk, dict) else None
    if not log_id:
        return wait_for_login("领券结果无法确认：未取到战斗编号(LogID)")

    # ② 提交战斗结果。领券后未取得完整结算及冷却，不能再次领券试探。
    payload["EnemyLogID"] = log_id
    try:
        res = c.call(ARENA_END_ROUTE, c._auth_data(payload))
    except GameMessage as m:
        return wait_for_login(m.msg)
    except Exception as error:
        return wait_for_login(failure_message("结算结果无法确认", error))

    info = res.get("NPCInfo") if isinstance(res, dict) else None
    if not isinstance(info, dict) or "IsWin" not in res:
        return wait_for_login("结算结果无法确认：缺少结算或 NPC 冷却信息")
    next_ms = _ms(info.get("NextTime"))
    if (isinstance(next_ms, bool) or not isinstance(next_ms, (int, float))
            or not math.isfinite(next_ms) or next_ms <= 0
            or (info.get("NPCID") is not None and str(info["NPCID"]) != str(n))):
        return wait_for_login("结算结果无法确认：NPC 冷却信息无效")
    try:
        oid = _oid(info.get("_id"))
        counter: dict = {}
        _collect_items((res.get("Drop", {}) or {}).get("Items", []), counter)
        items_txt = _fmt_items(counter)
        win = bool(res.get("IsWin"))
        score = res.get("AddScore")
        bits = [name]
        if score:
            bits.append(f"积分+{score}")
        if items_txt:
            bits.append(f"获得 {items_txt}")
    except Exception as error:
        return wait_for_login(f"结算响应无法解析：{error}")
    return {"ok": True, "detail": "，".join(bits), "nextMs": next_ms, "oid": oid,
            "isWin": win, "sceneId": scene_id, "raw": None}


# 旗帜不足等待恢复；其它明确失败按 5 分钟退避；结果不明或冷却被拒等待登录同步。
ARENA_RETRY_GAP_MS = TASK_RETRY_MS


def task_arena_npc(c: GameClient, params: dict | None = None,
                   rt: dict | None = None,
                   emit: Callable[[dict], None] | None = None) -> dict:
    """竞技场 NPC 自动扫荡：独立冷却/登录同步，旗帜恢复后再挑战。

    params: {"picked": [n...], "teamId": "0"}
    rt:     该账号的运行时状态(由 accounts.Account 持有、跨轮次保留、重登即清):
            {"nextMs": {sceneId: 毫秒}, "retryMs": {sceneId: 毫秒},
             "waitingForLogin": {sceneId: True}}
      - nextMs  = 本工具扫荡后从响应 `NPCInfo.NextTime` 拿到的新冷却
      - retryMs = 失败后的 5 分钟退避
      - waitingForLogin = 冷却被拒或结果不明，成功登录同步前不再挑战

    **闸门 = max(max(登录快照冷却, 本轮 nextMs) + 5 秒, retryMs)**。
    快照那份是关键：早先只认内存里的 nextMs，一换账号就是全新 Account ⇒ 全部显示
    "可挑战" ⇒ 盲打一轮，**每个都白扣一面旗帜**才从响应得知还在冷却（实测确认扣旗
    发生在拒绝之前）。现在登录/重登就能从快照读出真实档期，不会再白扣。
    快照冷却由 `arena_next_times` 算（同 NPCID 三条取 max，三难度共享冷却）。
    """
    params = params or {}
    rt = rt if rt is not None else {}
    picked = [int(x) for x in (params.get("picked") or [])]
    team_id = str(params.get("teamId") or "0")
    if not picked:
        return {"ok": True, "skipped": True, "detail": "未勾选任何 NPC，跳过"}

    now_ms = game_clock.now_ms(c)
    local_to_server = now_ms - int(time.time() * 1000)
    next_map = rt.setdefault("nextMs", {})
    retry_map = rt.setdefault("retryMs", {})
    waiting_map = rt.setdefault("waitingForLogin", {})
    snap_map = arena_next_times(c.account_state or {})

    due, waiting, paused = [], 0, 0
    for n in sorted(set(picked)):
        sid = arena_scene_id(n)
        if waiting_map.get(sid):
            paused += 1
            continue
        retry_local_ms = retry_map.get(sid)
        retry_server_ms = int(retry_local_ms) + local_to_server if retry_local_ms else 0
        gate = max(arena_ready_time(snap_map.get(sid), next_map.get(sid)), retry_server_ms)
        if gate and now_ms < gate:
            waiting += 1
            continue
        due.append(n)
    if not due:
        if paused:
            return {"ok": True, "skipped": True,
                    "detail": f"{paused} 个 NPC 等待登录同步刷新，其余 {waiting} 个冷却中，跳过"}
        return {"ok": True, "skipped": True,
                "detail": f"勾选的 {waiting} 个 NPC 都在冷却中，跳过"}

    lines, fail_count = [], 0
    for n in due:
        # 每个 NPC 发起前重读，前一场的 CostItems 已可能消耗旗帜。
        if not arena_flag_status(c)["ready"]:
            break
        sid = arena_scene_id(n)
        try:
            r = arena_sweep_once(c, n, team_id)
        except TaskDeferred:
            raise
        except Exception as e:
            # 配置或网络异常也归入当前 NPC，避免整任务退避阻挡其它已到期 NPC。
            r = {"ok": False, "detail": network_error_message(e, "挑战失败") or str(e)}
        if r.get("waitingForLogin"):
            fail_count += 1
            waiting_map[sid] = True
            next_map.pop(sid, None)
            retry_map.pop(sid, None)
        elif r.get("waitingForFlags"):
            fail_count += 1
            retry_map.pop(sid, None)
        elif r.get("ok"):
            retry_map.pop(sid, None)
            if r.get("nextMs"):
                next_map[sid] = r["nextMs"]
        else:
            fail_count += 1
            retry_map[sid] = int(time.time() * 1000) + ARENA_RETRY_GAP_MS
        lines.append(r["detail"])
        if emit is not None:
            emit({"ok": bool(r.get("ok")), "detail": r["detail"]})
        if r.get("waitingForFlags"):
            break  # 所有 NPC 共用旗帜，不能继续用其它 NPC 试探。

    if not lines:
        return {"ok": True, "skipped": True, "detail": "旗帜不足，等待旗帜恢复"}

    return {
        "ok": fail_count == 0,
        "lines": lines,
        "detail": lines[-1],
        "liveLogged": emit is not None,
        "retryManaged": True,  # 各 NPC 独立退避，不能延后其它 NPC 的挑战。
    }


def support_reward_status(runtime: dict, now_ms: int, server_now_ms: int) -> dict:
    deadline = runtime.get("nextRewardMs")
    due = now_ms if deadline is None else now_ms + deadline - server_now_ms
    retry_at = runtime.get("retryAtMs") or 0
    next_ms = max(due, retry_at)
    return {"ready": next_ms <= now_ms, "nextMs": max(now_ms, next_ms),
            "checking": deadline is None, "retrying": retry_at > now_ms}


def _support_reward_time(response):
    value = _ms(response.get("NextRewardTime")) if isinstance(response, dict) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return int(value)
    return None


def task_friend_support(c: GameClient, _params=None, runtime: dict | None = None) -> dict:
    """以服务器档期为准，领取结果不明确时先重新查询档期。"""
    runtime = {} if runtime is None else runtime
    enabled = getattr(c, "friend_support_enabled", lambda: True)
    skipped = {"ok": True, "skipped": True}
    if not enabled():
        return skipped
    deadline = runtime.get("nextRewardMs")
    if deadline is None:
        try:
            response = c.call("SupportFriendHandler.QuerySupportRewardTime", c._auth_data())
        except TaskDeferred:
            raise
        except Exception as error:
            return {"ok": False, "detail": failure_message("查询助战奖励档期失败", error)}
        deadline = _support_reward_time(response)
        if deadline is None:
            return {"ok": False, "detail": "助战奖励档期响应异常"}
        runtime["nextRewardMs"] = deadline
    if game_clock.now_ms(c) < deadline or not enabled():
        return skipped
    runtime.pop("nextRewardMs", None)
    try:
        response = c.call("SupportFriendHandler.GetReward", c._auth_data())
    except TaskDeferred:
        raise
    except Exception as error:
        return {"ok": False, "detail": failure_message("助战奖励领取未确认", error) + "，重试前将重新查询档期"}
    info = response.get("SupportInfo") if isinstance(response, dict) else None
    drop = response.get("Drop") if isinstance(response, dict) else None
    rewards: dict = {}
    _collect_items(drop.get("Items") if isinstance(drop, dict) else [], rewards)
    points = rewards.get("24", 0) + rewards.get(24, 0)
    detail = f"获得 {points} 友情点数" if points > 0 else ""
    next_reward = _support_reward_time(info)
    if next_reward is None or next_reward <= game_clock.now_ms(c):
        error = "下次助战奖励档期未确认，重试前将重新查询档期"
        return {"ok": False, "detail": f"{detail}，{error}" if detail else error}
    runtime["nextRewardMs"] = next_reward
    return {"ok": True, "skipped": not detail, "detail": detail}


# 任务注册表：id -> 元信息。
# kind: "always"=登录必跑, "toggle"=登录后按开关跑（可每小时重跑）, "manual"=手动列表按钮

def _redeem_error_status(message: str) -> str:
    if "SerialNumberAlreadyUsed" in message:
        return "redeemed"
    if "SerialNumberExpired" in message:
        return "expired"
    if "NoSerialNumber" in message:
        return "invalid"
    return "failed"


def _query_redeem_mail(c: GameClient, code: str, *,
                       max_attempts: int = 3) -> tuple[dict | None, str | None]:
    for attempt in range(max_attempts):
        try:
            mails = _query_mail(c)
        except GameMessage as message:
            return None, message.msg
        except TaskDeferred:
            raise
        except Exception as error:
            return None, network_error_message(error, "邮件查询失败") or f"邮件查询失败（{type(error).__name__}）"
        for mail in mails:
            if (mail.get("StaticID") == "RedemptionSuccessful"
                    and mail.get("MailSource") == code):
                return mail, None
        if attempt + 1 < max_attempts:
            time.sleep(0.8)
    return None, None


def task_redeem_codes(client: GameClient, params: dict | None = None,
                      runtime: dict | None = None,
                      emit: Callable[[dict], None] | None = None) -> dict:
    import time
    from . import redeem_codes

    params = params if isinstance(params, dict) else {}
    account_codes = params.setdefault("codes", {})
    for code, record in list(account_codes.items()):
        account_codes[code] = redeem_codes.normalize_record(record)
    if time.time() < ((runtime or {}).get("nextRetryAt") or 0):
        return {"ok": True, "skipped": True, "detail": "尚未到下次兑换检查时间"}
    state = redeem_codes.get_state()
    codes = list(state.get("codes") or [])
    # 已由游戏受理但邮件尚未确认的码可能已过期或从公共列表移除。
    # 保留原来的邮件查询重试，绝不再次提交兑换。
    current = {entry["code"] for entry in codes}
    codes.extend({"code": code} for code, record in account_codes.items()
                 if code not in current and record.get("serverAccepted") and record["status"] == "pending")
    checked_revision = state.get("revision", 0)
    if not codes:
        return {"ok": True, "skipped": True, "checkedRevision": checked_revision,
                "detail": "当前没有可兑换码"}
    lines: list[str] = []

    def report(detail: str, ok: bool = True) -> None:
        lines.append(detail)
        if emit is not None:
            emit({"ok": ok, "detail": detail})

    retryable = False
    now_date = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8))).date().isoformat()
    for entry in codes:
        code = str(entry.get("code") or "").strip()
        if not code:
            continue
        record = account_codes.setdefault(code, {})
        status = record.get("status")
        if status in {"redeemed", "expired", "invalid"}:
            continue
        valid_until = entry.get("validUntil")
        if valid_until and valid_until < now_date and not record.get("serverAccepted"):
            record.update({"status": "expired", "updatedAt": datetime.now(timezone.utc).isoformat()})
            report(f"{code}：已过期")
            continue
        if not record.get("serverAccepted"):
            try:
                client.call("RedemptionNumberHandler.CovertRedemptionNumber",
                            client._auth_data({"Number": code}))
                record["serverAccepted"] = True
            except GameMessage as message:
                mapped = _redeem_error_status(message.msg)
                record.update({"status": mapped if mapped in {"redeemed", "expired", "invalid"} else "pending",
                               "updatedAt": datetime.now(timezone.utc).isoformat()})
                if mapped == "redeemed":
                    record.pop("message", None)
                    record.pop("errorReason", None)
                elif mapped == "expired":
                    record.pop("message", None)
                    report(f"{code}：已过期")
                    time.sleep(0.5)
                    continue
                else:
                    invalid = mapped == "invalid"
                    record["errorReason"] = "invalid" if invalid else "transient"
                    if invalid:
                        record["status"] = "invalid"
                    record["message"] = ("服务器不识别此兑换码，已停止自动尝试" if invalid
                                         else f"兑换未完成：{message.msg}")
                    report(f"{code}：{record['message']}", ok=False)
                    retryable = retryable or not invalid
                    time.sleep(0.5)
                    continue
            except TaskDeferred:
                raise
            except Exception as error:
                message = network_error_message(error, "兑换请求失败") or f"兑换请求失败（{type(error).__name__}）"
                record.update({"status": "pending", "errorReason": "transient",
                               "updatedAt": datetime.now(timezone.utc).isoformat(),
                               "message": message})
                report(f"{code}：{record['message']}", ok=False)
                retryable = True
                time.sleep(0.5)
                continue
        already_redeemed = record.get("status") == "redeemed"
        mail, mail_error = _query_redeem_mail(
            client, code, max_attempts=1 if already_redeemed else 3)
        if mail is None:
            if already_redeemed:
                report(f"{code}：该兑换码已领取过")
            else:
                record.update({"status": "pending", "errorReason": "confirmation",
                               "updatedAt": datetime.now(timezone.utc).isoformat(),
                               "message": mail_error or "暂未获取到兑换成功邮件"})
                report(f"{code}：兑换结果尚未确认，稍后仅查询邮件", ok=False)
                retryable = True
            time.sleep(0.5)
            continue
        items: dict = {}
        _collect_drop(mail, items)
        detail = _fmt_items(items)
        record.update({"status": "redeemed", "updatedAt": datetime.now(timezone.utc).isoformat(),
                       "mailId": _mail_id(mail), "detail": detail})
        record.pop("message", None)
        record.pop("errorReason", None)
        report(f"{code}：该兑换码已领取过" if already_redeemed
               else f"{code}：获得 {detail}（发送至邮箱）")
        time.sleep(0.5)
    return {"ok": not retryable, "retryable": retryable, "skipped": not lines,
            "checkedRevision": checked_revision,
            "detail": "；".join(lines) if lines else "当前兑换码均已处理",
            "lines": lines, "liveLogged": emit is not None}

TASKS: dict[str, dict] = {
    "month_signin": {
        "name": "每日签到", "desc": "月历、月卡与活动签到",
        "fn": task_month_signin, "kind": "toggle", "wantsRuntime": True,
    },
    "send_meal": {
        "name": "每日体力", "desc": "自动获取每日早上 8:00 与晚上 20:00 发放的 50 体力至邮箱",
        "fn": task_send_meal, "kind": "toggle", "wantsRuntime": True,
    },
    "friend_support": {
        "name": "助战奖励", "desc": "到点自动领取助战友情点数",
        "fn": task_friend_support, "kind": "toggle", "wantsRuntime": True,
    },
    "auto_claim_mail": {
        "name": "邮件领取", "desc": "自动按规则领取邮件",
        "fn": task_auto_claim_mail, "kind": "toggle", "ui": "mail",
    },
    "reactor": {
        "name": "动力转换", "desc": "基地 · 动力转换（满 12 小时才领取）",
        "fn": task_reactor, "kind": "toggle",
    },
    "sf_potion": {
        "name": "成长药剂", "desc": "基地 · 生产中心（到点即领）",
        "fn": task_potion, "kind": "toggle",
    },
    "sf_starforce": {
        "name": "升星水晶", "desc": "基地 · 生产中心（到点即领）",
        "fn": task_starforce, "kind": "toggle",
    },
    "sf_tesseract": {
        "name": "技能模块", "desc": "基地 · 生产中心（到点即领，生产中自动加速 3 次）",
        "fn": task_tesseract, "kind": "toggle",
    },
    "chip_craft": {
        "name": "炼制强化芯片", "desc": "每周炼制最上级装备芯片与饰品芯片，各两次",
        "fn": task_chip_craft, "kind": "toggle", "wantsRuntime": True, "needsFreshState": True,
    },
    "dispatch": {
        "name": "派遣任务", "desc": "到点领取并用原队伍自动续派（体力不足只领不派）",
        "fn": task_dispatch, "kind": "toggle",
    },
    "shop_free": {
        "name": "秘密商店刷新(免费)", "desc": "每小时用免费额度刷新，按配置购买目标道具或显示装备",
        "fn": task_shop_free, "kind": "toggle", "wantsBuyTargets": True, "wantsRuntime": True,
    },
    # needsFreshState：判定只看账号快照里的"每日重置"字段（同步器补充 / 免费额度），
    # 而快照只在 bootstrap 时刷新 —— 后台调度据此每天在重置后重登一次，否则挂机过夜后
    # 永远看不到第二天的重置（详见 accounts.Account._refresh_state_if_needed）。
    "abyss_sweep": {
        "name": "虚拟幻境", "desc": f"扫荡已通关最高层（未达 {ABYSS_MIN_FLOOR} 层不扫）",
        "fn": task_abyss_sweep, "kind": "toggle", "needsFreshState": True,
    },
    "free_summon": {
        "name": "每日免费招募", "desc": "每日常规招募的免费额度，只在确认免费时抽取",
        "fn": task_free_summon, "kind": "toggle", "needsFreshState": True, "wantsRuntime": True,
    },
    # 唯一"开关 + 展开页"的 toggle 任务(其余带 ui 的都是 manual)：展开页里勾选要打的
    # NPC。wantsRuntime=True 让 run_toggle_tasks 把该账号的退避状态传给 fn 第三参。
    "arena_npc": {
        "name": "竞技场NPC", "desc": "自动挑战勾选的地狱级 NPC（每次消耗 1 面旗帜）",
        "fn": task_arena_npc, "kind": "toggle", "ui": "arena",
        "wantsRuntime": True, "streamsResults": True,
    },
    "daily_achievement": {
        "name": "每日/周成就", "desc": "按勾选领取每日、每周积分阶段奖励，任务状态更新时自动检测",
        "fn": task_daily_achievement, "kind": "toggle", "ui": "achievement",
    },
    "activity_vote": {
        "name": "活动投票", "desc": "自动领取已完成的活动奖励，将选票投给选定团员",
        "fn": task_activity_vote, "kind": "toggle", "ui": "voting",
        "wantsRuntime": True, "streamsResults": True, "needsFreshState": True,
    },
    "anniversary": {
        "name": "周年挑战", "desc": "自动领取每日任务与累计积分奖励",
        "fn": task_anniversary, "kind": "toggle", "ui": "anniversary",
        "wantsRuntime": True, "streamsResults": True, "needsFreshState": True,
    },
    "activity_store": {
        "name": "商店购买", "desc": "按限购周期，在货币充足时自动购买勾选的商品",
        "fn": task_activity_store, "kind": "toggle", "ui": "activity_store",
        "wantsRuntime": True, "streamsResults": True,
    },
    "redeem_code": {
        "name": "兑换码领取", "desc": "自动领取最新兑换码奖励",
        "fn": task_redeem_codes, "kind": "toggle", "wantsRuntime": True, "ui": "redeem_code",
        "streamsResults": True,
    },
    "claim_mail": {
        "name": "邮件领取", "desc": "单封或一键领取邮件奖励",
        "fn": task_claim_mail, "kind": "manual", "ui": "mail",
    },
    "store_buy": {
        "name": "商店购买", "desc": "勾选商品并设置次数后批量购买",
        "kind": "manual", "ui": "storebuy",
    },
    "shop_diamond": {
        "name": "秘密商店刷新(钻石)", "desc": "花钻石刷新指定次数，遇目标道具自动购买",
        "kind": "manual", "ui": "shop",  # 前端自定义渲染(选项展开+卡片)，走 /api/shop/* 而非 /api/tasks/run
    },
    "star_source_shop": {
        "name": "星源商店刷新", "desc": "按装备筛选方案刷新，命中目标装备后立即停止",
        "kind": "manual", "ui": "starshop",
    },
    "customized_equip": {
        "name": "装备制作活动", "desc": "定制 85 级传说装备",
        "kind": "manual", "ui": "customizedequip",
    },
    "hunt_sweep": {
        "name": "讨伐扫荡", "desc": "选择属性、已解锁关卡与队伍，按次数循环扫荡，无掉落自动停止",
        "kind": "manual", "ui": "sweep", "sweepKind": "hunt",  # 前端自定义渲染，走 /api/sweep/* 而非 /api/tasks/run
    },
    "element_sweep": {
        "name": "元素探索", "desc": "选择属性、已解锁关卡与队伍，按次数循环扫荡，无掉落自动停止",
        "kind": "manual", "ui": "sweep", "sweepKind": "elf",
    },
    "main_story": {
        "name": "主线关卡", "desc": "自动推进主线关卡",
        "kind": "manual", "ui": "main_story",
    },
    "activity_scene": {
        "name": "活动关卡", "desc": "扫荡、自动推进活动关卡，领取故事与成就奖励",
        "kind": "manual", "ui": "activity",  # 前端自定义渲染，走 /api/activity/* 而非 /api/tasks/run
    },
    "abyss_auto": {
        "name": "虚构深渊", "desc": "配置队伍，自动进行战斗",
        "fn": task_abyss_auto, "kind": "manual", "ui": "abyss",
    },
}


@resources.pinned
def run_task(client: GameClient, task_id: str, params: dict | None = None,
             runtime: dict | None = None,
             on_partial: Callable[[dict], None] | None = None) -> dict:
    if task_id not in TASKS:
        raise GameError(f"未知任务: {task_id}")
    meta = TASKS[task_id]
    fn = meta.get("fn")
    if fn is None:
        raise GameError(f"任务 {task_id} 无执行函数（前端自定义 UI 任务，应走专用接口）")
    # wantsRuntime 的任务需要第三参：该账号跨轮次保留的退避与确认状态。
    if meta.get("wantsRuntime"):
        if meta.get("streamsResults"):
            return fn(client, params, runtime if runtime is not None else {}, on_partial)
        return fn(client, params, runtime if runtime is not None else {})
    # 只给接受第二个形参的任务传参。
    if len(inspect.signature(fn).parameters) >= 2:
        return fn(client, params)
    return fn(client)


def run_auto_tasks(client: GameClient,
                   on_result: Callable[[dict], None] | None = None,
                   should_stop: Callable[[], bool] | None = None) -> list[dict]:
    """会话启动任务，每项完成后立即报告结果。"""
    results = []
    for tid, t in TASKS.items():
        if t.get("kind") != "always":
            continue
        if should_stop is not None and should_stop():
            break
        try:
            task_step(name=t["name"])
            r = run_task(client, tid)
        except TaskDeferred:
            break
        except Exception as e:
            r = {"ok": False, "detail": network_error_message(e, "执行失败") or str(e)}
        result = {"id": tid, "name": t["name"], **r}
        results.append(result)
        if on_result is not None:
            on_result(result)
    return results


def run_toggle_tasks(client: GameClient, task_ids: list[str], params: dict | None = None,
                     runtime: dict | None = None,
                     on_partial: Callable[[dict], None] | None = None) -> list[dict]:
    """按前端开关执行 toggle 类任务。params 为 {task_id: {...}} 或全局 dict。

    runtime: {task_id: {...}} 每任务的跨轮次运行时状态（冷却、退避与邮件确认）。
    由 accounts.Account 持有并原地改写，所以调用方不需要读回返回值。
    """
    params = params or {}
    runtime = runtime if runtime is not None else {}
    results = []
    for tid in task_ids:
        t = TASKS.get(tid)
        if not t or t.get("kind") != "toggle":
            continue
        p = params.get(tid, params)  # 支持按任务传参或共享参数
        try:
            emit = None
            if on_partial is not None and t.get("streamsResults"):
                def emit(partial, task_id=tid, task=t):
                    on_partial({"id": task_id, "name": task["name"], **partial})
            r = run_task(client, tid, p, runtime.setdefault(tid, {}), emit)
        except TaskDeferred as error:
            r = {"ok": True, "skipped": True, "deferred": True, "detail": str(error)}
        except Exception as e:
            r = {"ok": False, "detail": network_error_message(e, "执行失败") or str(e)}
        results.append({"id": tid, "name": t["name"], **r})
    return results


def _list_by_kind(kind: str) -> list[dict]:
    return [
        {"id": tid, "name": t["name"], "desc": t["desc"],
         "wantsBuyTargets": t.get("wantsBuyTargets", False),
         "wantsCount": t.get("wantsCount", False),
         "ui": t.get("ui", ""), "sweepKind": t.get("sweepKind", "")}
        for tid, t in TASKS.items()
        if t.get("kind") == kind
    ]


def needs_fresh_state(task_ids: list[str]) -> bool:
    """这批任务里是否有"判定依赖每日重置字段"的（需要先刷新账号快照）。"""
    return any(TASKS.get(tid, {}).get("needsFreshState") for tid in task_ids or [])


def toggle_tasks() -> list[dict]:
    """登录后按开关执行的自动任务（前端"自动功能"区）。"""
    return _list_by_kind("toggle")


def manual_tasks() -> list[dict]:
    """手动列表任务。"""
    return _list_by_kind("manual")


def next_claim_times(state: dict, params: dict | None = None, *,
                     runtime: dict | None = None, now_ms: int | None = None,
                     local_now_ms: int | None = None) -> dict:
    """各定时 toggle 任务的"下次可领时间"，供前端在开关旁展示。

    返回 {task_id: {"nextMs": 毫秒时间戳 or None, "ready": bool}}。
    读的是 account_state 缓存（登录快照 + 每次领取后的写回），比较绝对时间戳，
    与任务内部的到点判断同源，所以展示与实际巡检行为一致。
      - month_signin: 每次成功登录后一次，成功后等待下一次登录或每日快照刷新
      - send_meal: 账号快照刷新后 / 晚间 20:00:05，runtime 带账号刷新档期与邮件确认状态
      - reactor: 上次领取 + 12h + 5s
      - 基地生产中心三项: 各自 NextCanReceive*Time + 5s
      - dispatch: 最早一个未完成派遣的 FinishTime + 5s（全空/全完成则视为可领/无）
      - shop_free: 货架 LastResetTime + 1h1s，缺少时间戳时返回 None + ready=True
      - abyss_sweep / free_summon: 不是计时型，靠 `blocked`/`note` 两个附加键表达
        状态（blocked 非空 = 前端把开关置灰并显示原因，与任务内部的拒绝条件同源）
    """
    state = state or {}
    now_ms = int(datetime.now(tz=timezone.utc).timestamp() * 1000) if now_ms is None else int(now_ms)
    # Game comparisons use server time; the API continues returning local
    # deadlines so Date.now() countdowns and relative retries share one scale.
    offset = 0 if local_now_ms is None else int(local_now_ms) - now_ms
    out: dict = {}
    out["month_signin"] = month_signin_status((runtime or {}).get("month_signin"), now_ms)
    out["send_meal"] = send_meal_status(state, (runtime or {}).get("send_meal"), now_ms,
                                      local_now_ms=local_now_ms)
    out['activity_vote'] = voting_status(state, (params or {}).get('activity_vote'),
                                         (runtime or {}).get('activity_vote'), now_ms=now_ms)
    if out['activity_vote']['nextMs'] is not None:
        out['activity_vote']['nextMs'] += offset
    out['anniversary'] = anniversary_status(state, (params or {}).get('anniversary'),
                                           (runtime or {}).get('anniversary'), now_ms=now_ms)
    out['anniversary']['localNowMs'] = now_ms + offset
    if out['anniversary']['nextMs'] is not None:
        out['anniversary']['nextMs'] += offset
    out['activity_store'] = activity_store_status(state, (params or {}).get('activity_store'),
                                                 (runtime or {}).get('activity_store'), now_ms=now_ms)
    if out['activity_store']['nextMs'] is not None:
        out['activity_store']['nextMs'] += offset

    daily = daily_achievement_status(state)
    weekly = weekly_achievement_status(state)
    options = achievement_options((params or {}).get("daily_achievement"))
    progress = {"daily": daily, "weekly": weekly}
    claimable = [static_id for period, status in progress.items() if options[period]
                 for static_id in status["claimableIds"]]
    notes = [
        (f"{ACHIEVEMENT_GROUPS[period][0]}积分 {status['score']}" if status["available"]
         else f"{ACHIEVEMENT_GROUPS[period][0]}进度未同步")
        for period, status in progress.items()
    ]
    if any(options.values()):
        notes.append(f"{len(claimable)} 项可领取" if claimable else "等待任务状态更新")
    else:
        notes.append("未勾选每日或每周成就领取")
    out["daily_achievement"] = {
        "nextMs": None,
        "ready": bool(claimable),
        "score": daily["score"],
        "weeklyScore": weekly["score"],
        "claimableIds": claimable,
        "note": " · ".join(notes),
        "noteParts": notes,
    }
    def entry(next_ms):
        return {"nextMs": next_ms + offset if next_ms is not None else None,
                "ready": (next_ms is None or now_ms >= next_ms)}

    # 动力转换与执行共用服务器档期，包含 5 秒余量。
    reactor = state.get("ArkReactorData", {}) or {}
    out["reactor"] = entry(reactor_next_ms(reactor))

    # 基地生产中心三项
    lab = state.get("ArkStarForceLabData", {}) or {}
    for tid, (_disp, field, _route) in zip(
        ("sf_potion", "sf_starforce", "sf_tesseract"), STARFORCE_REWARDS
    ):
        out[tid] = entry(_starforce_claim_ms(lab, field))

    out["sf_tesseract"]["charge"] = tesseract_charge_status(lab, now_ms)
    if out["sf_tesseract"]["charge"].get("nextMs") is not None:
        out["sf_tesseract"]["charge"]["nextMs"] += offset

    # 派遣任务：取最早的未完成 FinishTime；无派遣任务则 ready
    quests = (state.get("ArkHighCommandData", {}) or {}).get("DispatchedQuests") or []
    finishes = [fm + game_clock.TASK_BOUNDARY_GRACE_MS
                for fm in (_ms(q.get("FinishTime")) for q in quests) if fm is not None]
    pending = [fm for fm in finishes if fm > now_ms]
    # 部分派遣已完成时仍须立即处理，不能被其它槽位未来的 FinishTime 挡住。
    out["dispatch"] = entry(min(pending) if pending and len(pending) == len(finishes) else None)

    # 免费刷商店：游戏不下发"下次免费刷新时刻"（整份登录快照 70692 个字段里没有；
    # 对照 PVP 是有 NextCanFreeRefreshEnemyTime 的，所以不是没找到而是确实不存在）。
    # 但货架记录带 LastResetTime = 上次刷新时刻，免费冷却实测 1 小时（用户在游戏内
    # 看到刷新后冷却显示 59 分钟，加上秒数即 1h；抓包侧免费成功时货架年龄 1.01h/2.78h，
    # 且刚刷完立刻再刷必得 CantReset）。工具留 1 秒余量：下次免费时刻 = LastResetTime + 1h1s。
    # 刷新后 game_client._apply_store_records 会把新 LastResetTime 写回缓存，倒计时自走。
    out["shop_free"] = entry(secret_shop_next_free(state))

    # 虚拟幻境：提示只报当前最高层（用户定，不再堆同步器余量/门槛说明——
    # 门槛已写在任务描述里）。未达门槛仍要 blocked 把开关置灰。
    prog = abyss_progress(state)
    floor_txt = f"当前最高 {prog['floor']} 层" if prog["floor"] else "尚无通关记录"
    if prog["floor"] < ABYSS_MIN_FLOOR:
        out["abyss_sweep"] = {"nextMs": None, "ready": False, "blocked": floor_txt}
    else:
        out["abyss_sweep"] = {"nextMs": None, "ready": prog["sync"] > 0,
                              "note": floor_txt}

    out["free_summon"] = free_summon_status(state, (runtime or {}).get("free_summon"), now_ms=now_ms)
    return out
