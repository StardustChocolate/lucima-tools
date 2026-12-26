"""标准库 HTTP 服务器（替代 FastAPI）。

纯 stdlib（http.server），无 pydantic/uvicorn 依赖，故可在 Windows(PyInstaller)
与 Android(Chaquopy) 共用同一份服务器代码。每请求一线程（ThreadingHTTPServer），
各账号的独立会话与后台调度由 accounts 模块管理。

对外提供 serve(port, host) 阻塞启动，及 make_server(port, host) 返回 server 对象
（Android 端在后台线程调 serve_forever）。
"""
from __future__ import annotations

import json
import mimetypes
import posixpath
import re
import select
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse, parse_qs

from . import appcore
from . import config
from . import redeem_codes
from .encyclopedia_resources import resource_config as encyclopedia_resource_config
from .encyclopedia import EncyclopediaError, service as encyclopedia_service, bond_service as bond_encyclopedia_service
from .updater import UpdateError, service as update_service
from .resource_update import service as resource_service
from . import runtime_data as resources
from . import maintenance
from .appcore import ApiError
from .task_state import WaitCancelled, request_abandoned
from .game_client import DuplicateLoginError, MaintenanceError
from .logutil import network_error_message, setup as _setup_log

log = _setup_log()

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")

# WebView 需要可定位的媒体响应，才能在切换横竖屏时从相同进度接播。
_MEDIA_TYPES = {".mp4": "video/mp4"}
_MEDIA_RANGE = re.compile(r"bytes=([0-9]{0,19})-([0-9]{0,19})", re.IGNORECASE)

# 静态挂载点：URL 前缀 -> 本地目录
_STATIC_MOUNTS = {
    "/static/": appcore.FRONTEND_DIR,
    "/assets/": appcore.ASSETS_DIR,
}

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 27843


def _shop_trace(run) -> str:
    """只记录前端生成的本轮编号和次数，不记录账号、登录标识或筛选内容。"""
    if not isinstance(run, dict):
        return ""
    trace, number = run.get("id"), run.get("round")
    if (not isinstance(trace, str) or not re.fullmatch(r"[0-9a-f]{8}", trace)
            or type(number) is not int or not 0 <= number <= 999):
        return ""
    return f" run={trace} round={number}"


def _log_shop_event(body: dict) -> dict:
    if not isinstance(body, dict):
        raise ApiError(400, "商店诊断参数无效")
    trace = _shop_trace(body)
    shop, event, phase = body.get("shop"), body.get("event"), body.get("phase")
    counts = [body.get(key) for key in ("seq", "requests", "matches")]
    if (not trace or shop not in ("secret", "star")
            or event not in ("start", "matched", "skip", "bought", "stop", "logout", "delete",
                             "replace", "maintenance", "relogin", "restore", "timeout", "error", "end")
            or phase not in ("querying", "running", "matched", "buying", "stopped", "empty", "error", "idle")
            or any(type(n) is not int or not 0 <= n <= 999999 for n in counts)):
        raise ApiError(400, "商店诊断参数无效")
    log.info("[shop-ui] shop=%s%s seq=%d event=%s phase=%s requests=%d matches=%d waiting=%s active=%s",
             shop, trace, counts[0], event, phase, counts[1], counts[2],
             body.get("waiting") is True, body.get("active") is True)
    return {"ok": True}


