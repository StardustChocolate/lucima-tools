"""平台无关的核心业务逻辑。

本模块不依赖任何 Web 框架。每个函数对应一个 API 端点，返回可 JSON 序列化的
dict；出错时抛 ApiError(status, message)，由 server 层转成对应的 HTTP 响应。
Windows(server.py) 与 Android(Chaquopy) 共用本模块。
"""
from __future__ import annotations

from . import runtime_data as resources

import base64
import binascii
import json
import os
import re
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

from . import chip_craft, config, game_clock, game_data, equipment_sale, inventory_sale
from . import accounts, summon_history
from .task_state import WaitCancelled, account_task, request_abandoned, state_for, task_step
from . import background_timer
from . import redeem_codes
from .guild import GuildService, describe_error
from .gacha import manager as gacha_jobs, star_index
from .logutil import log, network_error_message
from .game_client import (
    DuplicateLoginError, GameClient, GameError, GameMessage, MaintenanceError, is_duplicate_login_message,
    _instance_id, _object_id,
)
from .portal import (
    PortalCredentialError, PortalError, access_token_expires_at, access_token_needs_refresh,
    portal_login_v2, portal_refresh_v2,
)
from .tasks import (
    TASKS, run_task, run_toggle_tasks, toggle_tasks, manual_tasks,
    shop_reset, shop_buy_index, secret_shop_records, shop_free_options, sync_shop_selection,
    star_source_query, star_source_refresh, star_source_buy,
    customized_equip_query, customized_equip_choose_set, customized_equip_choose_part,
    customized_equip_choose_main, customized_equip_reset, customized_equip_refresh,
    customized_equip_choose_sub, customized_equip_reward, UnknownEquipmentError,
    HUNT_ELEMENTS, HUNT_SWEEP_CANDIDATES, SWEEP_KINDS, hunt_sweep_scenes,
    ELEMENT_SWEEP_ELEMENTS, element_sweep_scenes,
    list_teams, sweep_once,
    activity_scenes, query_support_friends, activity_once, cleanup_urgent_missions,
    support_brief, trim_support_entry, query_support_players, query_support_card,
    store_shelves, store_buy,
    item_name, parse_equipment, _collect_items, _fmt_items, mailbox_snapshot, _query_mail, abyss_scenes, abyss_scene_effects,
    abyss_role_briefs, normalize_abyss_config, abyss_claim_rewards,
)


class ApiError(Exception):
    """业务错误，携带 HTTP 状态码。server 层据此返回。"""

    def __init__(self, status: int, message: str, *, request_error: Exception | None = None):
        network = network_error_message(request_error) if request_error is not None else None
        self.status = status
        self.message = network or message
        self.network_error = bool(network)
        super().__init__(self.message)


# ---------- 资源目录 ----------
# 桌面：项目根；Android：入口通过 ARK_ASSET_ROOT 指向解包后的 assets 目录。
ROOT_DIR = Path(os.environ.get("ARK_ASSET_ROOT", Path(__file__).resolve().parent.parent))
FRONTEND_DIR = ROOT_DIR / "frontend"
ASSETS_DIR = ROOT_DIR / "assets"
AVATAR_DIR = ASSETS_DIR / "avatars"


# ---------- 多账号会话 ----------
# 会话状态全部移到 accounts 模块（每账号一个 Account，含 client/开关/日志/调度线程）。
# 每个 API 端点带一个 account(email) 参数选择目标账号。


# ---------- 货币/资源 StaticID 映射（实抓确认） ----------
CURRENCY_IDS = {
    "gold": "1",      # 金币
    "diamond": "2",   # 钻石
    "stamina": "3",   # 体力（Count=当前，TimeCollect.MaxCount=上限，可溢出）
    "flag": "4",      # 旗帜（同为随时间恢复型，MaxCount=5）
    "recruit": "5",   # 绿票 招募契约
    "mystery": "6",   # 黄票 神秘契约
    "galaxy": "7",    # 银河契约（月签到第28天奖励，实抓确认）
    "battery": "37",  # 能源电池
}

_AVATAR_INDEX: dict[str, str] | None = None


def _avatar_index() -> dict[str, str]:
    """HeroID(如 H076) -> 头像文件名。懒加载，扫描 avatars 目录一次。"""
    global _AVATAR_INDEX
    if _AVATAR_INDEX is None:
        idx: dict[str, str] = {}
        if AVATAR_DIR.exists():
            for f in AVATAR_DIR.iterdir():
                hid = f.stem.split("_", 1)[0]
                idx[hid] = f.name
        _AVATAR_INDEX = idx
    return _AVATAR_INDEX


def avatar_url(hero_id: str | None) -> str | None:
    fname = _avatar_index().get(hero_id) if isinstance(hero_id, str) and hero_id else None
    return f"/assets/avatars/{fname}" if fname else None


def _customized_equip_end_ms(state: dict) -> int | None:
    """制作活动的截止时间来自账号排期，缺失或无时限时不推测日期。"""
    settings = (state.get("ActivityDBSettingContainer") or {}).get("SettingList") or []
    setting = next((row for row in settings if isinstance(row, dict)
                    and row.get("ActivityID") == "CustomizedCraft"), None)
    if not setting or game_data.enabled(setting.get("IsIgnoreTime")):
        return None
    try:
        if game_data.enabled(setting.get("IsRepeat")) or int(setting.get("OffDays") or 0) > 0:
            _, end = game_data.activity_window(setting, time.time())
        else:
            end = game_data.timestamp(setting.get("EndTime"))
        return int(end * 1000) if end > 0 else None
    except (GameError, TypeError, ValueError, OverflowError):
        return None


def summarize(state: dict, *, gauges: dict | None = None) -> dict:
    """从庞大的登录响应里抽取要展示的关键信息。"""
    info = state.get("Info", {})

    def oid(d):
        return d.get("$oid") if isinstance(d, dict) else d

    def ms(d):
        return d.get("$date") if isinstance(d, dict) else d

    items = {it.get("StaticID"): it for it in state.get("ItemContainer", {}).get("Items", [])}

    def count(sid):
        it = items.get(sid)
        return it.get("Count", 0) if it else 0

    def gauge(sid):
        it = items.get(sid, {})
        return {
            "current": it.get("Count", 0),
            "max": (it.get("TimeCollect") or {}).get("MaxCount"),
        }

    return {
        "name": info.get("Name"),
        "level": info.get("LV"),
        "cuid": info.get("CUID"),
        "leaderSID": info.get("LeaderSID"),
        "avatar": avatar_url(info.get("LeaderSID")),
        "aid": oid(info.get("_id")),
        "loginTime": ms(info.get("LoginTime")),
        "customizedEquip": {
            "points": count("CEAP"),
            "endTime": _customized_equip_end_ms(state),
        },
        "currencies": {
            "gold": count(CURRENCY_IDS["gold"]),
            "diamond": count(CURRENCY_IDS["diamond"]),
            "battery": count(CURRENCY_IDS["battery"]),
            "recruit": count(CURRENCY_IDS["recruit"]),
            "mystery": count(CURRENCY_IDS["mystery"]),
            "galaxy": count(CURRENCY_IDS["galaxy"]),
        },
        "stamina": (gauges or {}).get("stamina", gauge(CURRENCY_IDS["stamina"])),
        "flag": (gauges or {}).get("flag", gauge(CURRENCY_IDS["flag"])),
    }


def _resource_gauges(acc) -> dict:
    getter = getattr(acc.client, "resource_gauges", None)
    return getter() if callable(getter) else {}


# ---------- 团员 / 物品清单（基本信息页展示） ----------
# 潜能等级 = 团员 ImprintLV（潜能突破级别）。1~7 依次 D→C→B→A→S→SS→SSS，
# 0=尚未开发（前端不挂徽章）。上限 SSS，已用满级号 251 团员数据核实。
GRADE_BY_IMPRINT = {1: "D", 2: "C", 3: "B", 4: "A", 5: "S", 6: "SS", 7: "SSS"}

_ITEM_RANK: dict | None = None
_ITEM_CATEGORY: dict | None = None
_ROLE_ELEMENT: dict | None = None
_ROLE_JOB: dict | None = None


def _item_rank() -> dict:
    return _ITEM_RANK if _ITEM_RANK is not None else resources.read_json("backend/item_rank.json", {})


def _item_category() -> dict:
    return _ITEM_CATEGORY if _ITEM_CATEGORY is not None else resources.read_json("assets/item_categories.json", {})


def _item_category_fallback(sid: str) -> str:
    """兼容未带分类索引的旧资源包；新资源以官方数据表生成结果为准。"""
    if sid == "38" or sid.startswith(("EC", "AC", "UEC", "UAC")):
        return "enhancement"
    if sid == "74" or (sid.startswith("R") and sid[1:].isdigit()):
        return "element"
    if sid.startswith("CR"):
        return "crystal"
    if sid.startswith("AH"):
        return "activity"
    if sid.startswith("C") and sid[1:].isdigit():
        return "catalyst"
    if sid.isdigit():
        return "wealth"
    return "other"


def _role_element() -> dict:
    return _ROLE_ELEMENT if _ROLE_ELEMENT is not None else resources.read_json("assets/role_elements.json", {})


def _role_job() -> dict:
    return _ROLE_JOB if _ROLE_JOB is not None else resources.read_json("assets/role_jobs.json", {})


# LineRoleInfo.Get_ToNextLVIntimacy uses level-local points; level 10 is full.
_INTIMACY_THRESHOLDS = (5, 45, 50, 100, 150, 200, 250, 300, 400)


def _role_contacts(state):
    contacts = {}
    for row in (state.get("LineRoleDataContainer") or {}).get("RoleList") or []:
        info = row.get("Info") or {}
        if info.get("StaticID"):
            contacts[info["StaticID"]] = info
    return contacts


def _role_intimacy(contact):
    level = min(len(_INTIMACY_THRESHOLDS) + 1, max(1, int(contact.get("IntimacyLV") or 1)))
    target = _INTIMACY_THRESHOLDS[level - 1] if level <= len(_INTIMACY_THRESHOLDS) else 0
    return {"level": level, "points": int(contact.get("Intimacy") or 0), "next": target}


def _add_role_display_data(state: dict, heroes: list[dict]) -> None:
    elements, jobs, stars = _role_element(), _role_job(), star_index()
    contacts = _role_contacts(state)
    for hero in heroes:
        sid = hero["staticId"]
        # Copies have separate combat levels but share a single Line contact.
        hero.update(
            avatar=avatar_url(sid), grade=GRADE_BY_IMPRINT.get(int(hero.get("imprint") or 0), ""),
            element=elements.get(sid), job=jobs.get(sid), initialStar=stars.get(sid),
            intimacy=_role_intimacy(contacts.get(sid, {})),
        )


def _roster_items(raw_items: list[dict]) -> list[dict]:
    """Project stackable inventory into the visible warehouse list."""
    rank = _item_rank()
    category = _item_category()
    shown = set(CURRENCY_IDS.values())
    items = []
    for it in raw_items:
        sid = str(it.get("StaticID", ""))
        if not sid or sid in shown or (it.get("Count") or 0) <= 0:
            continue
        items.append({
            "id": sid,
            "name": item_name(sid),
            "count": it.get("Count", 0),
            "rank": rank.get(sid, 0),
            "category": category.get(sid) or _item_category_fallback(sid),
        })
    items.sort(key=lambda item: (-(item["rank"] or 0), item["id"]))
    return items


def _roster(state: dict) -> dict:
    """从登录快照抽取团员与物品清单，供基本信息页展示。

    团员来自 RoleDataContainer.Roles；物品来自 ItemContainer.Items，
    但排除已在顶部单独展示的资源（金币/钻石/能源电池/能源/旗帜/招募/神秘/银河），
    避免与顶部资产列重复。
    """
    heroes = []
    for r in state.get("RoleDataContainer", {}).get("Roles", []):
        sid = str(r.get("StaticID", ""))
        imp = int(r.get("ImprintLV") or 0)
        heroes.append({
            "id": sid,
            "roleId": _instance_id(r),
            "staticId": sid,
            "name": item_name(sid),
            "level": r.get("LV"),
            "imprint": imp,
            "star": r.get("Star"),
            "awaken": r.get("AwakenLV"),
        })
    _add_role_display_data(state, heroes)
    # 排序：星级 > 潜能 > 等级 > ID
    heroes.sort(key=lambda h: (-(h["star"] or 0), -(h["imprint"] or 0),
                               -(h["level"] or 0), h["id"]))

    return {"heroes": heroes,
            "items": _roster_items(state.get("ItemContainer", {}).get("Items", []))}


def _inventory_meta(acc) -> dict:
    getter = getattr(acc.client, "inventory_meta", None)
    if not callable(getter):
        return {}
    meta = getter(include_equipment=True)
    if not isinstance(meta, dict):
        return {}
    return meta


def inventory(account: str, since: int | None = None, epoch: str | None = None) -> dict:
    """Read versioned item changes from memory, without contacting the game."""
    acc = _require(account, allow_disconnected=True)
    snapshot = acc.client.inventory_snapshot(since=since, epoch=epoch)
    shown = set(CURRENCY_IDS.values())
    removed = set(snapshot["removed"])
    removed.update(str(item["StaticID"]) for item in snapshot["items"]
                   if (item.get("Count") or 0) <= 0)
    return {
        "inventory": {**snapshot, "items": _roster_items(snapshot["items"]),
                      "removed": sorted(removed - shown)},
        "inventoryEpoch": snapshot["epoch"],
        "inventoryRevision": snapshot["revision"],
        "status": summarize(acc.client.account_state or {}, gauges=_resource_gauges(acc)),
    }


