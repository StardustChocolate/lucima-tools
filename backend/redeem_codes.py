"""Shared hourly OpenRubi API cache; game redemption records stay per account."""
from __future__ import annotations

import threading
import time
from datetime import date, datetime, timezone

import httpx

from . import config
from .logutil import log
from .redeem_code_endpoint import api_url
from .redeem_code_parser import GAME_TZ, SOURCE_URL, _CODE_RE, _EXCLUDED_CODES, parse_codes as parse_codes

REFRESH_SECONDS = 60 * 60
API_URL = api_url()


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


# Manual and scheduled refreshes share one request. Login and status readers
# only need the last published snapshot, even while a request is in flight.
_refresh_lock = threading.Lock()
_lock = threading.Lock()


def _restore_schedule(cache: dict, endpoint: str, now: float) -> float:
    # Old webpage caches migrate immediately; a restart preserves API cadence.
    if (cache.get("fetchMode") != "api" or cache.get("apiUrl") != endpoint
            or cache.get("refreshIntervalSeconds") != REFRESH_SECONDS):
        return 0.0
    try:
        saved = datetime.fromisoformat(str(cache["nextRefreshAt"]))
        if saved.tzinfo is None:
            return 0.0
        return min(saved.timestamp(), now + REFRESH_SECONDS)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return 0.0


_scheduler_lock = threading.Lock()
_scheduler_started = False
_scheduler_stop = threading.Event()


def _refresh_loop() -> None:
    while not _scheduler_stop.is_set():
        if next_refresh_delay() <= 0:
            refresh_if_due()
        # Recheck the clock on resume. A concurrent sync must not cause a busy loop.
        _scheduler_stop.wait(min(300.0, max(1.0, next_refresh_delay())))


def start_scheduler() -> None:
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True
        threading.Thread(target=_refresh_loop, name="redeem-code-refresh", daemon=True).start()


def _state_locked() -> dict:
    # A login can reuse yesterday's cache even if the network is unavailable.
    today = datetime.fromtimestamp(time.time(), GAME_TZ).date().isoformat()
    rows = [{key: row[key] for key in ("code", "validUntil", "source") if key in row}
            for row in _cache.get("codes") or []
            if row["code"] not in _EXCLUDED_CODES and (not row.get("validUntil") or row["validUntil"] >= today)]
    return {
        "source": API_URL,
        "sourceUrl": SOURCE_URL,
        "sourceError": _cache.get("sourceError"),
        "lastSynced": _cache.get("fetchedAt"),
        "lastUpdated": _cache.get("scrapedAt"),
        "nextRefreshAt": _iso(_next_refresh_at),
        "refreshError": _cache.get("refreshError"),
        "codes": rows,
        "revision": _revision,
        "syncRevision": _sync_revision,
    }


def normalize_record(record: dict | None) -> dict:
    normalized = dict(record or {})
    status = normalized.get("status")
    if status in {"redeemed", "already_redeemed"}:
        normalized["status"] = "redeemed"
        normalized.pop("message", None)
        normalized.pop("errorReason", None)
    elif status == "expired":
        normalized["status"] = "expired"
    elif status == "invalid" or normalized.get("errorReason") == "invalid":
        normalized["status"] = "invalid"
        normalized["errorReason"] = "invalid"
    else:
        normalized["status"] = "pending"
        if status == "failed":
            normalized.setdefault("errorReason", "transient")
    return normalized


def get_state(records: dict | None = None) -> dict:
    with _lock:
        state = _state_locked()
    for entry in state["codes"]:
        record = normalize_record((records or {}).get(entry["code"]))
        entry.update({key: record[key] for key in ("status", "detail", "message") if key in record})
    return state


def revision() -> int:
    with _lock:
        return _revision


def sync_revision() -> int:
    """Also changes on errors and on successful syncs with an unchanged code list."""
    with _lock:
        return _sync_revision


def next_refresh_delay() -> float:
    with _lock:
        return max(0.0, _next_refresh_at - time.time())