@resources.pinned
@maintenance.operation
def _route_api(method: str, path: str, body: dict, query: dict) -> dict:
    """把 (method, path, body, query) 分派到 appcore，返回结果 dict。
    多账号：account 参数 POST 从 body 取、GET 从 query 取。"""
    update_routes = {
        "/api/update/status", "/api/update/check", "/api/update/ignore", "/api/update/install", "/api/update/channel",
        "/api/logs", "/api/logs/auto", "/api/logs/save", "/api/config", "/api/tasks/cancel-wait",
        "/api/preferences", "/api/diagnostics/runtime", "/api/diagnostics/shop",
        "/api/encyclopedia/resources", "/api/encyclopedia/save-image",
    }
    if update_service.is_installing() and path not in update_routes and not path.startswith("/api/encyclopedia/"):
        raise ApiError(409, "正在准备软件更新，请等待当前操作完成")
    if method == "POST":
        if path == "/api/encyclopedia/check":
            return encyclopedia_service.check(force=body.get("force") is True)
        if path == "/api/encyclopedia/bonds/check":
            return bond_encyclopedia_service.check(force=body.get("force") is True)
        if path == "/api/resources/check":
            return resource_service.request_check()
        if path == "/api/login":
            return appcore.login(body["account"], body["password"])
        if path == "/api/login/saved":
            return appcore.login_saved(body["account"])
        if path == "/api/tasks/auto":
            return appcore.run_auto(body.get("account"), body.get("taskIds", []), body.get("params", {}))
        if path == "/api/tasks/run":
            return appcore.run(body.get("account"), body.get("taskIds", []), body.get("params", {}))
        if path == "/api/diagnostics/shop":
            return _log_shop_event(body)
        if path == "/api/tasks/cancel-wait":
            return appcore.cancel_waiting(body.get("account"), body.get("requestIds"))
        if path == "/api/shop/reset":
            return appcore.shop_reset_ep(
                body.get("account"), body.get("useGold", True), body.get("autoBuy", []),
                body.get("equipmentScheme"), body.get("shopRun"),
            )
        if path == "/api/shop/release":
            return appcore.shop_release_ep(
                body.get("account"), body.get("holdId"), body.get("shopRun"), body.get("wanted"))
        if path == "/api/shop/buy":
            return appcore.shop_buy_ep(body.get("account"), body["index"], body.get("shopRun"))
        if path == "/api/star-source/query":
            return appcore.star_source_query_ep(body.get("account"), body.get("shopRun"))
        if path == "/api/star-source/refresh":
            return appcore.star_source_refresh_ep(body.get("account"), body.get("scheme"), body.get("shopRun"))
        if path == "/api/star-source/buy":
            return appcore.star_source_buy_ep(body.get("account"), body.get("index"), body.get("shopRun"))
        if path == "/api/customized-equip/action":
            return appcore.customized_equip_ep(body.get("account"), body.get("action"), body)
        if path == "/api/store/buy":
            return appcore.store_buy_ep(body.get("account"), body.get("picks", []))
        if path == "/api/activity-store/buy":
            return appcore.activity_store_buy(body.get("account"), body.get("storeId"), body.get("itemId"),
                                             body.get("count"), body.get("startMs"), picks=body.get("picks"))
        if path == "/api/equipment-sale/batch/start":
            return appcore.start_drop_batch(body.get("account"), body.get("rule"))
        if path == "/api/equipment-sale/batch/finish":
            return appcore.finish_drop_batch(body.get("account"), body.get("batchId"))
        if path in ("/api/equipment-sale/preview", "/api/equipment-sale/sell"):
            return appcore.equipment_sale_action(body.get("account"), body.get("rule"),
                execute=path.endswith("/sell"), confirmation=body.get("confirmation"))
        if path in ("/api/inventory-sale/preview", "/api/inventory-sale/sell"):
            return appcore.inventory_sale_action(body.get("account"), body.get("kind"), body.get("rule"),
                execute=path.endswith("/sell"), confirmation=body.get("confirmation"))
        if path == "/api/sweep/run":
            return appcore.sweep_run(body.get("account"), body["sceneId"], body["teamId"],
                                     body.get("quick", True), body.get("saleRule"), body.get("batchId"),
                                     body.get("sweepRun"))
        if path == "/api/activity/run":
            urgent_modes = (body.get("urgentSpecializations")
                            if "urgentSpecializations" in body
                            else body.get("urgentSpecialization"))
            return appcore.activity_run(body.get("account"), body["sceneId"], body["teamId"],
                                        body.get("supportCuid"), body.get("quick", True),
                                        urgent_modes, body.get("saleRule"), body.get("batchId"),
                                        body.get("reserveUrgent") is True)
        if path == "/api/activity/rewards/claim":
            return appcore.activity_claim_rewards(body.get("account"), body.get("kind"))
        if path == "/api/activity/progress/run":
            return appcore.activity_progress_run(body.get("account"), body.get("family"),
                                                 body.get("teamId"), body.get("supportCuid"), body.get("saleRule"))
        if path == "/api/activity/progress/cancel":
            return appcore.activity_progress_cancel(body.get("account"))
        if path == "/api/main-story/run":
            return appcore.main_story_run(body.get("account"), body.get("teamId"), body.get("supportCuid"),
                                          body.get("includeSide") is True, replay_incomplete=body.get("replayIncomplete") is True,
                                          sale_rule=body.get("saleRule"))
        if path == "/api/main-story/cancel":
            return appcore.main_story_cancel(body.get("account"))
        if path == "/api/main-story/rewards":
            return appcore.main_story_rewards(body.get("account"))
        if path == '/api/gacha/selection':
            return appcore.gacha_selection(body)
        if path == '/api/gacha/milestones/claim':
            return appcore.gacha_claim_milestones(body.get('account'), body.get('poolId'))
        if path == '/api/gacha/start':
            return appcore.gacha_start(body.get('account'), body.get('params'), body.get('requestId'))
        if path == '/api/gacha/cancel':
            return appcore.gacha_cancel(body.get('account'), body.get('id'))
        if path == '/api/gacha/history/sync':
            return appcore.gacha_history_sync(body.get('account'))
        if path == "/api/activity/urgent/clear":
            return appcore.activity_clear_urgent(
                body.get("account"), body["teamId"], body.get("supportCuid"), body.get("saleRule"), body.get("batchId"))
        if path in ("/api/abyss/config", "/api/abyss/run"):
            waves = body.get("waves")
            if waves is None:
                waves = {"upper": body.get("upper"), "lower": body.get("lower")}
            action = appcore.abyss_set if path.endswith("/config") else appcore.abyss_run
            mode = body.get("mode", "challenge")
            if mode not in ("challenge", "repeat"):
                raise appcore.ApiError(400, "未知深渊模式")
            kwargs = {}
            if mode == "repeat":
                kwargs = {"repeat": True, "repeat_count": body.get("repeatCount", appcore.ABYSS_DEFAULT_REPEAT_COUNT),
                          "stop_when_affinity_maxed": body.get("stopWhenAffinityMaxed", True)}
            elif "repeatCount" in body or "stopWhenAffinityMaxed" in body:
                raise appcore.ApiError(400, "仅重复战斗支持次数与亲密度选项")
            return action(body.get("account"), body.get("sceneId"), waves, body.get("autoAdvance", False), **kwargs)
        if path == "/api/abyss/cancel":
            return appcore.abyss_cancel(body.get("account"))
        if path == "/api/abyss/rewards":
            return appcore.abyss_rewards(body.get("account"))
        if path == "/api/guild/overview":
            return appcore.guild_overview(body.get("account"))
        if path == "/api/guild/action":
            return appcore.guild_action(body.get("account"), body.get("action"), body)
        if path == "/api/guild/store/buy":
            return appcore.guild_store_buy(body.get('account'), body)
        if path == "/api/support/search":
            return appcore.support_search(body.get("account"), body.get("query"))
        if path == "/api/support/favorite":
            return appcore.support_fav_add(body.get("account"), body["cuid"])
        if path == "/api/support/unfavorite":
            return appcore.support_fav_remove(body.get("account"), body["cuid"])
        if path == "/api/arena/config":
            return appcore.arena_set(body.get("account"), body.get("picked"),
                                     body.get("teamId"))
        if path == "/api/redeem-codes/refresh":
            return appcore.refresh_redeem_codes(body.get("account"))
        if path == "/api/status/refresh":
            return appcore.refresh_status(body.get("account"))
        if path == "/api/toggles":
            return appcore.set_toggles(body.get("account"), body.get("toggles", {}), body.get("params"))
        if path == "/api/accounts/logout":
            return appcore.logout(body["account"])
        if path == "/api/accounts/delete":
            return appcore.delete_account(body["account"])
        if path == "/api/accounts/restore":
            return appcore.restore_account(body["account"])
        if path == "/api/accounts/start":
            return appcore.start_account_tasks(body.get("account"))
        if path == "/api/config":
            return appcore.set_config(
                body.get("proxy"), body.get("proxyMode"), body.get("downloadPath"),
                bool(body.get("resetDownloadPath")),
                body.get("requestDelayEnabled") if "requestDelayEnabled" in body else None,
                body.get("requestDelayMs") if "requestDelayMs" in body else None,
                body.get("requestDelayJitter") if "requestDelayJitter" in body else None,
                body.get("autoReloginEnabled") if "autoReloginEnabled" in body else None,
                body.get("autoReloginDelaySeconds") if "autoReloginDelaySeconds" in body else None,
            )
        if path == "/api/preferences":
            return appcore.set_frontend_settings(body.get("settings"))
        if path == "/api/logs/save":
            return appcore.save_logs()
        if path == "/api/equipment-filter/export":
            return appcore.export_equipment_filter_scheme(body)
        if path == "/api/encyclopedia/save-image":
            return appcore.save_encyclopedia_image(body)
        if path == "/api/diagnostics/runtime":
            return appcore.runtime_diagnostics(
                body.get("phase"), body.get("plannedDurationMs"),
                body.get("plannedWakeAtMs"),
            )
        if path == "/api/update/check":
            return update_service.request_check()
        if path == "/api/update/channel":
            if not config.check_dev_pass(body.get("pass")):
                raise ApiError(403, "无权执行此操作")
            try:
                return update_service.set_channel(str(body.get("channel") or ""))
            except (UpdateError, ValueError, RuntimeError) as exc:
                raise ApiError(400, str(exc)) from exc
        if path == "/api/update/ignore":
            try:
                return update_service.ignore(str(body.get("version") or ""))
            except UpdateError as exc:
                raise ApiError(400, str(exc)) from exc
        if path == "/api/update/install":
            try:
                return update_service.install()
            except UpdateError as exc:
                raise ApiError(400, str(exc)) from exc
        if path == "/api/dev/unlock":
            return appcore.dev_unlock(body.get("pass"))
        if path == "/api/dev/history":
            return appcore.dev_request_history(body.get("account"), body.get("pass"))
        if path == "/api/dev/call":
            return appcore.dev_call(body.get("account"), body.get("route"),
                                    body.get("data"), body.get("useAuth", True),
                                    body.get("pass"))
    elif method == "GET":
        if path == "/api/accounts":
            return appcore.list_accounts()
        if path == "/api/status":
            return appcore.status(query.get("account"))
        if path == "/api/mail/options":
            return appcore.mailbox_options(query.get("account"), query.get("refresh") == "1")
        if path == "/api/roster":
            return appcore.roster(query.get("account"))
        if path in ("/api/inventory", "/api/roster/equipment"):
            try:
                since = int(query["since"]) if query.get("since") else None
            except (ValueError, TypeError):
                raise ApiError(400, "背包版本号无效")
            if path == "/api/roster/equipment":
                return appcore.roster_equipment(query.get("account"), since, query.get("epoch"))
            return appcore.inventory(query.get("account"), since, query.get("epoch"))
        if path == "/api/logs/auto":
            return appcore.auto_logs(query.get("account"), int(query.get("since") or 0),
                                     redeem_sync=query.get("redeemSync"))
        if path == "/api/tasks":
            return appcore.tasks()
        if path == "/api/sweep/options":
            return appcore.sweep_options(query.get("account"), query.get("kind") or "hunt")
        if path == "/api/store/options":
            return appcore.store_options(query.get("account"))
        if path == "/api/activity/rewards/options":
            return appcore.activity_rewards_options(query.get("account"))
        if path == "/api/activity/options":
            return appcore.activity_options(query.get("account"))
        if path == "/api/main-story/options":
            return appcore.main_story_options(query.get("account"), query.get("includeSide") == "1",
                                              replay_incomplete=query.get("replayIncomplete") == "1")
        if path == "/api/activity/supports":
            return appcore.activity_supports(query.get("account"))
        if path == "/api/support/friends":
            return appcore.support_friends(query.get("account"))
        if path == "/api/abyss/options":
            return appcore.abyss_options(query.get("account"))
        if path == "/api/arena/options":
            return appcore.arena_options(query.get("account"))
        if path == '/api/voting/options':
            return appcore.voting_options(query.get('account'))
        if path == '/api/anniversary/options':
            return appcore.anniversary_options(query.get('account'))
        if path == '/api/activity-store/options':
            return appcore.activity_store_options(query.get('account'))
        if path == '/api/gacha/options':
            return appcore.gacha_options(query.get('account'))
        if path == '/api/gacha/history':
            return appcore.gacha_history(query.get('account'), query.get('category', 'normal'),
                                         query.get('kind', 'role'), query.get('page', 1),
                                         show_historical_pity=query.get('showHistoricalPity') == '1',
                                         show_off_banner=query.get('showOffBanner') != '0')
        if path == "/api/config":
            return appcore.get_config()
        if path == "/api/preferences":
            return appcore.get_frontend_settings()
        if path == "/api/diagnostics/runtime":
            def _optional_number(key):
                value = query.get(key)
                if value in (None, ""):
                    return None
                try:
                    return float(value)
                except (TypeError, ValueError):
                    raise ApiError(400, f"{key} 无效")
            return appcore.runtime_diagnostics(
                query.get("phase"), _optional_number("plannedDurationMs"),
                _optional_number("plannedWakeAtMs"),
            )
        if path == "/api/update/status":
            return update_service.status()
        if path == "/api/resources/status":
            return resource_service.status()
        if path == "/api/encyclopedia/resources":
            return encyclopedia_resource_config()
        if path == "/api/encyclopedia/catalog":
            return encyclopedia_service.catalog()
        if path == "/api/encyclopedia/bonds/catalog":
            return bond_encyclopedia_service.catalog()
        if path == "/api/encyclopedia/bonds/detail":
            return bond_encyclopedia_service.detail(query.get("version"), query.get("id"))
        if path == "/api/encyclopedia/detail":
            return encyclopedia_service.detail(query.get("version"), query.get("id"))
        if path == "/api/logs":
            return appcore.get_logs()
    raise ApiError(404, f"未知接口 {method} {path}")