@resources.pinned
def roster_equipment(account: str, since: int | None = None, epoch: str | None = None) -> dict:
    """仅在打开背包装备时解析卡片，穿戴者按角色实例关联。"""
    acc = _require(account, allow_disconnected=True)
    snapshot = acc.client.equipment_snapshot(since=since, epoch=epoch)
    owners = snapshot.pop("owners")
    cards = []
    for key, row in snapshot["items"].items():
        card = parse_equipment(row)
        card["id"] = key
        owner = _object_id(row.get("EquipRole"))
        if owner:
            sid = owners.get(owner)
            card["wearer"] = {"name": item_name(sid) if sid else "未知团员", "avatar": avatar_url(sid)}
        cards.append(card)
    return {"equipment": {**snapshot, "items": cards}}


def roster(account: str) -> dict:
    """GET /api/roster —— 背包首屏只返回团员、物品清单和装备数量。

    道具由 /api/inventory 继续同步，装备详情由 /api/roster/equipment 按需读取。
    """
    acc = accounts.get(account or "")
    if not acc or not acc.client.account_state:
        raise ApiError(401, "账号未登录")
    snapshot = acc.client.inventory_snapshot()
    state = {**acc.client.account_state, "ItemContainer": {"Items": snapshot["items"]}}
    return {**_roster(state), **_inventory_meta(acc), "inventoryEpoch": snapshot["epoch"],
            "inventoryRevision": snapshot["revision"]}


# ---------- bootstrap / 登录 ----------
_AUTH_REFRESH_LOCKS: dict[str, threading.Lock] = {}
_AUTH_REFRESH_LOCKS_GUARD = threading.Lock()
_SESSION_OPERATIONS: dict[str, str] = {}
_SESSION_OPERATIONS_LOCK = threading.Lock()


@contextmanager
def _session_operation(account: str | None, action: str):
    """Reserve this account across requests without blocking other accounts' logins."""
    key = (account or "").strip().casefold()
    with _SESSION_OPERATIONS_LOCK:
        if key in _SESSION_OPERATIONS:
            raise ApiError(409, f"该账号正在{_SESSION_OPERATIONS[key]}，请稍候")
        _SESSION_OPERATIONS[key] = action
    try:
        yield
    finally:
        with _SESSION_OPERATIONS_LOCK:
            del _SESSION_OPERATIONS[key]


def _auth_refresh_lock(email: str) -> threading.Lock:
    with _AUTH_REFRESH_LOCKS_GUARD:
        return _AUTH_REFRESH_LOCKS.setdefault(email, threading.Lock())


def _auth_version(auth: dict) -> tuple[float, int]:
    return (
        access_token_expires_at(str(auth.get("access_token") or "")) or 0.0,
        int(auth.get("saved_at") or 0),
    )


def _refresh_account_auth(email: str, auth: dict, force: bool = False) -> dict:
    """按需续期并原子覆盖安全存储；同一账号并发请求只允许一个进入门户。"""
    if not force and not access_token_needs_refresh(str(auth.get("access_token") or "")):
        return auth
    with _auth_refresh_lock(email):
        record = config.load_accounts(email).get(email) or {}
        latest = record.get("auth")
        if latest and latest.get("access_token") != auth.get("access_token"):
            latest_is_usable = not access_token_needs_refresh(
                str(latest.get("access_token") or "")
            )
            if latest_is_usable and _auth_version(latest) >= _auth_version(auth):
                auth.clear()
                auth.update(latest)
                return auth
        if not force and not access_token_needs_refresh(str(auth.get("access_token") or "")):
            return auth
        try:
            refreshed = portal_refresh_v2(auth)
        except PortalCredentialError as error:
            if latest and record.get("auth_blob"):
                if (latest.get("access_token"), latest.get("refresh_token")) != (
                    auth.get("access_token"), auth.get("refresh_token")
                ):
                    raise PortalError("已保存的凭证已变更，请重试") from error
                try:
                    marked = config.mark_auth_rejected(email, record["auth_blob"])
                except RuntimeError as save_error:
                    log.warning("账号 %s 的凭证状态无法保存: %s", email, save_error)
                else:
                    if not marked:
                        raise PortalError("已保存的凭证已变更，请重试") from error
            raise
        # Refresh Token 通常会轮换，必须先安全落盘再让运行中的客户端采用新值。
        config.save_account(email, auth=refreshed)
        auth.clear()
        auth.update(refreshed)
        log.info("账号 %s 的登录令牌已无感续期", email)
        return auth


def _bootstrap_and_register(email: str, auth: dict) -> accounts.Account:
    """用 V2 Token 建立游戏会话并登记在线账号。"""
    client = GameClient(
        auth["access_token"],
        login_id=auth["user_id"],
        login_common=config.android_login_common(auth["device_id"]),
        auth_refresher=lambda force=False: _refresh_account_auth(email, auth, force),
    )
    try:
        client.bootstrap()
    except PortalError as e:
        client.close()
        log.warning("账号 %s 登录凭证续期失败: %s", email, e)
        if isinstance(e, PortalCredentialError):
            raise ApiError(401, "登录凭证已失效，请重新输入密码登录") from e
        raise ApiError(503, "登录凭证暂时无法续期，请稍后重试") from e
    except Exception as e:
        client.close()
        log.exception("游戏 bootstrap 失败: %s", e)
        raise ApiError(400, f"游戏登录失败: {e}", request_error=e)
    return accounts.add(email, client, {"userId": auth["user_id"]})


def connection_status(account: str | None) -> dict | None:
    """Return the in-memory game-session status for an online account."""
    acc = accounts.get(account or "")
    if not acc:
        return None
    getter = getattr(acc.client, "connection_status", None)
    if callable(getter):
        try:
            value = getter()
            if isinstance(value, dict):
                changed_at = value.get("changedAt")
                if isinstance(changed_at, bool) or not isinstance(changed_at, (int, float)):
                    changed_at = None
                return {
                    "connected": bool(value.get("connected", True)),
                    "reason": value.get("reason"),
                    "changedAt": int(changed_at) if changed_at is not None else None,
                    "maintenance": bool(value.get("maintenance")),
                    "maintenanceEpoch": value.get("maintenanceEpoch", 0),
                }
        except Exception:
            pass
    return {"connected": True, "reason": None, "changedAt": None}


def attach_connection(result: dict, account: str | None) -> dict:
    """Attach session and inventory versions to account API responses."""
    if not isinstance(result, dict):
        return result
    status = connection_status(account)
    if status is None:
        return result
    acc = accounts.get(account or "")
    return {**(_inventory_meta(acc) if acc else {}), **result, "connection": status}


def _account_payload(acc: accounts.Account) -> dict:
    """登录/切换账号后返回给前端的统一负载。"""
    state = acc.client.account_state or {}
    payload = {
        "account": acc.email,
        "status": summarize(state, gauges=_resource_gauges(acc)),
        "nextClaims": acc.next_claims(),
        "toggles": acc.toggles,
        "params": acc.params,
        "guild": acc.guild_snapshot(),
        # 新前端缓冲从头补读，包含测试页恢复时已经产生的后台日志。
        "logSeq": 0,
        "stateRevision": acc.state_revision,
        "stateSyncedAt": acc.state_synced_at,
        "stateSyncError": acc.state_sync_error,
        "redeemCodes": redeem_codes.get_state((acc.params.get("redeem_code") or {}).get("codes")),
        "connection": connection_status(acc.email),
        **_inventory_meta(acc),
    }
    if acc.portal:
        payload["portal"] = {
            "nickname": acc.portal.get("nickname") or acc.portal.get("nickName"),
            "userId": acc.portal.get("userId"),
        }
    return payload


def _require(account: str | None, *, allow_disconnected: bool = False) -> accounts.Account:
    acc = accounts.get(account or "")
    if not allow_disconnected:
        status = connection_status(account)
        if status and not status.get("connected", True):
            if status.get("reason") == "maintenance":
                raise ApiError(409, "游戏维护中，等待维护结束后自动重登" if status.get("maintenance")
                               else "维护后等待重新登录，任务保持停止")
            raise ApiError(409, "[重复登录] 当前连接已断开")
    if not acc:
        raise ApiError(401, "账号未登录或已下线")
    return acc


@contextmanager
def _guild_account(account):
    acc = _require(account)
    with account_task(acc, "佣兵团", "手动操作", blocking=False) as acquired:
        if not acquired:
            raise ApiError(409, "当前账号正在执行任务，请稍后再试")
        try:
            if accounts.get(acc.email) is not acc:
                raise ApiError(401, "登录会话已变更，请使用当前账号")
            acc.require_current_day()
            with acc._request_scope(guild_task=True):
                yield acc
        except (GameError, GameMessage) as error:
            status = 409 if is_duplicate_login_message(error) else 400
            raise ApiError(status, describe_error(error)) from error


def guild_overview(account):
    with _guild_account(account) as acc:
        try:
            acc.refresh_guild_locked()
            return {"ok": True, **_status_snapshot(acc)}
        finally:
            acc._wake.set()


def guild_action(account, action, data=None):
    data = data or {}
    with _guild_account(account) as acc:
        if action == "checkin" or acc.guild_runtime.get("enteredRevision") != acc.state_revision:
            acc.refresh_guild_locked(log_success=False)
        service = GuildService(acc.client, acc.guild_runtime)
        if action == "checkin":
            result = service.snapshot()
        elif action == "attendance":
            result = service.attendance()
        elif action == "buy":
            result = service.buy(data.get("itemId"), data.get("count", 1))
        else:
            raise ApiError(400, "未知佣兵团操作")
        return {"ok": True, "result": result, **_status_snapshot(acc)}


def guild_store_buy(account, data):
    from .guild_store import GuildStoreService
    with _guild_account(account) as acc:
        store = GuildStoreService(GuildService(acc.client, acc.guild_runtime))
        try:
            count = store.buy(data.get('id'), data.get('count', 1))
            row = next(row for row in store.snapshot()['goods'] if row['id'] == data.get('id'))
            acc.push_log({'id': 'guild_store', 'name': '团员商店', 'ok': True,
                          'detail': f"已购买{row['name']} ×{count * row['amount']}"}, '主动·')
        finally:
            acc._guild_revision += 1
            acc._wake.set()
        return {'ok': True, **_status_snapshot(acc)}


# ---------- 端点处理（平台无关） ----------
def _saved_login_profile(acc) -> dict:
    info = (acc.client.account_state or {}).get("Info") or {}
    return {key: value for key, value in (("name", info.get("Name")), ("leader_sid", info.get("LeaderSID")))
            if isinstance(value, str) and value}


def login(account: str, password: str) -> dict:
    """精简 V2 登录。密码仅用于本次请求，成功后只持久化加密 Token。"""
    account = (account or "").strip()
    if not account:
        raise ApiError(400, "账号不能为空")
    if not password:
        raise ApiError(400, "请输入密码，或使用该账号已保存的 Token 登录")
    with _session_operation(account, "登录"):
        try:
            auth = portal_login_v2(account, password, config.get_device_id())
        except PortalError as e:
            log.warning("V2 门户登录失败: %s", e)
            raise ApiError(400, f"门户登录失败：{e}")
        acc = _bootstrap_and_register(account, auth)
        try:
            config.save_account(account, auth=auth, **_saved_login_profile(acc))
        except Exception as e:
            accounts.remove(account)
            log.exception("账号 %s 的登录 Token 无法安全保存: %s", account, e)
            raise ApiError(500, f"登录令牌无法安全保存：{e}")
        return _account_payload(acc)


def login_saved(account: str) -> dict:
    """使用本机安全存储中的 V2 Token 恢复游戏会话。"""
    account = (account or "").strip()
    if not account:
        raise ApiError(400, "账号不能为空")
    with _session_operation(account, "登录"):
        record = config.load_accounts(account).get(account)
        if not record:
            raise ApiError(404, "没有找到该账号的本地登录凭证")
        if record.get("auth_rejected"):
            raise ApiError(401, "登录凭证已失效，请重新输入密码登录")
        if record.get("auth_error"):
            raise ApiError(401, "本地 Token 无法解密，请重新输入密码登录")
        auth = record.get("auth")
        if not auth:
            raise ApiError(401, "该账号没有已保存的 Token，请重新输入密码登录")
        acc = _bootstrap_and_register(account, auth)
        profile = _saved_login_profile(acc)
        if any(value != record.get(key) for key, value in profile.items()):
            try:
                config.save_account(account, **profile)
            except Exception as error:
                log.warning("账号 %s 的登录头像或昵称无法保存: %s", account, error)
        return _account_payload(acc)


def start_account_tasks(account: str | None) -> dict:
    """前端主界面就绪后激活后台任务，不等待游戏任务完成。"""
    acc = _require(account)
    try:
        started = acc.start_scheduler()
    except RuntimeError as e:
        raise ApiError(409, str(e)) from e
    return {"ok": True, "started": started}