def _timestamp(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("兑换码 API 的更新时间格式错误")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("兑换码 API 的更新时间缺少时区")
    return parsed.astimezone(timezone.utc).isoformat()


def _parse_rows(rows: object, *, legacy: bool = False) -> list[dict]:
    if not isinstance(rows, list) or len(rows) > 500:
        raise ValueError("兑换码 API 的兑换码表无效")
    codes = {}
    for entry in rows:
        if not isinstance(entry, dict):
            raise ValueError("兑换码 API 含无效条目")
        code = entry.get("code")
        if not isinstance(code, str) or len(code) > 128 or not _CODE_RE.fullmatch(code):
            raise ValueError("兑换码 API 含无效兑换码")
        if not legacy and "validUntil" not in entry:
            raise ValueError("兑换码 API 缺少有效期字段")
        expiry = entry.get("validUntil")
        if expiry is not None and (not isinstance(expiry, str) or date.fromisoformat(expiry).isoformat() != expiry):
            raise ValueError("兑换码 API 的有效期格式错误")
        if code not in _EXCLUDED_CODES:
            codes[code] = {"code": code, "validUntil": expiry, "source": "ucngame"}
    return list(codes.values())


def _load_cache() -> dict:
    cache = config.load_redeem_codes()
    try:
        cache["codes"] = _parse_rows(cache.get("codes", []), legacy=True)
    except ValueError:
        # A damaged local file must never prevent account login or delay repair.
        return {}
    return cache


_cache = _load_cache()
_revision = 1 if _cache.get("codes") else 0
_sync_revision = 0
_next_refresh_at = _restore_schedule(_cache, API_URL, time.time())


def _validate_api(payload: object) -> dict:
    if (not isinstance(payload, dict) or type(payload.get("schemaVersion")) is not int
            or payload["schemaVersion"] != 1):
        raise ValueError("兑换码 API 的数据版本无效")
    updated = _timestamp(payload.get("updatedAt"))
    codes = _parse_rows(payload.get("codes"))
    error = payload.get("refreshError")
    if error is not None and not isinstance(error, str):
        raise ValueError("兑换码 API 的更新状态无效")
    return {"codes": codes, "scrapedAt": updated, "sourceError": error}


def _fetch() -> dict:
    proxy = config.get_proxy()
    with httpx.Client(proxy=proxy or None, timeout=httpx.Timeout(10.0, connect=5.0)) as client:
        response = client.get(API_URL, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
        response.raise_for_status()
        return response.json()


def _wake_accounts() -> None:
    from . import accounts
    for account in accounts.all_accounts():
        if account.toggles.get("redeem_code"):
            account._wake.set()


def _sync_error(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"兑换码服务暂不可用（HTTP {error.response.status_code}）"
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return "连接兑换码服务超时"
    if isinstance(error, (httpx.RequestError, OSError)):
        return "无法连接兑换码服务"
    return "兑换码服务返回的数据无效"


def refresh_if_due(now: float | None = None, *, force: bool = False) -> dict:
    """Manual refreshes bypass the timer and join any sync already in progress."""
    global _cache, _next_refresh_at, _revision, _sync_revision
    if not _refresh_lock.acquire(blocking=False):
        if force:
            # Wait for the existing request without holding the snapshot lock.
            with _refresh_lock, _lock:
                return _state_locked()
        with _lock:
            return _state_locked()
    try:
        with _lock:
            if not force and (time.time() if now is None else now) < _next_refresh_at:
                return _state_locked()
            previous = _cache

        try:
            result = _validate_api(_fetch())
        except Exception as error:
            # Never replace the last good table with a transport error, an HTML
            # error page or a malformed snapshot. The next attempt is shared too.
            log.warning("兑换码同步失败，保留本地缓存：%s (%s)", _sync_error(error), type(error).__name__)
            failures = previous.get("failures")
            updated = {**previous, "refreshError": _sync_error(error),
                       "failures": (failures if isinstance(failures, int) else 0) + 1}
        else:
            completed = time.time() if now is None else now
            today = datetime.fromtimestamp(completed, GAME_TZ).date().isoformat()
            updated = {**result, "refreshError": None, "failures": 0, "fetchedAt": _iso(completed),
                       "codes": [row for row in result["codes"]
                                 if not row["validUntil"] or row["validUntil"] >= today]}
        finished = time.time() if now is None else now
        # An extra manual check must not postpone an upcoming hourly refresh.
        next_at = _next_refresh_at if force and _next_refresh_at > finished else finished + REFRESH_SECONDS
        updated.update(apiUrl=API_URL, fetchMode="api", sourceUrl=SOURCE_URL,
                       refreshIntervalSeconds=REFRESH_SECONDS, nextRefreshAt=_iso(next_at))
        changed = updated.get("codes", []) != previous.get("codes", [])
        with _lock:
            _cache = updated
            _next_refresh_at = next_at
            _sync_revision += 1
            if changed:
                _revision += 1
            state = _state_locked()
        if changed:
            _wake_accounts()
        try:
            config.save_redeem_codes(updated)
        except Exception:
            log.exception("兑换码缓存写入失败，本次同步结果仍在内存中")
        return state
    finally:
        _refresh_lock.release()