class LocalHTTPServer(ThreadingHTTPServer):
    # WebView 启动时会同时请求脚本、图标和片头。默认仅排队 5 个连接时，
    # Windows 偶尔直接拒绝新连接，导致首屏缺少资源。
    request_queue_size = max(32, ThreadingHTTPServer.request_queue_size)


class Handler(BaseHTTPRequestHandler):
    server_version = f"LucimaTools/{config.APP_VERSION}"

    # 静默默认日志（避免控制台刷屏 / GBK 乱码）
    def log_message(self, fmt, *args):
        pass

    # ---- 响应工具 ----
    def _send_json(self, obj: dict, status: int = 200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_bytes(self, data: bytes, ctype: str, status: int = 200, immutable: bool = False):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if immutable:
            self.send_header("Cache-Control", "private, max-age=31536000, immutable")
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    # ---- 静态文件 ----
    def _serve_static(self, path: str) -> bool:
        """命中静态资源则发送并返回 True；否则 False。"""
        # 根路径 / -> 前端首页
        if path == "/" or path == "":
            return self._serve_file(appcore.FRONTEND_DIR / "index.html")
        for prefix, base in _STATIC_MOUNTS.items():
            if path.startswith(prefix):
                rel = unquote(path[len(prefix):])
                # 防路径穿越：规范化后必须仍在 base 下
                safe = posixpath.normpath("/" + rel).lstrip("/")
                target = (base / safe).resolve()
                try:
                    target.relative_to(base.resolve())
                except ValueError:
                    self._send_json({"detail": "非法路径"}, 403)
                    return True
                resource_name = "assets/" + safe if prefix == "/assets/" else ""
                if resource_name in resources.DATA_FILES:
                    self._send_json(resources.read_json(resource_name))
                    return True
                return self._serve_file(target)
        return False

    def _serve_file(self, target: Path) -> bool:
        if not target.is_file():
            self._send_json({"detail": "文件不存在"}, 404)
            return True
        media_type = _MEDIA_TYPES.get(target.suffix.lower())
        if media_type:
            self._serve_media(target, media_type)
            return True
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send_bytes(target.read_bytes(), ctype)
        return True

    def _serve_media(self, target: Path, ctype: str):
        """支持浏览器发送的单段 Range，普通请求及多段请求返回完整媒体。"""
        size = target.stat().st_size
        start, stop = 0, size  # stop 不包含在响应中
        match = _MEDIA_RANGE.fullmatch(self.headers.get("Range", "").strip())
        partial = match and any(match.groups())
        if partial:
            first, last = match.groups()
            if first:
                start = int(first)
                if last:
                    stop = min(size, int(last) + 1)
            else:
                start = max(0, size - int(last))
            if start >= stop:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{stop - 1}/{size}")
        self.send_header("Content-Length", str(stop - start))
        try:
            self.end_headers()
            with target.open("rb") as media:
                media.seek(start)
                remaining = stop - start
                while remaining:
                    block = media.read(min(128 * 1024, remaining))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # 跳过动画、退出或切换构图时，WebView 会主动放弃尚未读完的片段。
            pass

    def _request_abandoned(self):
        # 此时已读完本次请求体。只窥视连接关闭信号，不读取数据或改变套接字超时。
        conn = self.connection
        try:
            readable, _, _ = select.select([conn], [], [], 0)
            return bool(readable) and not conn.recv(1, socket.MSG_PEEK)
        except (BlockingIOError, InterruptedError):
            return False
        except (OSError, ValueError):
            return True

    # ---- 请求分派 ----
    def _dispatch(self, method: str):
        parsed = urlparse(self.path)
        path = parsed.path
        if method == "GET" and path.startswith("/api/encyclopedia/bonds/objects/"):
            try:
                data, ctype = bond_encyclopedia_service.object(path.removeprefix("/api/encyclopedia/bonds/objects/"))
                self._send_bytes(data, ctype, immutable=True)
            except EncyclopediaError as error:
                self._send_json({"detail": str(error)}, 503)
            return
        if method == "GET" and path.startswith("/api/encyclopedia/objects/"):
            try:
                data, ctype = encyclopedia_service.object(path.removeprefix("/api/encyclopedia/objects/"))
                self._send_bytes(data, ctype, immutable=True)
            except EncyclopediaError as error:
                self._send_json({"detail": str(error)}, 503)
            return
        if path.startswith("/api/"):
            body = self._read_body() if method == "POST" else {}
            query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            request_account = body.get("account") if isinstance(body, dict) else None
            if not request_account:
                request_account = query.get("account")
            shop_trace = (_shop_trace(body.get("shopRun")) if isinstance(body, dict)
                          and path.startswith(("/api/shop/", "/api/star-source/")) else "")
            try:
                probe = self._request_abandoned if isinstance(getattr(self, "connection", None), socket.socket) else None
                token = request_abandoned.set(probe)
                try:
                    result = _route_api(method, path, body, query)
                except WaitCancelled:
                    if probe and probe():
                        log.info("%s %s -> abandoned before execution%s", method, path, shop_trace)
                        return
                    result = {"ok": False, "cancelled": True, "detail": "已取消等待，本次操作未执行"}
                finally:
                    request_abandoned.reset(token)
                result = appcore.attach_connection(result, request_account)
                try:
                    self._send_json(result)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    # 退出账号、页面超时等会丢弃在途响应。操作已返回，不能再发送一次错误响应。
                    log.warning("%s %s -> response abandoned%s", method, path, shop_trace)
                    return
                # 日志增量接口由每个在线页面持续轮询；正常响应没有诊断价值，
                # 记录它只会刷屏并挤掉真正有用的开发者日志。异常仍走下方分支记录。
                if path not in {"/api/logs/auto", "/api/inventory", "/api/roster/equipment", "/api/dev/history",
                                "/api/update/status", "/api/resources/status", "/api/diagnostics/shop"}:
                    log.info("%s %s -> 200%s", method, path, shop_trace)
            except EncyclopediaError as e:
                self._send_json({"detail": str(e)}, 503)
            except ApiError as e:
                detail = {"detail": e.message}
                if e.network_error:
                    detail["networkError"] = True
                self._send_json(appcore.attach_connection(detail, request_account), e.status)
                log.warning("%s %s -> %d%s %s", method, path, e.status, shop_trace, e.message)
            except MaintenanceError as error:
                self._send_json(appcore.attach_connection({"detail": str(error)}, request_account), 409)
                log.warning("%s %s -> 409%s %s", method, path, shop_trace, error)
            except DuplicateLoginError:
                # Direct task endpoints can propagate the protocol marker;
                # normalize it so the UI receives the disconnected state.
                detail = "[重复登录] 当前连接已断开"
                self._send_json(
                    appcore.attach_connection({"detail": detail}, request_account),
                    409,
                )
                log.warning("%s %s -> 409%s %s", method, path, shop_trace, detail)
            except KeyError as e:
                self._send_json({"detail": f"缺少参数 {e}"}, 400)
                log.warning("%s %s -> 400%s 缺少参数 %s", method, path, shop_trace, e)
            except Exception as e:
                network = network_error_message(e)
                self._send_json({"detail": network, "networkError": True} if network
                                else {"detail": f"服务器错误：{e}"}, 500)
                # 未预期异常：记完整 traceback 供排查
                log.exception("%s %s -> 500%s %s", method, path, shop_trace, e)
            return
        # 非 API：GET 静态资源
        if method == "GET":
            if self._serve_static(path):
                return
        self._send_json({"detail": "Not Found"}, 404)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")


def make_server(port: int = DEFAULT_PORT, host: str = DEFAULT_HOST, *, handler=Handler) -> ThreadingHTTPServer:
    redeem_codes.start_scheduler()
    update_service.start()
    resource_service.start()
    return LocalHTTPServer((host, port), handler)


def serve(port: int = DEFAULT_PORT, host: str = DEFAULT_HOST):
    srv = make_server(port, host)
    srv.serve_forever()


if __name__ == "__main__":
    print(f"LucimaTools server on http://{DEFAULT_HOST}:{DEFAULT_PORT}")
    serve()