def list_accounts() -> dict:
    """账号列表：在线账号（带状态）+ 存档里的离线账号。供左下角切换器展示。"""
    online = {a.email: a for a in accounts.all_accounts()}
    saved = config.load_accounts()
    order = {e: (saved.get(e, {}).get("order", i)) for i, e in enumerate(
        list(saved.keys()) + [e for e in online if e not in saved])}
    emails = sorted(set(list(saved.keys()) + list(online.keys())), key=lambda e: order.get(e, 999))
    items = []
    for email in emails:
        acc = online.get(email)
        rec = saved.get(email, {})
        auth = rec.get("auth")
        expired_without_refresh = bool(auth and not auth.get("refresh_token") and
                                       access_token_needs_refresh(auth.get("access_token", "")))
        token_error = bool(rec.get("auth_error") or rec.get("auth_rejected") or expired_without_refresh)
        item = {
            "account": email,
            "name": rec.get("name"),
            "avatar": avatar_url(rec.get("leader_sid")),
            "online": acc is not None,
            "hasToken": bool(auth) and not token_error,
            "tokenError": token_error,
        }
        if acc:
            st = summarize(acc.client.account_state or {})
            item["name"] = st.get("name") or rec.get("name")
            item["level"] = st.get("level")
            item["avatar"] = st.get("avatar") or item["avatar"]
            item["connection"] = connection_status(email)
            item["toggles"] = acc.toggles
            item["params"] = acc.params
            item["logSeq"] = acc.log_seq
            item["stateRevision"] = acc.state_revision
            item["stateSyncedAt"] = acc.state_synced_at
            item["stateSyncError"] = acc.state_sync_error
        items.append(item)
    # iOS may discard the WebKit process while the embedded server stays alive.
    return {"accounts": items, "autoRestore": config.TEST_SERVER or config.PLATFORM == "ios"}


def restore_account(account: str) -> dict:
    """Return an already-live in-memory account without logging in again."""
    if not config.TEST_SERVER and config.PLATFORM != "ios":
        raise ApiError(404, "该接口仅供 start.bat 测试模式使用")
    return _account_payload(_require(account, allow_disconnected=True))


def logout(account: str) -> dict:
    """下线一个在线账号（保留存档，可再连接）。"""
    with _session_operation(account, "下线"):
        accounts.remove(account)
    return {"ok": True}


def delete_account(account: str) -> dict:
    """删除账号：下线 + 清除加密 Token、开关和其他账号设置。"""
    with _session_operation(account, "删除"):
        accounts.remove(account)
        config.delete_account(account)
    return {"ok": True}


def set_toggles(account: str, toggles: dict, params: dict | None = None) -> dict:
    """更新某账号的自动任务开关 + 参数，持久化。后台调度线程下轮据此执行。

    ⚠️ params 是**按任务 key 合并**，不是整体替换。整体替换踩过一个真 bug：竞技场的
    勾选是走 `/api/arena/config` 单独写进 `params["arena_npc"]` 的，而前端内存里那份
    `a.params` 副本还是登录时的旧值（不含 arena_npc）；用户一拨开关，`/api/toggles`
    把那份陈旧副本整体盖回来 → 勾选全没了。合并后，不认识某个 key 的调用方删不掉它。
    （"关闭开关看着正常"只是错觉：关闭同样会清掉后端数据，但前端内存里的 a.arena 还
    在显示勾选；打开时多走一次 refreshStatus 从后端重建，才把丢失暴露出来。）
    """
    acc = _require(account, allow_disconnected=True)
    old_shop = acc.params.get("shop_free")
    if isinstance(toggles, dict):
        acc.toggles = {k: bool(v) for k, v in toggles.items()}
    if isinstance(params, dict):
        merged = dict(acc.params)
        merged.update({key: value for key, value in params.items() if key != "redeem_code"})
        acc.params = merged
    config.save_account(account, toggles=acc.toggles, params=acc.params)
    acc.notify_config_changed()   # 调度线程立刻重算档期，不必等下一个到点时刻
    result = {"ok": True, "toggles": acc.toggles, "params": acc.params}
    if (not acc.toggles.get("shop_free") and old_shop != acc.params.get("shop_free")
            and any(p.source == "auto" for p in acc.shop_guard.pending)):
        with account_task(acc, "秘密商店", "更新待购商品"), resources.pin():
            wanted, scheme, mode = shop_free_options(acc.params.get("shop_free"))
            sync_shop_selection(acc.shop_guard, "auto", secret_shop_records(acc.client.account_state),
                                wanted, scheme if mode == "auto" else None)
            result["nextClaims"] = acc.next_claims()
    return result


def auto_logs(account: str, since: int = 0, *, redeem_sync: str | None = None) -> dict:
    """拉取某账号后台调度产生的新日志（seq > since），供前端增量显示。"""
    acc = accounts.get(account or "")
    if not acc:
        return {"entries": [], "logSeq": 0}
    entries = acc.logs_since(since)
    main_story = _main_story_snapshot(acc.email)
    # 无新日志时也能收到首次同步结果、采集时间与异常恢复，未变化时不重复传整张码表。
    codes = {}
    if redeem_sync is not None and redeem_sync != str(redeem_codes.sync_revision()):
        codes["redeemCodes"] = redeem_codes.get_state((acc.params.get("redeem_code") or {}).get("codes"))
    return {
        "entries": entries,
        "taskStatus": acc.task_state.snapshot() if getattr(acc, "task_state", None) else None,
        **codes,
        # 游标只能指向本次已读取的记录，避免并发写入时跳过新日志。
        "logSeq": entries[-1]["seq"] if entries else since,
        **({"mailClaim": acc.mail_claim_status()} if acc.toggles.get("auto_claim_mail") else {}),
        **({"friendSupportClaim": acc.friend_support_status()} if acc.toggles.get("friend_support") else {}),
        "mailRevision": getattr(acc.client, "_mail_revision", 0),
        "gameDataSnapshot": resources.snapshot().version,
        "stateRevision": acc.state_revision,
        "stateSyncedAt": acc.state_synced_at,
        "stateSyncError": acc.state_sync_error,
        "abyssBattle": _abyss_snapshot(account or ""),
        "activityProgress": activity_progress_snapshot(account or ""),
        "mainStoryRunning": main_story["running"],
        "mainStoryBattle": main_story["battle"],
        "mainStoryStage": main_story["stage"],
        "gacha": gacha_jobs.status(acc),
        "gachaHistoryRevision": summon_history.service.revision(acc),
        "resourceGauges": _resource_gauges(acc),
        "guild": acc.guild_snapshot(),
        **_inventory_meta(acc),
    }


def _status_snapshot(acc) -> dict:
    """从当前(可能已被 NowItem 增量更新的)缓存 account_state 生成 status 快照。

    操作类接口(刷商店/扫荡)复用它把最新货币/资源随响应一起返回，前端每次操作后
    可立即 applyStatus，零额外请求实时反映——招募契约等背包物品同金币一样走
    NowItem 增量，故购买后余额会即时变化。
    """
    st = acc.client.account_state
    if not st:
        return {}
    return {
        "status": summarize(st, gauges=_resource_gauges(acc)),
        "nextClaims": acc.next_claims(),
        "guild": acc.guild_snapshot(),
        "stateRevision": acc.state_revision,
        "stateSyncedAt": acc.state_synced_at,
        "stateSyncError": acc.state_sync_error,
        "redeemCodes": redeem_codes.get_state((acc.params.get("redeem_code") or {}).get("codes")),
        **_inventory_meta(acc),
    }


def status(account: str) -> dict:
    acc = accounts.get(account or "")
    if not acc or not acc.client.account_state:
        raise ApiError(401, "账号未登录")
    # 带上竞技场档期：前端后台轮询有新巡检日志时据此刷新展开页的倒计时，
    # 让后台扫荡完成后"下次挑战时间"自动跟上。不塞进 _status_snapshot——那个还被
    # 刷商店/扫荡的响应复用，没必要每次操作都捎带这份。
    return {**_status_snapshot(acc), "arena": arena_state(acc)}


def refresh_redeem_codes(account: str) -> dict:
    """Update the public table without taking the account lock or calling the game."""
    acc = _require(account, allow_disconnected=True)
    redeem_codes.refresh_if_due(force=True)
    return {"redeemCodes": redeem_codes.get_state((acc.params.get("redeem_code") or {}).get("codes"))}


def refresh_status(account: str) -> dict:
    """手动刷新：重新 AccountHandler.Login 拉全量账号状态。

    游戏没有单独查背包/货币的轻量接口，只有重登能拿到含游戏客户端内变化 + 体力恢复的
    权威全量。故此接口只在用户主动点"刷新"时调用，不做自动轮询（避免频繁重登）。
    """
    with _session_operation(account, "重新登录"):
        acc = _require(account, allow_disconnected=True)
        try:
            with account_task(acc, "重新登录"), resources.pin():
                acc.client.bootstrap()
                # 与后台任务在同一把锁内重置，避免刚完成的体力邮件确认被并发清空。
                acc.reset_task_runtime()
                acc.note_state_refreshed()
        except Exception as e:
            log.exception("刷新（重登）失败: %s", e)
            raise ApiError(400, f"刷新失败: {e}", request_error=e)
        return {**_status_snapshot(acc), "arena": arena_state(acc)}


def arena_state(acc) -> dict:
    """竞技场展开页要的状态：10 个 NPC 的名字 + 各自下次可挑战时刻。

    冷却取 **max(登录快照算出的档期, 本工具扫荡后拿到的 nextMs) + 5 秒**，再和失败退避
    `retryMs` 一起决定闸门。

    快照那份怎么来的：`PVPData.NPCPVPInfoList` 有 30 条(10 NPC × 普通/困难/地狱)，
    每条只有 `{_id, NPCID, NextTime}`、没有难度字段；但**三个难度共享同一个冷却**
    （用户在游戏内确认），所以同 NPCID 三条取 **max** 就是该 NPC 的权威可挑战时刻，
    不需要分辨哪条是地狱级、也不需要额外请求 QueryPVPData。详见
    `tasks.arena_next_times`（含 7/7 实测验证）。
    """
    from .tasks import arena_npcs, arena_next_times, arena_ready_time, arena_flag_status
    rt = acc.task_runtime.get("arena_npc") or {}
    next_map = rt.get("nextMs") or {}
    retry_map = rt.get("retryMs") or {}
    waiting = rt.get("waitingForLogin") or {}
    snap_map = arena_next_times(acc.client.account_state or {})
    params = (acc.params.get("arena_npc") or {})
    picked = [int(x) for x in (params.get("picked") or [])]
    flags = arena_flag_status(acc.client)
    now_ms = int(time.time() * 1000)
    server_now_ms = game_clock.now_ms(acc.client)
    items = []
    for it in arena_npcs():
        sid = it["sceneId"]
        server_deadline = arena_ready_time(snap_map.get(sid), next_map.get(sid))
        nxt = (game_clock.local_deadline(acc.client, server_deadline, local_now_ms=now_ms,
                                         server_now_ms=server_now_ms)
               if server_deadline else None)
        paused = bool(waiting.get(sid))
        items.append({
            **it,
            "picked": it["n"] in picked,
            "nextMs": None if paused else nxt,
            "retryMs": None if paused else retry_map.get(sid),
            "waitingForLogin": paused,
            "waitingForFlags": (not paused and not flags["ready"]
                                and max(nxt or 0, retry_map.get(sid) or 0) <= now_ms),
            "waiting": acc.automation_wait_reason(),
        })
    return {"npcs": items, "teamId": str(params.get("teamId") or "0"),
            "teams": _arena_teams(acc)}


def _arena_teams(acc) -> list[dict]:
    from .tasks import list_teams
    try:
        return list_teams(acc.client)
    except Exception:
        return []


def arena_options(account: str) -> dict:
    """GET /api/arena/options —— 展开页首次打开时拉 NPC 清单 + 队伍 + 冷却。"""
    return arena_state(_require(account))


def voting_options(account: str) -> dict:
    """Read full candidates and activity progress without querying the game."""
    from .voting import status
    acc = _require(account, allow_disconnected=True)
    with resources.pin():
        return status(acc.client.account_state, acc.params.get('activity_vote'),
                      acc.task_runtime.get('activity_vote'),
                      now_ms=game_clock.now_ms(acc.client), candidates=True)


def anniversary_options(account: str) -> dict:
    """Read anniversary progress from the login and incremental quest cache."""
    from .anniversary import status
    acc = _require(account, allow_disconnected=True)
    with resources.pin():
        data = status(acc.client.account_state, runtime=acc.task_runtime.get('anniversary'),
                      now_ms=game_clock.now_ms(acc.client))
        data['localNowMs'] = int(time.time() * 1000)
        return data


def activity_store_options(account: str) -> dict:
    """Read event-shop shelves from cached account and official game data."""
    from .activity_store import status
    acc = _require(account, allow_disconnected=True)
    with resources.pin():
        return status(acc.client.account_state, acc.params.get('activity_store'),
                      acc.task_runtime.get('activity_store'), now_ms=game_clock.now_ms(acc.client))


def activity_store_buy(account: str, store_id: str, item_id: str, count: int, start_ms: int | None, *, picks=None) -> dict:
    from .activity_store import buy_batch, buy_one, status
    acc = _require(account)
    with account_task(acc, "活动商店购买"), resources.pin():
        try:
            runtime = acc.task_runtime.setdefault('activity_store', {})
            params = acc.params.get('activity_store')
            if picks is None:
                result = buy_one(acc.client, store_id, item_id, count, start_ms, params=params, runtime=runtime)
            else:
                result = buy_batch(acc.client, picks, params=params, runtime=runtime)
            shelf = status(acc.client.account_state, params, runtime, now_ms=game_clock.now_ms(acc.client))
            return {**result, 'shelf': shelf, **_status_snapshot(acc)}
        except GameError as error:
            raise ApiError(400, str(error)) from error


def arena_set(account: str, picked: list | None, team_id: str | None) -> dict:
    """POST /api/arena/config —— 保存勾选的 NPC 与队伍（持久化到账号存档）。"""
    acc = _require(account)
    cur = dict(acc.params.get("arena_npc") or {})
    if picked is not None:
        cur["picked"] = sorted({int(x) for x in picked})
    if team_id is not None:
        cur["teamId"] = str(team_id)
    acc.params = {**acc.params, "arena_npc": cur}
    config.save_account(acc.email, toggles=acc.toggles, params=acc.params)
    # 勾选一变就唤醒调度线程：开关已打开的情况下，勾完 NPC 应当马上开打，
    # 而不是等下一轮巡检（用户反馈"隔了 5 分钟日志才出来"就是这个）。
    acc.notify_config_changed()
    # 带回整份 params：前端要用它更新内存副本，否则下次 /api/toggles 又会拿旧副本
    # 把这里刚写的勾选盖掉（见 set_toggles 的注释）。
    return {**arena_state(acc), "params": acc.params}


def tasks() -> dict:
    """任务清单 + 购买目标表。buyTargets 由后端给，前端不再自带一份副本
    （两份默认值曾经不一致，导致免费刷商店漏买强化芯片）。"""
    from .tasks import BUY_TARGETS
    return {"toggle": toggle_tasks(), "manual": manual_tasks(),
            "buyTargets": BUY_TARGETS}


def run_auto(account: str, task_ids: list[str], params: dict) -> dict:
    """前台按开关运行一批 toggle 任务（用户手动开开关时立即跑一次）。
    结果直接返回给前端展示，不写日志缓冲（避免与轮询重复）。"""
    acc = _require(account)
    # 前端传来的 params 覆盖到账号级，保证与后台调度一致
    if isinstance(params, dict) and params:
        merged = dict(acc.params)
        merged.update({key: value for key, value in params.items() if key != "redeem_code"})
        acc.params = merged
    results = acc.run_toggles(task_ids, "开关·", log_to_buffer=False)
    return {"results": results}


def run(account: str, task_ids: list[str], params: dict) -> dict:
    acc = _require(account)
    results = []
    with account_task(acc, "主动任务"), resources.pin():
        for tid in task_ids:
            name = TASKS.get(tid, {}).get("name", tid)
            task_step(name=name)
            try:
                automated = TASKS.get(tid, {}).get("kind") in {"always", "toggle"}
                scope = acc._request_scope(login_task=tid in accounts.LOGIN_TASK_IDS) if automated else nullcontext()
                with scope:
                    if automated:
                        acc._before_game_request()
                    r = run_task(acc.client, tid, params.get(tid))
                results.append({"id": tid, "name": name, **r})
            except Exception as e:
                detail = network_error_message(e, "执行失败") or str(e)
                results.append({"id": tid, "name": name, "ok": False, "detail": detail})
    return {"results": results}


def mailbox_options(account: str, refresh: bool = False) -> dict:
    acc = _require(account, allow_disconnected=True)
    with resources.pin():
        if refresh:
            try:
                with account_task(acc, "同步邮箱"):
                    _query_mail(acc.client, incremental=True)
            except Exception as error:
                detail = network_error_message(error, "同步邮箱失败") or str(error)
                return {**mailbox_snapshot(acc.client), "refreshError": detail}
        return mailbox_snapshot(acc.client)


def _request_key(key):
    if key is not None and (not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{16}", key)):
        raise ApiError(400, "任务操作编号无效")
    return key


def cancel_waiting(account: str, keys) -> dict:
    """只撤销尚未发起的操作，不需要等账号锁。"""
    acc = _require(account, allow_disconnected=True)
    if not isinstance(keys, list) or not 1 <= len(keys) <= 64 or not all(_request_key(key) for key in keys):
        raise ApiError(400, "任务操作编号无效")
    acc.task_state.cancel(keys)
    return {"ok": True}


def _operation_guard(acc, account, run):
    from .updater import service as updater
    if run is not None and not isinstance(run, dict):
        raise ApiError(400, "任务参数无效")
    revision = acc.state_revision
    abandoned = request_abandoned.get()

    def check():
        if abandoned and abandoned():
            raise WaitCancelled("页面已断开")
        if accounts.get(account) is not acc:
            raise ApiError(409, "账号已下线，本次操作未执行")
        with _SESSION_OPERATIONS_LOCK:
            if account.strip().casefold() in _SESSION_OPERATIONS:
                raise WaitCancelled("登录会话正在切换")
        if updater.is_installing():
            raise ApiError(409, "正在更新软件，本次操作未执行")
        if acc.state_revision != revision or (run is not None and (
                run.get("epoch") != _inventory_meta(acc).get("inventoryEpoch") or
                run.get("revision") != acc.state_revision)):
            raise ApiError(409, "登录状态已更新，请重新开始任务")

    return check


@contextmanager
def _shop_account(account: str, run: dict | None, shop: str, action: str, *, purchase=False):
    acc = _require(account)
    check = _operation_guard(acc, account, run)
    request_id = _request_key((run or {}).get("requestId"))
    number = (run or {}).get("round")
    stage = f"第 {number} 次" if type(number) is int and number > 0 else ""
    name = "秘密商店" if shop == "secret" else "星源商店"
    with account_task(acc, name, stage, check=check, request_id=request_id), resources.pin():
        task_step(action)
        if purchase:
            current = getattr(acc, "shop_shelves", {}).get(shop)
            if not current or current != (acc.state_revision, (run or {}).get("shelfId")):
                raise ApiError(409, "货架已变化，本次购买未执行，请重新确认装备")
        yield acc


def shop_reset_ep(account: str, use_gold: bool, auto_buy: list[str],
                  equipment_scheme: dict | None = None, run: dict | None = None) -> dict:
    if equipment_scheme is not None and not isinstance(equipment_scheme, dict):
        raise ApiError(400, "装备筛选方案格式无效")
    with _shop_account(account, run, "secret", "检查当前货架") as acc:
        # 补购和实际换货共用一次账号锁。等待金币时立即返回，绝不持锁等扫荡。
        try:
            r = shop_reset(acc.client, use_gold, auto_buy, equipment_scheme, guard=acc.shop_guard)
        except Exception:
            acc.shop_shelves.pop("secret", None)
            raise
        r["shelfId"] = accounts.sync_secret_shelf(
            acc, r.get("records", []), refreshed=r.get("refreshed", True))
    out = {k: v for k, v in r.items() if k != "records"}
    out.update(_status_snapshot(acc))   # 带回最新货币/资源，前端每次刷新后即时更新主页
    return out


def shop_release_ep(account: str, token: str, run: dict, wanted=None) -> dict:
    """只解除眼前这批待购。跳过本身不向游戏发请求，更不会开启钻石刷新。"""
    if not isinstance(run, dict) or not isinstance(token, str) or (wanted is not None and not isinstance(wanted, list)):
        raise ApiError(400, "待购参数无效")
    with _shop_account(account, run, "secret", "更新待购商品") as acc:
        guard = acc.shop_guard
        guard.reconcile(secret_shop_records(acc.client.account_state))
        if not guard.release(token, wanted):
            raise ApiError(409, "待购商品已变化，请重新确认")
        acc._wake.set()
    return {"ok": True, **_status_snapshot(acc)}


def shop_buy_ep(account: str, index: int, run: dict | None = None) -> dict:
    try:
        with _shop_account(account, run, "secret", "购买装备", purchase=True) as acc:
            r = shop_buy_index(acc.client, acc.shop_shelf or [], index)
    except UnknownEquipmentError as e:
        raise ApiError(422, f"装备 StaticID={e.static_id} 不在图鉴数据中，"
                            f"无法解析——请补充 backend/equip_ref.json")
    r.update(_status_snapshot(acc))
    return r


def star_source_refresh_ep(account: str, scheme: dict, run: dict | None = None) -> dict:
    if not isinstance(scheme, dict):
        raise ApiError(400, "筛选方案格式无效")
    try:
        with _shop_account(account, run, "star", "刷新货架") as acc:
            shelf_id = accounts.new_shop_shelf(acc, "star")
            r = star_source_refresh(acc.client, scheme)
            r["shelfId"] = shelf_id
    except UnknownEquipmentError as e:
        raise ApiError(
            422,
            f"装备 StaticID={e.static_id} 不在图鉴数据中，无法执行筛选——请补充 backend/equip_ref.json",
        )
    r.update(_status_snapshot(acc))
    return r


def star_source_buy_ep(account: str, shop_index: int, run: dict | None = None) -> dict:
    with _shop_account(account, run, "star", "购买装备", purchase=True) as acc:
        result = star_source_buy(acc.client, shop_index)
    result.update(_status_snapshot(acc))
    return result


def star_source_query_ep(account: str, run: dict | None = None) -> dict:
    with _shop_account(account, run, "star", "同步货架") as acc:
        r = star_source_query(acc.client)
    r.update(_status_snapshot(acc))
    return r


def customized_equip_ep(account: str, action: str, body: dict) -> dict:
    acc = _require(account)
    actions = {
        "query": lambda: customized_equip_query(acc.client, body.get("scheme")),
        "chooseSet": lambda: customized_equip_choose_set(acc.client, str(body.get("set") or "")),
        "choosePart": lambda: customized_equip_choose_part(acc.client, str(body.get("part") or "")),
        "chooseMain": lambda: customized_equip_choose_main(
            acc.client, str(body.get("part") or ""), str(body.get("main") or ""),
        ),
        "reset": lambda: customized_equip_reset(acc.client, str(body.get("level") or "")),
        "refresh": lambda: customized_equip_refresh(acc.client, body.get("scheme")),
        "chooseSub": lambda: customized_equip_choose_sub(acc.client, bool(body.get("accept"))),
        "reward": lambda: customized_equip_reward(acc.client),
    }
    callback = actions.get(str(action or ""))
    if callback is None:
        raise ApiError(400, "无效的装备活动操作")
    try:
        with account_task(acc, "装备制作活动"), resources.pin():
            result = callback()
    except UnknownEquipmentError as error:
        raise ApiError(
            422,
            f"装备 StaticID={error.static_id} 不在图鉴数据中，无法执行筛选——请补充 backend/equip_ref.json",
        )
    result.update(_status_snapshot(acc))
    return result


def store_options(account: str) -> dict:
    """商店购买的静态货架 + 当前相关货币余额。

    货架读的是登录快照，不额外发请求（游戏本身也是从登录快照渲染这些商店的，
    R.har/buy.har 里打开商店界面都没有任何查询 route）。余额随快照一起给，前端
    卡片上直接对照"够不够买"。
    """
    acc = _require(account)
    state = acc.client.account_state or {}
    shelves = store_shelves(state)
    items = {str(it.get("StaticID")): int(it.get("Count") or 0)
             for it in state.get("ItemContainer", {}).get("Items", [])}
    wallet = {s["currency"]: items.get(s["currency"], 0) for s in shelves}
    return {
        "stores": shelves,
        "wallet": wallet,
        "stateRevision": acc.state_revision,
        "stateSyncedAt": acc.state_synced_at,
        "stateSyncError": acc.state_sync_error,
    }


def store_buy_ep(account: str, picks: list[dict]) -> dict:
    acc = _require(account)
    if not isinstance(picks, list) or not picks:
        raise ApiError(400, "没有选择要购买的商品")
    with account_task(acc, "商店购买"), resources.pin():
        r = store_buy(acc.client, picks)
    r.update(_status_snapshot(acc))   # 带回最新货币，前端购买后即时刷新主页
    return r


def sweep_options(account: str, kind: str = "hunt") -> dict:
    acc = _require(account)
    if kind == "hunt":
        scenes = hunt_sweep_scenes(acc.client.account_state or {})
        elements = [{"id": row["id"], "name": row["name"]} for row in HUNT_ELEMENTS]
    elif kind == "elf":
        scenes = element_sweep_scenes(acc.client.account_state or {})
        elements = [
            {"id": row["id"], "name": row["name"]}
            for row in ELEMENT_SWEEP_ELEMENTS
        ]
    else:
        scenes = SWEEP_KINDS.get(kind, HUNT_SWEEP_CANDIDATES)
        elements = []
    return {"elements": elements, "scenes": scenes, "teams": list_teams(acc.client)}


def equipment_sale_action(account, rule, *, execute=False, confirmation=None):
    acc = _require(account, allow_disconnected=not execute)
    try:
        with (account_task(acc, "装备分解") if execute else nullcontext()), resources.pin():
            items = equipment_sale.candidates(acc.client, equipment_sale.normalize(rule))
            signature = equipment_sale.token(items)
            if execute:
                if not items or signature != confirmation:
                    raise ApiError(409, "匹配装备已变化，请重新确认")
                return {"detail": equipment_sale.sell(acc.client, items)}
            for item in items:
                item["name"] = item_name(item["staticID"])
            state = acc.client.account_state or {}
            return {"items": items, "confirmation": signature,
                    "chipReserve": chip_craft.reserve_counts(state),
                    "chipReserveLevel": chip_craft.building_level(state, "IngredientStorageBuildingLV")}
    except GameError as error:
        raise ApiError(400, str(error)) from error


def inventory_sale_action(account, kind, rule, *, execute=False, confirmation=None):
    if kind not in ("role", "artifact"):
        raise ApiError(400, "请选择团员或羁绊")
    acc = _require(account, allow_disconnected=not execute)
    client = acc.client
    roles = kind == "role"
    action, unit = ("传送", "名团员") if roles else ("分解", "张羁绊")
    completed = 0
    try:
        # A snapshot preview only waits for the current settlement, even during a long task.
        with (account_task(acc, "团员传送" if roles else "羁绊分解") if execute else nullcontext()), resources.pin(), getattr(client, "_call_serial_lock", nullcontext()):
            if execute and _require(account) is not acc:
                raise ApiError(409, "账号会话已变化，请重新确认")
            preview = inventory_sale.preview(client, kind, rule)
            signature = equipment_sale.token([account, kind, preview])
            ids = preview.pop("ids")
            if not execute:
                return {**preview, "confirmation": signature}
            if not ids or signature != confirmation:
                raise ApiError(409, "分解预览已变化，请重新确认")
            sell = client.sell_roles if roles else client.sell_artifacts
            # The role panel accepts 12. For artifacts use the observed four-card batch.
            batch_size = 12 if roles else 4
            rewards = {}
            for start in range(0, len(ids), batch_size):
                batch = ids[start:start + batch_size]
                response = sell(batch)
                completed += len(batch)
                _collect_items((response.get("Drop") or {}).get("Items") or [], rewards)
            detail = f"已{action} {completed} {unit}"
            if rewards:
                detail += f"，获得{_fmt_items(rewards)}"
            return {"detail": detail}
    except (GameError, GameMessage) as error:
        completed += getattr(error, "confirmed_count", 0)
        detail = f"已{action} {completed} {unit}。{error}" if completed else str(error)
        status = 409 if isinstance(error, (MaintenanceError, DuplicateLoginError)) else 400
        raise ApiError(status, detail) from error


def start_drop_batch(account, rule):
    acc = _require(account)
    try:
        return {"batchId": equipment_sale.start_batch(acc, rule)}
    except GameError as error:
        raise ApiError(400, str(error)) from error


def finish_drop_batch(account, key):
    acc = _require(account, allow_disconnected=True)
    if not isinstance(key, str):
        raise ApiError(400, "缺少任务批次")
    batch = equipment_sale.take_batch(acc, key)
    if batch is not None:
        with account_task(acc, "装备自动分解"), resources.pin():
            batch.finish(acc)
    return {"ok": True}


def sweep_run(account: str, scene_id: str, team_id: str, quick_battle: bool = True, sale_rule=None,
              batch_id=None, run=None) -> dict:
    acc = _require(account)
    check = _operation_guard(acc, account, run)
    request_id = _request_key((run or {}).get("requestId"))
    name = "元素探索" if (run or {}).get("kind") == "elf" else "讨伐扫荡"
    number = (run or {}).get("round")
    stage = f"第 {number} 次" if type(number) is int and number > 0 else ""
    try:
        with account_task(acc, name, stage, check=check, request_id=request_id), resources.pin(), \
                equipment_sale.collect_drops(acc, sale_rule, batch_id):
            r = sweep_once(acc.client, scene_id, team_id, quick_battle)
    except GameError as e:
        raise ApiError(400, str(e))
    r.update(_status_snapshot(acc))
    return r


def _decorate_support(brief: dict) -> dict:
    """给助战精简项补头像 URL + 潜能字形（前端复用信息页 hero-card 渲染）。"""
    h = brief.get("hero") or {}
    h["avatar"] = avatar_url(h.get("id"))
    h["grade"] = GRADE_BY_IMPRINT.get(h.get("imprint") or 0, "")
    return brief


def _saved_support_favorites(email: str) -> list[dict]:
    return sorted(
        (_decorate_support(brief) for entry in config.load_support_favs(email).values()
         if (brief := support_brief(entry)) is not None),
        key=lambda brief: str(brief.get("name") or ""),
    )


def activity_options(account: str) -> dict:
    """从本地账号快照读取活动、关卡和队伍。"""
    from .activity_progress import options as progress_options
    acc = _require(account, allow_disconnected=True)
    state = acc.client.account_state or {}
    with resources.pin():
        now_ms = game_clock.now_ms(acc.client)
        return {
            "scenes": activity_scenes(state, now_ms=now_ms),
            "activities": progress_options(state, now=now_ms / 1000),
            "teams": list_teams(acc.client),
            "supportFavorites": _saved_support_favorites(acc.email),
        }


_FRIEND_LIST_TTL = 30


def _cached_support_directory(acc) -> dict | None:
    cached = acc.support_directory
    if cached and cached[0] == acc.state_revision and time.monotonic() - cached[1] < _FRIEND_LIST_TTL:
        return cached[2]
    return None


def _support_directory(acc) -> dict:
    """只在展开全部好友或查询指定玩家时加载。调用方持有账号锁。"""
    friends = _cached_support_directory(acc)
    if friends is None:
        friends = query_support_players(acc.client)
        acc.support_directory = (acc.state_revision, time.monotonic(), friends)
        for cache in (acc.support_cache, acc.support_lookups):
            for cuid, entry in cache.items():
                cache[cuid] = {**entry, "IsFriend": int(cuid in friends)}
        config.refresh_support_favs(acc.email, {}, friends)
    return friends


def _support_player_list(acc, players: dict) -> list[dict]:
    """有现成推荐数据时直接展示助战。未命中的玩家等点击时再查名片。"""
    result = []
    for cuid, player in players.items():
        live = acc.support_cache.get(cuid)
        if live:
            acc.support_lookups[cuid] = live
            result.append(_decorate_support(support_brief(live)))
        else:
            result.append({"cuid": cuid, "name": player["name"], "avatar": avatar_url(player["leader"])})
    return result


def support_friends(account: str) -> dict:
    acc = _require(account)
    try:
        with account_task(acc, "加载好友列表"), resources.pin():
            return {"players": _support_player_list(acc, _support_directory(acc))}
    except (DuplicateLoginError, MaintenanceError):
        raise
    except (GameError, GameMessage) as error:
        raise ApiError(400, str(error)) from error


def support_search(account: str, query: str) -> dict:
    """昵称返回玩家简介，已知 UID 直接查名片，不依赖搜索接口是否收录该好友。"""
    acc = _require(account)
    text = query.strip() if isinstance(query, str) else ""
    if not text:
        raise ApiError(400, "请输入 UID 或昵称")
    try:
        with account_task(acc, "查找助战"), resources.pin():
            if not text.isdecimal():
                return {"players": _support_player_list(acc, query_support_players(acc.client, text))}
            if len(text) > 19 or not 0 < int(text) < 2 ** 63:
                raise ApiError(400, "请输入有效的 UID")
            cuid = str(int(text))
            if cuid == str(((acc.client.account_state or {}).get("Info") or {}).get("CUID")):
                raise ApiError(400, "不能选择自己作为助战")
            friends = _support_directory(acc)
            entry = query_support_card(acc.client, cuid, friends)
            acc.support_lookups[cuid] = entry
            if cuid in acc.support_cache:
                acc.support_cache[cuid] = entry
            config.refresh_support_favs(acc.email, {cuid: entry})
            return {"support": _decorate_support(support_brief(entry)), "friendCuids": list(friends)}
    except (DuplicateLoginError, MaintenanceError):
        raise
    except (GameError, GameMessage) as error:
        raise ApiError(400, str(error)) from error


def activity_supports(account: str) -> dict:
    """推荐列表独立刷新，同 UID 的名片和收藏同步更新，其余已查助战继续可用。"""
    acc = _require(account)
    try:
        with account_task(acc, "加载助战列表"), resources.pin():
            friends, raw = query_support_friends(acc.client)
            directory = _cached_support_directory(acc)
            if directory is not None:
                for brief in friends:
                    cuid = str(brief["cuid"])
                    brief["isFriend"] = cuid in directory
                    raw[cuid]["IsFriend"] = int(brief["isFriend"])
            for cuid in raw.keys() & acc.support_lookups.keys():
                acc.support_lookups[cuid] = raw[cuid]
            acc.support_cache = raw
            favs = config.refresh_support_favs(acc.email, raw)
    except GameError as e:
        raise ApiError(400, str(e))

    fav_list = []
    for cuid, entry in favs.items():
        brief = support_brief(entry)
        if brief is None:
            continue
        brief["online"] = cuid in raw or cuid in acc.support_lookups
        fav_list.append(_decorate_support(brief))
    fav_list.sort(key=lambda b: str(b.get("name") or ""))

    fav_cuids = set(favs.keys())
    for f in friends:
        f["fav"] = str(f["cuid"]) in fav_cuids
        _decorate_support(f)
    return {"supports": friends, "favorites": fav_list}


def gacha_options(account: str) -> dict:
    from .gacha import options, gacha_milestones
    acc = _require(account, allow_disconnected=True)
    with resources.pin():
        state = acc.client.account_state or {}
        now = game_clock.now_ms(acc.client) / 1000
        pools = options(state, now=now)
        pending = gacha_milestones.pending_claims(acc)
        for pool in pools:
            pool['milestones'] = gacha_milestones.tracks(state, pool, now, pending)
        native = state.get('SummonSellSettingData') or {}
        return {'pools': pools, 'job': gacha_jobs.status(acc),
                'nativeSale': {key: native[key] for key in ('Star3RoleElements', 'Star4RoleElements',
                               'IsSell3StarArtifact', 'IsSell4StarArtifact') if key in native},
                'config': acc.params.get('gacha') or {}, 'dataVersion': resources.snapshot().version}


def gacha_claim_milestones(account: str, pool_id) -> dict:
    acc = _require(account)
    try:
        result = gacha_jobs.claim_milestones(acc, pool_id)
    except (GameError, GameMessage) as error:
        raise ApiError(400, str(error)) from error
    return result


def gacha_start(account: str, params, request_id) -> dict:
    acc = _require(account)
    try:
        job = gacha_jobs.start(acc, params, request_id)
        acc.params = {**acc.params, 'gacha': job['params']}
        config.save_account(acc.email, toggles=acc.toggles, params=acc.params)
        return {'job': job}
    except GameError as error:
        raise ApiError(400, str(error)) from error


def gacha_cancel(account: str, request_id=None) -> dict:
    acc = _require(account, allow_disconnected=True)
    return {'job': gacha_jobs.cancel(acc, request_id)}


def gacha_selection(body) -> dict:
    acc = _require(body.get('account'))
    try:
        gacha_jobs.change_selection(acc, body.get('poolId'), body.get('role'), body.get('expected'), body.get('remove'))
        return gacha_options(acc.email)
    except (GameError, GameMessage) as error:
        raise ApiError(400, str(error)) from error


def gacha_history(account: str, category='normal', kind='role', page=1, *,
                  show_historical_pity=False, show_off_banner=True) -> dict:
    acc = _require(account, allow_disconnected=True)
    try:
        return summon_history.service.snapshot(acc, category, kind, page, show_historical_pity=show_historical_pity,
                                               show_off_banner=show_off_banner)
    except GameError as error:
        raise ApiError(400, str(error)) from error


def gacha_history_sync(account: str) -> dict:
    acc = _require(account)
    return {'sync': summon_history.service.request(acc)}


def _live_support(acc, cuid: str) -> dict | None:
    return acc.support_cache.get(cuid) or getattr(acc, "support_lookups", {}).get(cuid)


def support_fav_add(account: str, support_cuid: str) -> dict:
    """推荐和主动查询的名片均可收藏。"""
    acc = _require(account)
    entry = _live_support(acc, str(support_cuid))
    if entry is None:
        raise ApiError(400, "该助战已失效，请重新查询玩家")
    try:
        trimmed = trim_support_entry(entry)
    except GameError as e:
        raise ApiError(400, str(e))
    config.save_support_fav(acc.email, support_cuid, trimmed)
    brief = support_brief(trimmed)
    brief["online"] = True
    return {"ok": True, "favorite": _decorate_support(brief)}


def support_fav_remove(account: str, support_cuid: str) -> dict:
    """从收藏夹移除。已不在收藏夹里也返回 ok（幂等）。"""
    acc = _require(account)
    return {"ok": True, "removed": config.delete_support_fav(acc.email, support_cuid)}


def activity_rewards_options(account: str) -> dict:
    from .activity_rewards import status
    acc = _require(account, allow_disconnected=True)
    with resources.pin():
        return status(acc.client.account_state or {}, now=game_clock.now_ms(acc.client) / 1000)


def activity_claim_rewards(account: str, kind: str) -> dict:
    from .activity_rewards import claim, status
    acc = _require(account)
    if activity_progress_snapshot(acc.email)['running']:
        raise ApiError(409, '请在活动推关结束后领取奖励')
    try:
        with account_task(acc, "活动奖励领取"), resources.pin():
            result = claim(acc.client, kind)
            result['rewards'] = status(acc.client.account_state or {}, now=game_clock.now_ms(acc.client) / 1000)
    except GameError as error:
        raise ApiError(400, str(error)) from error
    return {**result, **_status_snapshot(acc)}


def _activity_support_entry(acc, support_cuid: str | None) -> dict | None:
    """解析活动页选中的在线助战或收藏快照。"""
    if support_cuid:
        # 开始时锁定本次选用的快照。后续后台更新只影响下一次开始。
        entry = _live_support(acc, str(support_cuid)) \
            or config.load_support_favs(acc.email).get(str(support_cuid))
        if entry is None:
            raise ApiError(400, "助战成员已失效，请重新选择或查询玩家")
        return entry
    return None


def _normalize_urgent_specializations(value) -> list[str] | None:
    """None 表示未启用；空列表表示启用但不设置即时清理目标。"""
    if value is None:
        return None
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list):
        raise ApiError(400, "无效的紧急任务特化类型")
    allowed = {"gold", "catalyst"}
    if any(not isinstance(mode, str) or mode not in allowed for mode in values):
        raise ApiError(400, "无效的紧急任务特化类型")
    return list(dict.fromkeys(values))


def activity_run(account: str, scene_id: str, team_id: str,
                 support_cuid: str | None = None, quick_battle: bool = True,
                 urgent_specializations=None, sale_rule=None, batch_id=None, reserve_urgent=False) -> dict:
    acc = _require(account)
    entry = _activity_support_entry(acc, support_cuid)
    urgent_modes = _normalize_urgent_specializations(urgent_specializations)
    try:
        with account_task(acc, "活动扫荡"), resources.pin(), equipment_sale.collect_drops(acc, sale_rule, batch_id):
            r = activity_once(acc.client, scene_id, team_id, entry, quick_battle,
                              reserve_urgent=reserve_urgent or urgent_modes is not None)
            if r.get("ok") and urgent_modes is not None:
                task_step("清理紧急任务")
                try:
                    urgent = cleanup_urgent_missions(
                        acc.client, team_id, entry, specializations=urgent_modes)
                except GameError as error:
                    urgent = {"ok": False, "results": [{
                        "ok": False, "detail": f"自动清理失败：{error}",
                        "urgentName": "紧急任务",
                    }], "remaining": []}
                r["urgentCleanup"] = urgent
    except GameError as e:
        raise ApiError(400, str(e))
    r.update(_status_snapshot(acc))
    return r


@contextmanager
def _stage_batch(acc, name, event, sale_rule=None, *, stop_message="自动推关已停止"):
    """一批推关独立收集掉落。每关从检查进度到确认结算持锁，关间等待不持锁。"""
    from .updater import service as updater
    revision = getattr(acc, "state_revision", None)
    state = acc.client.account_state
    tasks = state_for(acc)
    batch = equipment_sale.DropBatch(sale_rule) if sale_rule is not None else None

    def session_changed():
        return (getattr(acc, "state_revision", None) != revision or acc.client.account_state is not state
                or (getattr(acc, "_stop", None) is not None and acc._stop.is_set()))

    def check():
        if event.is_set():
            raise WaitCancelled(stop_message)
        if session_changed():
            raise WaitCancelled("账号已下线或重新登录")
        if updater.is_installing():
            raise WaitCancelled("软件更新中，已停止")

    @contextmanager
    def turn(stage=""):
        with account_task(acc, name, stage, check=check):
            if _require(acc.email) is not acc:
                raise WaitCancelled("账号已下线或重新登录")
            yield
        # 关闭关间延迟时也让已在等锁的线程有机会执行，不规定抢锁顺序。
        if tasks.has_waiters():
            time.sleep(0)

    try:
        with tasks.stage_batch(event), resources.pin(), equipment_sale.capture_drops(batch):
            yield turn
    finally:
        if batch is not None and batch.ids and not session_changed() and not updater.is_installing():
            with account_task(acc, "装备自动分解", name), resources.pin():
                if not session_changed() and not updater.is_installing():
                    batch.finish(acc)


_activity_sessions_lock = threading.Lock()
_activity_sessions: dict[str, threading.Event] = {}
_activity_progress: dict[str, dict] = {}
_main_story_sessions: dict[str, threading.Event] = {}
_main_story_rewarding: set[str] = set()
_main_story_battles: dict[str, dict] = {}
_main_story_stages: dict[str, dict] = {}


def activity_progress_snapshot(account: str) -> dict:
    with _activity_sessions_lock:
        return {"running": account in _activity_sessions, "progress": _activity_progress.get(account)}


def activity_progress_cancel(account: str) -> dict:
    acc = _require(account, allow_disconnected=True)
    with _activity_sessions_lock:
        event = _activity_sessions.get(acc.email)
        if event:
            event.set()
    return {"ok": True, "running": event is not None}


def activity_progress_run(account: str, family: str, team_id: str, support_cuid=None, sale_rule=None) -> dict:
    from . import activity_progress
    acc = _require(account)
    if not re.fullmatch(r"BH\d+", family or ""):
        raise ApiError(400, "请选择当前活动")
    entry = _activity_support_entry(acc, support_cuid)
    event = threading.Event()
    from .maintenance import service as maintenance_service
    maintenance_service.track_event(event)
    with _activity_sessions_lock:
        if acc.email in _activity_sessions:
            raise ApiError(409, "当前账号已有活动推关正在运行")
        _activity_sessions[acc.email] = event
        _activity_progress.pop(acc.email, None)

    def on_progress(snapshot):
        if snapshot.get("battle"):
            snapshot = {**snapshot, "battle": _battle_progress_brief(snapshot["battle"])}
        with _activity_sessions_lock:
            if _activity_sessions.get(acc.email) is event:
                _activity_progress[acc.email] = snapshot

    try:
        with _stage_batch(acc, "活动自动推关", event, sale_rule) as turn:
            result = activity_progress.run(acc.client, family, team_id, entry, stage_turn=turn,
                                           cancel_event=event, on_progress=on_progress,
                                           on_partial=lambda partial: acc.push_log(partial, ""))
    except GameError as error:
        raise ApiError(400, str(error)) from error
    finally:
        with _activity_sessions_lock:
            if _activity_sessions.get(acc.email) is event:
                del _activity_sessions[acc.email]
    return {**result, "activityProgress": activity_progress_snapshot(acc.email), **_status_snapshot(acc)}


def _main_story_snapshot(account: str) -> dict:
    with _activity_sessions_lock:
        return {"running": account in _main_story_sessions, "battle": _main_story_battles.get(account),
                "stage": _main_story_stages.get(account)}


def main_story_options(account: str, include_side: bool = False, *, replay_incomplete: bool = False) -> dict:
    from . import main_story
    acc = _require(account, allow_disconnected=True)
    with resources.pin():
        try:
            activity = activity_progress_snapshot(acc.email)
            active_scene = (activity["progress"] or {}).get("sceneId") if activity["running"] else None
            options = main_story.options(acc.client, include_side, replay_incomplete=replay_incomplete,
                                         active_scene=active_scene)
        except GameError as error:
            raise ApiError(400, str(error)) from error
        favorites = _saved_support_favorites(acc.email)
    live = _main_story_snapshot(acc.email)
    return {**options, "stage": live["stage"] or options["stage"], "running": live["running"],
            "supportFavorites": favorites}


def main_story_cancel(account: str) -> dict:
    acc = _require(account, allow_disconnected=True)
    with _activity_sessions_lock:
        event = _main_story_sessions.get(acc.email)
        if event is not None:
            event.set()
    return {"ok": True, "running": event is not None}


def main_story_rewards(account: str) -> dict:
    from . import main_story
    acc = _require(account)
    with _activity_sessions_lock:
        if acc.email in _main_story_sessions:
            raise ApiError(409, "请在主线推关结束后领取奖励")
        if acc.email in _main_story_rewarding:
            raise ApiError(409, "主线奖励正在领取")
        _main_story_rewarding.add(acc.email)
    try:
        with account_task(acc, "主线奖励领取"), resources.pin():
            result = main_story.claim_rewards(acc.client)
            return {**result, **_status_snapshot(acc)}
    finally:
        with _activity_sessions_lock:
            _main_story_rewarding.remove(acc.email)


def main_story_run(account: str, team_id: str, support_cuid=None, include_side: bool = False, *,
                   replay_incomplete: bool = False, sale_rule=None) -> dict:
    from . import main_story
    from .maintenance import service as maintenance_service
    acc = _require(account)
    if not isinstance(team_id, str) or not team_id:
        raise ApiError(400, "请选择队伍")
    event = threading.Event()
    with _activity_sessions_lock:
        if acc.email in _main_story_rewarding:
            raise ApiError(409, "请在主线奖励领取结束后开始推关")
        if acc.email in _main_story_sessions:
            raise ApiError(409, "当前账号已有主线推关正在运行")
        _main_story_sessions[acc.email] = event

    def on_progress(battle):
        if battle is not None:
            battle = _battle_progress_brief(battle)
        with _activity_sessions_lock:
            if _main_story_sessions.get(acc.email) is not event:
                return
            if battle is None:
                _main_story_battles.pop(acc.email, None)
            else:
                _main_story_battles[acc.email] = battle

    def on_stage(stage):
        with _activity_sessions_lock:
            if _main_story_sessions.get(acc.email) is event:
                _main_story_stages[acc.email] = stage

    try:
        maintenance_service.track_event(event)
        entry = _activity_support_entry(acc, support_cuid) if not event.is_set() else None
        with _stage_batch(acc, "主线自动推关", event, sale_rule) as turn:
            result = main_story.run(acc.client, team_id, entry, include_side=include_side, stage_turn=turn,
                                    replay_incomplete=replay_incomplete, cancel_event=event,
                                    on_clear=lambda partial: acc.push_log(partial, ""),
                                    on_progress=on_progress, on_stage=on_stage)
    except GameError as error:
        raise ApiError(400, str(error)) from error
    finally:
        with _activity_sessions_lock:
            del _main_story_sessions[acc.email]
            _main_story_battles.pop(acc.email, None)
            _main_story_stages.pop(acc.email, None)
    return {**result, **_status_snapshot(acc)}


def activity_clear_urgent(account: str, team_id: str,
                          support_cuid: str | None = None, sale_rule=None, batch_id=None) -> dict:
    """活动扫荡结束时，清空账号当前剩余的限时紧急任务。"""
    acc = _require(account)
    entry = _activity_support_entry(acc, support_cuid)
    try:
        with account_task(acc, "清理紧急任务"), resources.pin(), equipment_sale.collect_drops(acc, sale_rule, batch_id):
            result = cleanup_urgent_missions(
                acc.client, team_id, entry, clear_all=True)
    except GameError as e:
        raise ApiError(400, str(e))
    result.update(_status_snapshot(acc))
    return result


_ABYSS_FIRST_SCENE = "MysteriousRealm_1"
# Each first-floor clear grants one point towards the active contact level.
ABYSS_DEFAULT_REPEAT_COUNT = sum(_INTIMACY_THRESHOLDS)


def _abyss_config(acc, scene_id, waves, auto_advance, repeat, repeat_count, stop_when_affinity_maxed):
    if repeat:
        if auto_advance:
            raise GameError("重复战斗不能同时开启自动推关")
        if scene_id not in (None, "", _ABYSS_FIRST_SCENE):
            raise GameError("重复战斗仅可选择虚构深渊第一关")
        if type(repeat_count) is not int or repeat_count < 1:
            raise GameError("重复次数必须为正整数")
        if type(stop_when_affinity_maxed) is not bool:
            raise GameError("亲密满后自动停止的开关值无效")
        scene_id = _ABYSS_FIRST_SCENE
        if not isinstance(waves, dict) or any(
                not isinstance(waves.get(side), list) or len(waves[side]) != 4 or not all(waves[side])
                for side in ("upper", "lower")):
            raise GameError("上下半均需选择 1 位主力与 3 位培养团员")
    normalized = normalize_abyss_config(acc.client.account_state or {}, scene_id, waves,
                                        now=game_clock.now_ms(acc.client) / 1000)
    if repeat:
        normalized.update(mode="repeat", repeatCount=repeat_count, stopWhenAffinityMaxed=stop_when_affinity_maxed)
    elif auto_advance is True:
        normalized["autoAdvance"] = True
    return normalized


def _save_abyss_config(acc, normalized):
    key = "abyss_repeat" if normalized.get("mode") == "repeat" else "abyss_auto"
    acc.params = {**acc.params, key: normalized}
    config.save_account(acc.email, toggles=acc.toggles, params=acc.params)
    acc.notify_config_changed()


def abyss_options(account: str) -> dict:
    """Return current stage effects, warehouse roles, and saved team config."""
    acc = _require(account)
    state = acc.client.account_state or {}
    heroes = abyss_role_briefs(state)
    _add_role_display_data(state, heroes)
    saved = acc.params.get("abyss_auto") or {}
    # Return only the normalized, user-editable fields; old malformed records are
    # ignored so a stale config cannot break opening the options panel.
    try:
        game_now = game_clock.now_ms(acc.client) / 1000
        selected = normalize_abyss_config(state, saved.get("sceneId"), saved.get("waves"), now=game_now)
    except Exception:
        selected = {"sceneId": "", "waves": {"upper": [None] * 4, "lower": [None] * 4}}
    selected["autoAdvance"] = saved.get("autoAdvance") is True
    repeat = acc.params.get("abyss_repeat")
    if not isinstance(repeat, dict):
        repeat = {}
    count = repeat.get("repeatCount")
    if type(count) is not int or count < 1:
        count = ABYSS_DEFAULT_REPEAT_COUNT
    stop_when_maxed = repeat.get("stopWhenAffinityMaxed") is not False
    try:
        selected_repeat = _abyss_config(acc, _ABYSS_FIRST_SCENE, repeat.get("waves"), False, True, count, stop_when_maxed)
    except GameError:
        selected_repeat = {"sceneId": _ABYSS_FIRST_SCENE, "waves": {"upper": [None] * 4, "lower": [None] * 4},
                           "mode": "repeat", "repeatCount": count, "stopWhenAffinityMaxed": stop_when_maxed}
    return {
        "scenes": [{**scene, "effects": abyss_scene_effects(state, scene["id"], now=game_now)}
                   for scene in abyss_scenes(state, now=game_now)],
        "heroes": heroes,
        "roles": heroes,
        "teams": [],
        "config": selected,
        "repeatConfig": selected_repeat,
        "stateRevision": acc.state_revision,
        "stateSyncedAt": acc.state_synced_at,
        "stateSyncError": acc.state_sync_error,
    }


def abyss_set(account: str, scene_id, waves, auto_advance: bool = False, *, repeat=False,
              repeat_count=ABYSS_DEFAULT_REPEAT_COUNT, stop_when_affinity_maxed=True) -> dict:
    """Validate and persist the two-wave Abyss picker configuration."""
    acc = _require(account)
    try:
        normalized = _abyss_config(acc, scene_id, waves, auto_advance, repeat, repeat_count, stop_when_affinity_maxed)
    except GameError as error:
        raise ApiError(400, str(error)) from error
    _save_abyss_config(acc, normalized)
    return {"ok": True, "config": normalized}


_abyss_sessions_lock = threading.Lock()
_abyss_sessions: dict[str, threading.Event] = {}
_abyss_progress: dict[str, dict] = {}
_abyss_repeat_state: dict[str, dict] = {}


def _abyss_snapshot(account: str) -> dict:
    # Reading progress must not wait on the account lock held by the battle.
    with _abyss_sessions_lock:
        return {"running": account in _abyss_sessions, "progress": _abyss_progress.get(account),
                **_abyss_repeat_state.get(account, {})}


def _abyss_member_brief(member: dict) -> dict:
    sid = str(member.get("staticId") or "")
    # Fantasy/activity hero variants share their base hero's HeadS portrait.
    variant = re.fullmatch(r"(?:F|Ac[BE]|AcStory)(H\d+)(?:_.*)?", sid)
    portrait_id = variant.group(1) if variant else (sid[2:] if re.fullmatch(r"AcM\d+", sid) else sid)
    return {**member, "avatar": avatar_url(portrait_id), "name": item_name(portrait_id)}


def _battle_progress_brief(snapshot: dict) -> dict:
    return {**snapshot, "enemies": [_abyss_member_brief(member) for member in snapshot.get("enemies", [])],
            "allies": [_abyss_member_brief(member) for member in snapshot.get("allies", [])]}


def abyss_cancel(account: str) -> dict:
    """Signal the running executor without waiting on its account task lock."""
    acc = _require(account, allow_disconnected=True)
    with _abyss_sessions_lock:
        event = _abyss_sessions.get(acc.email)
        if event is not None:
            event.set()
    return {"ok": True, "running": event is not None}


def abyss_rewards(account: str) -> dict:
    acc = _require(account)
    if _abyss_snapshot(acc.email)["running"]:
        raise ApiError(409, "请在深渊战斗结束后领取奖励")
    try:
        with account_task(acc, "深渊奖励领取"), resources.pin():
            result = abyss_claim_rewards(acc.client)
    except GameError as error:
        raise ApiError(400, str(error)) from error
    return {**result, **_status_snapshot(acc)}


def _abyss_training_status(state, waves):
    roles = {_instance_id(role): role for role in state.get("RoleDataContainer", {}).get("Roles", [])}
    contacts = _role_contacts(state)
    members = []
    maxed = 0
    for side in ("upper", "lower"):
        for slot, role_id in enumerate(waves[side]):
            role = roles.get(role_id)
            if not role:
                raise GameError("配队团员已不在仓库")
            sid = role.get("StaticID")
            level, star = role.get("LV"), role.get("Star")
            if not sid:
                raise GameError("配队团员资料不完整，请刷新账号")
            cap = star * 10 if type(star) is int and 1 <= star <= 6 else None
            intimacy = _role_intimacy(contacts.get(sid, {}))
            members.append({"roleId": role_id, "level": level, "maxLevel": cap, "intimacy": intimacy})
            if slot > 0 and not intimacy["next"]:
                maxed += 1
    return {"members": members, "maxedTargets": maxed}


def _run_abyss_repeat(acc, normalized, cancel_event, on_progress, turn):
    completed = 0
    total_battle_seconds = 0.0
    avg_battle_seconds = None
    error_detail = ""
    maxed = 0
    repeat_count = normalized["repeatCount"]
    stop_when_maxed = normalized["stopWhenAffinityMaxed"]

    def current_status():
        status = _abyss_training_status(acc.client.account_state or {}, normalized["waves"])
        with _abyss_sessions_lock:
            _abyss_repeat_state[acc.email].update(status, completed=completed, avgBattleSeconds=avg_battle_seconds)
            _abyss_progress.pop(acc.email, None)
        return status["maxedTargets"]

    while completed < repeat_count and not (stop_when_maxed and maxed == 6):
        if completed and cancel_event.wait(config.request_delay_seconds()):
            error_detail = "已中止"
            break
        try:
            with turn(f"第 {completed + 1} 场"):
                maxed = current_status()
                if stop_when_maxed and maxed == 6:
                    break
                # Another task may change the warehouse or a schedule between rounds.
                battle = normalize_abyss_config(acc.client.account_state or {}, _ABYSS_FIRST_SCENE,
                                                normalized["waves"], now=game_clock.now_ms(acc.client) / 1000)
                started_at = time.monotonic()
                result = run_task(acc.client, "abyss_auto", {**battle, "_cancel_event": cancel_event,
                                                             "_on_progress": on_progress})
                if not result.get("ok"):
                    error_detail = result.get("detail") or "挑战失败"
                    break
                if not result.get("confirmed"):
                    error_detail = "未收到本场第一关的奖励结算"
                    break
                completed += 1
                total_battle_seconds += time.monotonic() - started_at
                avg_battle_seconds = total_battle_seconds / completed
                maxed = current_status()
        except (GameError, GameMessage, WaitCancelled) as error:
            error_detail = str(error) or type(error).__name__
            break
        except Exception as error:
            log.exception("深渊第一关重复战斗中断，已完成 %d 场", completed)
            error_detail = network_error_message(error, "战斗中断") or str(error) or type(error).__name__
            break
    reason = error_detail or ("6 位培养团员亲密度均已达上限" if stop_when_maxed and maxed == 6 else "已达到设定次数")
    return {"ok": not error_detail, "detail": f"第一关已完成 {completed}/{repeat_count} 场，{reason}",
            "completed": completed, "repeatCount": repeat_count, "maxedTargets": maxed,
            "avgBattleSeconds": avg_battle_seconds}


def abyss_run(account: str, scene_id, waves, auto_advance: bool = False, *, repeat=False,
              repeat_count=ABYSS_DEFAULT_REPEAT_COUNT, stop_when_affinity_maxed=True) -> dict:
    """Persist a configuration and execute one Abyss battle or stage sequence."""
    acc = _require(account)
    try:
        normalized = _abyss_config(acc, scene_id, waves, auto_advance, repeat, repeat_count, stop_when_affinity_maxed)
    except GameError as error:
        raise ApiError(400, str(error)) from error
    cancel_event = threading.Event()
    from .maintenance import service as maintenance_service
    maintenance_service.track_event(cancel_event)
    with _abyss_sessions_lock:
        if acc.email in _abyss_sessions:
            raise ApiError(409, "当前账号已有深渊战斗正在运行")
        _abyss_sessions[acc.email] = cancel_event
        _abyss_progress.pop(acc.email, None)
        if repeat:
            _abyss_repeat_state[acc.email] = {"mode": "repeat", "completed": 0, "repeatCount": repeat_count,
                                              "stopWhenAffinityMaxed": stop_when_affinity_maxed, "avgBattleSeconds": None}

    def on_progress(snapshot):
        progress = _battle_progress_brief(snapshot)
        with _abyss_sessions_lock:
            if _abyss_sessions.get(acc.email) is cancel_event:
                _abyss_progress[acc.email] = progress

    try:
        _save_abyss_config(acc, normalized)
        name = "深渊重复战斗" if repeat else ("深渊自动推关" if auto_advance else "虚构深渊")
        with _stage_batch(acc, name, cancel_event, stop_message="深渊战斗已中止") as turn:
            params = {**normalized, "_cancel_event": cancel_event, "_on_progress": on_progress}
            if repeat:
                result = _run_abyss_repeat(acc, normalized, cancel_event, on_progress, turn)
            elif auto_advance:
                result = run_task(acc.client, "abyss_auto", {**params, "_stage_turn": turn})
            else:
                with turn():
                    result = run_task(acc.client, "abyss_auto", params)
    except (GameError, WaitCancelled) as error:
        raise ApiError(400, str(error)) from error
    finally:
        with _abyss_sessions_lock:
            if _abyss_sessions.get(acc.email) is cancel_event:
                del _abyss_sessions[acc.email]
                _abyss_progress.pop(acc.email, None)
                _abyss_repeat_state.pop(acc.email, None)
    # Keep the standard task result shape so the existing log renderer can show
    # ``lines``/``detail`` directly while retaining the normalized config for
    # callers that need to inspect it.
    return {
        "ok": bool(result.get("ok", True)),
        "detail": result.get("detail", ""),
        "lines": result.get("lines", []),
        "config": normalized,
        "result": result,
        **_status_snapshot(acc),
    }


def _download_paths() -> dict:
    if config.PLATFORM == "android":
        location = "系统下载文件夹"
    elif config.PLATFORM == "ios":
        name = "LucimaTools 调试" if config.TEST_SERVER else "LucimaTools"
        location = f"文件 → 我的 iPhone / iPad → {name}"
    else:
        return {"downloadPath": str(config.get_download_directory()),
                "defaultDownloadPath": str(config.default_download_directory())}
    return {"downloadPath": location, "defaultDownloadPath": location}


def get_config() -> dict:
    from .logutil import LOG_FILE
    pc = config.get_proxy_config()
    return {
        "version": config.APP_VERSION,      # 关于页版本徽章（前端不写死，见 backend/version.py）
        "platform": config.PLATFORM,
        "proxyMode": pc["mode"],
        "proxy": pc["manual"],
        "proxyEffective": pc["effective"],
        "requestDelay": config.get_request_delay_config(),
        "autoRelogin": config.get_auto_relogin_config(),
        "logPath": str(LOG_FILE),
        **_download_paths(),
    }


def get_frontend_settings() -> dict:
    return {"settings": config.load_frontend_settings()}


def set_frontend_settings(settings: dict | None) -> dict:
    try:
        return {"settings": config.save_frontend_settings(settings or {})}
    except (ValueError, RuntimeError) as error:
        raise ApiError(400, str(error)) from error


def _next_background_task_at_ms() -> int | None:
    """Find the earliest fixed task deadline across active account sessions.

    The background timer is a global, credential-free diagnostic endpoint, so
    it must not ask the browser to choose an account.  Active accounts already
    own the same task snapshots used by the scheduler; projecting their next
    un-clamped deadline gives the application clock its real schedule axis.
    Accounts without a fixed-time task are simply ignored and the timer keeps
    its lightweight open-ended fallback.
    """
    candidates: list[int] = []
    for account in accounts.all_accounts():
        getter = getattr(account, "next_fixed_task_at_ms", None)
        if not callable(getter):
            continue
        try:
            target = getter()
        except Exception:
            log.exception("[background-test] unable to read account task deadline")
            continue
        if target is None:
            continue
        try:
            candidates.append(int(target))
        except (TypeError, ValueError, OverflowError):
            continue
    return min(candidates) if candidates else None


def runtime_diagnostics(phase: str | None = None,
                        planned_duration_ms: float | None = None,
                        planned_wake_at_ms: float | None = None) -> dict:
    """Return the backend application clock and the wall clock.

    The endpoint is global and deliberately does not require an account.  The
    timer itself lives in a native Python ``Event.wait`` thread; a browser
    heartbeat cannot advance ``appElapsedMs``.
    """
    if phase == "start" and planned_duration_ms is None and planned_wake_at_ms is None:
        planned_wake_at_ms = _next_background_task_at_ms()
    if planned_duration_ms is None and planned_wake_at_ms is None:
        # Keep the no-argument call shape for lightweight integrations that
        # replace the timer provider in tests or embedded builds.
        result = background_timer.runtime_diagnostics(phase)
    else:
        result = background_timer.runtime_diagnostics(
            phase, planned_duration_ms, planned_wake_at_ms,
        )
    log.info(
        "[background-test] phase=%s snapshot=%s",
        phase if phase in {"start", "stop"} else "snapshot",
        json.dumps(result, ensure_ascii=False, separators=(",", ":")),
    )
    return result


def dev_unlock(passphrase: str | None) -> dict:
    """只返回布尔结果。"""
    return {"ok": config.check_dev_pass(passphrase)}


def dev_request_history(account: str, passphrase: str | None = None) -> dict:
    """Return recent requests and unique routes for the selected account."""
    if not config.check_dev_pass(passphrase):
        raise ApiError(403, "无权执行此操作")
    acc = _require(account)
    getter = getattr(acc.client, "recent_requests", None)
    route_getter = getattr(acc.client, "recent_routes", None)
    if callable(getter):
        try:
            history = getter(30)
        except TypeError:
            history = getter()
    else:
        history = []
    if callable(route_getter):
        try:
            routes = route_getter(30)
        except TypeError:
            routes = route_getter()
    else:
        routes = []
    return {
        "history": history,
        "routes": routes,
    }


def dev_call(account: str, route: str, data: dict | None, use_auth: bool = True,
             passphrase: str | None = None) -> dict:
    """保留完整响应，包括非 JSON 消息。只合并当前会话已确认的道具余额。"""
    from contextlib import nullcontext

    if not config.check_dev_pass(passphrase):
        raise ApiError(403, "无权执行此操作")
    acc = _require(account)
    route = (route or "").strip()
    if not route:
        raise ApiError(400, "route 不能为空")
    if not isinstance(data, dict):
        data = {}

    c = acc.client
    ensure_transport = getattr(c, "_ensure_request_transport", None)
    if callable(ensure_transport):
        ensure_transport()
    # Keep response application in the same order as normal game requests.
    # The inventory lock itself is only held briefly by the shared merger.
    with account_task(acc, "开发者操作"), resources.pin():
        with getattr(c, "_call_serial_lock", nullcontext()):
            return _dev_call_locked(c, route, data, use_auth)


def _dev_call_locked(c, route: str, data: dict, use_auth: bool) -> dict:
    import json as _json
    import time as _time
    import gzip as _gzip

    # use_auth：自动补 AID/SessionID（绝大多数 route 都要）。关掉可试探免登录接口。
    sent = c._auth_data(data) if use_auth else dict(data)
    payload = {"data": sent, "route": route}
    body = _json.dumps(payload).encode("utf-8")
    # 此处不经过 GameClient.call，需单独记录历史并兼容只支持 record_route 的客户端。
    history_id = None
    record_request = getattr(c, "record_request", None)
    if callable(record_request):
        try:
            history_id = record_request(
                route,
                sent,
                request_payload=payload,
                source="console",
                allow_login=True,
            )
        except TypeError:
            history_id = record_request(route, sent)
    else:
        record_route = getattr(c, "record_route", None)
        if callable(record_route):
            record_route(route)

    t0 = _time.time()
    from .maintenance import service as maintenance_service
    bulletin_token = maintenance_service.observation_token()
    try:
        c._sync_proxy()
        request_http = getattr(c, "_request_http", None)
        if callable(request_http):
            resp = request_http("PUT", config.GAME_ROUTER, content=body)
        else:
            # Compatibility for lightweight test doubles predating pacing.
            resp = c._client.request("PUT", config.GAME_ROUTER, content=body)
    except Exception as error:
        update_history = getattr(c, "update_request_history", None)
        if callable(update_history):
            update_history(history_id, error=str(error))
        raise
    elapsed = int((_time.time() - t0) * 1000)

    raw = resp.content
    was_gzip = raw[:2] == b"\x1f\x8b"
    if was_gzip:
        try:
            raw = _gzip.decompress(raw)
        except Exception:
            pass
    text = raw.decode("utf-8", "replace")
    out = {
        "ok": True,
        "request": payload,          # 原样回显真正发出去的东西（含补上的鉴权字段）
        "status": resp.status_code,
        "rawText": text[:200_000],   # 大响应截断，避免把前端卡死
        "rawLen": len(text),
        "isJson": False,
        "gzip": was_gzip,
        "elapsedMs": elapsed,
        "route": route,
    }
    try:
        out["json"] = _json.loads(text)
        out["isJson"] = True
    except _json.JSONDecodeError:
        pass
    if (200 <= resp.status_code < 300 and out["isJson"]
            and route == "GameServerDBSettingHandler.QueryBulletinInfoResult"):
        from .resource_update import service as resource_service
        resource_service.observe(out["json"], token=bulletin_token)
    if maintenance_service.observe_response(out["json"] if out["isJson"] else text):
        c._mark_disconnected("maintenance")
        log.warning("[dev] %s returned Server Maintain; tasks stopped", route)
    elif is_duplicate_login_message(text):
        mark_disconnected = getattr(c, "_mark_disconnected", None)
        if callable(mark_disconnected):
            mark_disconnected("duplicate_login")
        log.warning("[dev] %s returned Duplicate Login; connection marked disconnected", route)
    elif (200 <= resp.status_code < 300 and isinstance(out.get("json"), dict)
          and route != "AccountHandler.Login" and c.aid and c.session_id
          and sent.get("AID") == c.aid and sent.get("SessionID") == c.session_id):
        apply_items = getattr(c, "_apply_now_items", None)
        if callable(apply_items):
            apply_items(out["json"])
        if route == "TeamSettingHandler.SaveTeamSetting":
            c._apply_saved_team(out["json"])
    update_history = getattr(c, "update_request_history", None)
    if callable(update_history):
        update_history(
            history_id,
            response=out.get("json"),
            response_text=text,
            status=resp.status_code,
            is_json=out["isJson"],
            gzip=was_gzip,
        )
    log.info("[dev] %s -> HTTP %s %s %d 字节%s", route, resp.status_code,
             "JSON" if out["isJson"] else "明文", len(text),
             " (gzip)" if was_gzip else "")
    return out


def get_logs(lines: int = 300) -> dict:
    """返回开发者日志末尾若干行，供应用内查看/复制发给开发者。"""
    from .logutil import LOG_FILE
    try:
        text = LOG_FILE.read_text(encoding="utf-8", errors="replace")
        tail = "".join(text.splitlines(keepends=True)[-lines:])
        return {"path": str(LOG_FILE), "content": tail}
    except FileNotFoundError:
        return {"path": str(LOG_FILE), "content": "（暂无日志）"}
    except Exception as e:
        return {"path": str(LOG_FILE), "content": f"（读取失败：{e}）"}


def _export_result(target: Path) -> dict:
    path = f"{_download_paths()['downloadPath']} → {target.name}" if config.PLATFORM == "ios" else str(target)
    return {"ok": True, "path": path, "name": target.name}


def save_logs() -> dict:
    """Save retained developer logs to the user-visible export directory."""
    if config.PLATFORM == "android":
        raise ApiError(400, "Android 端需要通过系统文件接口保存日志")
    try:
        from .logutil import save_developer_logs
        target = save_developer_logs()
        return _export_result(target)
    except Exception as error:
        raise ApiError(400, f"保存开发者日志失败：{error}") from error


_EQUIPMENT_FILTER_EXPORT_FORMAT = "ark-equipment-filter-scheme"
_EQUIPMENT_FILTER_EXPORT_VERSION = 2
_EQUIPMENT_FILTER_EXPORT_MAX_BYTES = 1024 * 1024


def _equipment_filter_export_filename(name: str) -> str:
    safe_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .")
    safe_name = safe_name[:80].rstrip(" .") or "未命名方案"
    return f"LucimaTools-equipment-filter-{safe_name}.json"


def export_equipment_filter_scheme(payload: dict) -> dict:
    """Save one equipment-filter scheme to the configured download directory."""
    if config.PLATFORM == "android":
        raise ApiError(400, "Android 端需要通过系统文件接口导出方案")
    if not isinstance(payload, dict):
        raise ApiError(400, "导出内容不是有效的筛选方案")
    if payload.get("format") != _EQUIPMENT_FILTER_EXPORT_FORMAT:
        raise ApiError(400, "导出方案格式无效")
    version = payload.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or not 1 <= version <= _EQUIPMENT_FILTER_EXPORT_VERSION:
        raise ApiError(400, "导出方案版本无效")
    scheme = payload.get("scheme")
    if not isinstance(scheme, dict):
        raise ApiError(400, "导出方案数据缺失")
    name = scheme.get("name")
    slots = scheme.get("slots")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "导出方案名称缺失")
    if not isinstance(slots, dict):
        raise ApiError(400, "导出方案的部位规则缺失")

    export_data = {
        "format": _EQUIPMENT_FILTER_EXPORT_FORMAT,
        "version": version,
        "scheme": scheme,
    }
    contents = (json.dumps(export_data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(contents) > _EQUIPMENT_FILTER_EXPORT_MAX_BYTES:
        raise ApiError(400, "方案文件超过 1 MB，无法导出")
    try:
        directory = config.get_download_directory()
        directory.mkdir(parents=True, exist_ok=True)
        base = directory / _equipment_filter_export_filename(name.strip())
        target = base
        suffix = 1
        while target.exists():
            target = directory / f"{base.stem}-{suffix}{base.suffix}"
            suffix += 1
        target.write_bytes(contents)
        return _export_result(target)
    except OSError as error:
        raise ApiError(400, f"导出装备筛选方案失败：{error}") from error


_ENCYCLOPEDIA_IMAGE_MAX_BYTES = 32 * 1024 * 1024
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _encyclopedia_image_filename(character_id: str, name: str) -> str:
    """Build a filesystem-safe, human-readable encyclopedia image name."""
    def safe_part(value: str, fallback: str, limit: int) -> str:
        value = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", value).strip(" .")
        return (value[:limit].rstrip(" .") or fallback)

    safe_id = safe_part(character_id, "unknown", 40)
    safe_name = safe_part(name, "未命名角色", 80)
    return f"LucimaTools-encyclopedia-{safe_id}-{safe_name}.png"


def save_encyclopedia_image(payload: dict) -> dict:
    """Save a rendered static encyclopedia card to the configured download folder."""
    if config.PLATFORM == "android":
        raise ApiError(400, "Android 端需要通过系统文件接口保存图鉴图片")
    if not isinstance(payload, dict):
        raise ApiError(400, "图鉴图片数据无效")

    character_id = payload.get("characterId")
    name = payload.get("name")
    encoded = payload.get("pngBase64")
    if not isinstance(character_id, str) or not character_id.strip():
        raise ApiError(400, "图鉴角色编号缺失")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "图鉴角色名称无效")
    if not isinstance(encoded, str) or not encoded:
        raise ApiError(400, "图鉴图片数据缺失")
    # Reject oversized input before decoding so a malformed request cannot
    # allocate an unbounded buffer. Whitespace/data URLs are intentionally not
    # accepted: the frontend contract sends the raw base64 payload only.
    encoded_limit = ((_ENCYCLOPEDIA_IMAGE_MAX_BYTES + 2) // 3) * 4
    if len(encoded) > encoded_limit:
        raise ApiError(400, "图鉴图片超过 32 MB，无法保存")
    try:
        contents = base64.b64decode(encoded.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as error:
        raise ApiError(400, "图鉴图片不是有效的 Base64 数据") from error
    if len(contents) > _ENCYCLOPEDIA_IMAGE_MAX_BYTES:
        raise ApiError(400, "图鉴图片超过 32 MB，无法保存")
    if not contents.startswith(_PNG_SIGNATURE):
        raise ApiError(400, "图鉴图片不是有效的 PNG 文件")

    try:
        directory = config.get_download_directory()
        directory.mkdir(parents=True, exist_ok=True)
        base = directory / _encyclopedia_image_filename(
            character_id.strip(), name.strip()
        )
        suffix = 0
        while True:
            target = base if suffix == 0 else directory / (
                f"{base.stem}-{suffix}{base.suffix}"
            )
            try:
                # Exclusive creation preserves the no-overwrite guarantee even
                # when two browser clicks arrive concurrently.
                with target.open("xb") as handle:
                    handle.write(contents)
                break
            except FileExistsError:
                suffix += 1
        return _export_result(target)
    except OSError as error:
        raise ApiError(400, f"保存图鉴图片失败：{error}") from error


def set_config(proxy: str | None, proxy_mode: str | None = None,
               download_path: str | None = None,
               reset_download_path: bool = False,
               request_delay_enabled=None,
               request_delay_ms=None,
               request_delay_jitter=None,
               auto_relogin_enabled=None,
               auto_relogin_delay_seconds=None) -> dict:
    config.set_proxy_config(mode=proxy_mode, manual=proxy)
    try:
        config.set_request_delay_config(
            enabled=request_delay_enabled,
            delay_ms=request_delay_ms,
            jitter_percent=request_delay_jitter,
        )
    except (ValueError, RuntimeError) as error:
        raise ApiError(400, str(error)) from error
    try:
        auto_relogin = config.set_auto_relogin_config(
            enabled=auto_relogin_enabled,
            delay_seconds=auto_relogin_delay_seconds,
        )
    except (ValueError, RuntimeError) as error:
        raise ApiError(400, str(error)) from error
    if auto_relogin_enabled is not None or auto_relogin_delay_seconds is not None:
        for account in accounts.all_accounts():
            account._wake.set()
    try:
        if reset_download_path:
            config.set_download_directory(None)
        elif download_path is not None:
            config.set_download_directory(download_path)
    except (ValueError, RuntimeError) as error:
        raise ApiError(400, str(error)) from error
    pc = config.get_proxy_config()
    request_delay = config.get_request_delay_config()
    return {
        "proxyMode": pc["mode"], "proxy": pc["manual"], "proxyEffective": pc["effective"],
        "requestDelay": request_delay,
        "autoRelogin": auto_relogin,
        **_download_paths(),
    }
