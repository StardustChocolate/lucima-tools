"""Signed update checks and platform-specific update staging."""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import config
from .logutil import setup as _setup_log
from .update_endpoint import check_download_origin, load_manifest_url, manifest_origin
from .update_security import UpdateSignatureError, verify_manifest_envelope
from .update_delta import (
    ANDROID_FORMAT, WINDOWS_FORMAT, DeltaError, apply_android_from_stream, apply_windows,
    select_android_delta,
)


log = _setup_log()
MANIFEST_URL = load_manifest_url()
# Check for published updates about once per hour while the app is running.
CHECK_INTERVAL = 60 * 60
CHECK_JITTER = 15 * 60
RETRY_INTERVAL = 30 * 60
MAX_ARTIFACT_SIZE = 1024 * 1024 * 1024
MAX_EXTRACTED_SIZE = 2 * 1024 * 1024 * 1024
RELEASE_FORMATS = {"windows": "windows-portable-zip", "android": "android-apk", "ios": "ios-ipa"}
_VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def routine_check_delay():
    return CHECK_INTERVAL + random.uniform(-CHECK_JITTER, CHECK_JITTER)


class UpdateError(RuntimeError):
    pass


def _version_key(value: str) -> tuple[int, int, int, int, str]:
    match = _VERSION_RE.fullmatch(str(value or ""))
    if not match:
        raise UpdateError(f"无效的版本号：{value}")
    prerelease = match.group(4)
    return (
        int(match.group(1)), int(match.group(2)), int(match.group(3)),
        1 if prerelease is None else 0, prerelease or "",
    )


def _newer(left: str, right: str) -> bool:
    return _version_key(left) > _version_key(right)


def _http_client(read_timeout: float = 30.0) -> httpx.Client:
    proxy = config.get_proxy() or None
    origin = manifest_origin(MANIFEST_URL)

    def check_request(request: httpx.Request) -> None:
        # HTTPX runs the hook before each request, including redirect hops.
        if not str(request.url).startswith(origin + "/"):
            raise UpdateError("更新请求不能切换服务器")

    return httpx.Client(
        proxy=proxy,
        follow_redirects=True,
        event_hooks={"request": [check_request]},
        timeout=httpx.Timeout(15.0, connect=15.0, read=read_timeout, write=30.0),
    )


def _validate_artifact(value: object, platform: str, *, delta: bool = False) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise UpdateError(f"{platform} 更新信息格式无效")
    required = ("format", "fileName", "url", "size", "sha256")
    if any(key not in value for key in required):
        raise UpdateError(f"{platform} 更新信息不完整")
    filename = str(value["fileName"])
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", filename):
        raise UpdateError("更新文件名无效")
    parsed = urlparse(str(value["url"]))
    if parsed.scheme not in ("http", "https") or not parsed.hostname \
            or parsed.username or parsed.password:
        raise UpdateError("更新下载地址无效")
    try:
        size = int(value["size"])
    except (TypeError, ValueError) as exc:
        raise UpdateError("更新文件大小无效") from exc
    if size <= 0 or size > MAX_ARTIFACT_SIZE:
        raise UpdateError("更新文件大小超出允许范围")
    digest = str(value["sha256"]).lower()
    if not _SHA256_RE.fullmatch(digest):
        raise UpdateError("更新文件哈希无效")
    normalized = {
        "format": str(value["format"]),
        "fileName": filename,
        "url": str(value["url"]),
        "size": size,
        "sha256": digest,
    }
    if delta:
        _version_key(str(value.get("fromVersion") or ""))
        normalized["fromVersion"] = value["fromVersion"]
        if normalized["format"] not in {WINDOWS_FORMAT, ANDROID_FORMAT}:
            raise UpdateError("不支持的增量格式")
        if normalized["format"] == ANDROID_FORMAT:
            if type(value.get("baseSize")) is not int or not 0 < value["baseSize"] <= MAX_ARTIFACT_SIZE \
                    or not _SHA256_RE.fullmatch(str(value.get("baseSha256") or "")):
                raise UpdateError("增量基准信息无效")
            normalized.update(baseSize=value["baseSize"], baseSha256=value["baseSha256"])
    else:
        deltas = value.get("deltas", [])
        if platform.lower() == "ios" and (normalized["format"] != RELEASE_FORMATS["ios"]
                                           or not filename.endswith(".ipa") or deltas):
            raise UpdateError("iOS 只支持完整 IPA 安装包")
        if not isinstance(deltas, list) or len(deltas) > 8 or any(not isinstance(x, dict) for x in deltas):
            raise UpdateError("增量更新列表无效")
        normalized["deltas"] = [_validate_artifact(x, platform, delta=True) for x in deltas]
    return normalized


def _validate_resource_url(value: object, field: str) -> str:
    url = str(value or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname \
            or parsed.username or parsed.password:
        raise UpdateError(f"图鉴资源{field}地址无效")
    return url


def _validate_resource_path(value: object, field: str) -> str:
    path = str(value or "").strip()
    if not path or len(path) > 1000 or "\x00" in path:
        raise UpdateError(f"图鉴资源{field}路径无效")
    parsed = urlparse(path)
    if parsed.scheme and parsed.scheme not in ("http", "https"):
        raise UpdateError(f"图鉴资源{field}路径无效")
    return path


def _validate_resources(value: object) -> dict | None:
    """Validate the optional, independently versioned encyclopedia bundle."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise UpdateError("图鉴资源清单格式无效")
    normalized: dict[str, object] = {}
    for key in ("version", "dataVersion"):
        if value.get(key) is not None:
            text = str(value[key]).strip()
            if not text or len(text) > 120:
                raise UpdateError("图鉴资源版本无效")
            normalized[key] = text
    for key in ("baseUrl", "manifestUrl"):
        if value.get(key):
            normalized[key] = _validate_resource_url(value[key], key)
    for key in (
        "indexUrl", "detailBaseUrl", "staticPortraitBaseUrl", "dynamicBaseUrl",
        "spineRuntimeUrl", "spinePlayerUrl",
    ):
        if value.get(key):
            normalized[key] = _validate_resource_path(value[key], key)
    portraits = value.get("dynamicPortraits")
    if portraits is not None:
        if not isinstance(portraits, dict) or len(portraits) > 1000:
            raise UpdateError("图鉴动态立绘索引无效")
        normalized["dynamicPortraits"] = {
            str(key): _validate_resource_path(path, "dynamicPortrait")
            for key, path in portraits.items()
        }
    if not normalized:
        raise UpdateError("图鉴资源清单为空")
    return normalized


class UpdateService:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._check_lock = threading.Lock()
        self._install_lock = threading.Lock()
        self._wake = threading.Event()
        self._started = False
        self._etag = ""
        self._payload: dict | None = None
        self._checking = False
        self._installing = False
        self._progress_phase = "idle"
        self._progress_downloaded = 0
        self._progress_total = 0
        self._last_checked_at: int | None = None
        self._last_error = ""
        self._channel = config.get_update_channel()

    def _set_progress(
        self, phase: str, *, downloaded: int | None = None, total: int | None = None,
    ) -> None:
        with self._lock:
            self._progress_phase = phase
            if downloaded is not None:
                self._progress_downloaded = max(0, int(downloaded))
            if total is not None:
                self._progress_total = max(0, int(total))

    def start(self) -> None:
        # start.bat is the source-based local test server. It intentionally has
        # no published update manifest and must not start a noisy retry thread.
        # Packaged desktop/Android builds do not set ARK_TEST_SERVER.
        if config.TEST_SERVER:
            return
        with self._lock:
            if self._started:
                return
            self._started = True
        threading.Thread(target=self._run, name="update-check", daemon=True).start()

    def _run(self) -> None:
        delay = 0.0
        while True:
            if self._wake.wait(delay):
                self._wake.clear()
            ok = self.check_now()
            delay = routine_check_delay() if ok else RETRY_INTERVAL
            try:
                from .resource_update import service as resource_service
                resource_service.on_software_check(delay)
            except Exception:
                log.exception("未能唤醒游戏数据检查")

    def _validated_payload(self, payload: dict) -> dict:
        if payload.get("schema") != 1 or payload.get("channel") != self._channel:
            raise UpdateError("更新清单版本或通道无效")
        latest = str(payload.get("latestVersion") or "")
        minimum = str(payload.get("minSupportedVersion") or "")
        _version_key(latest)
        _version_key(minimum)
        if _newer(minimum, latest):
            raise UpdateError("最低支持版本不能高于最新版本")
        platforms = payload.get("platforms")
        if not isinstance(platforms, dict):
            raise UpdateError("更新平台信息缺失")
        normalized_platforms = {
            "windows": _validate_artifact(platforms.get("windows"), "Windows"),
            "android": _validate_artifact(platforms.get("android"), "Android"),
            "ios": _validate_artifact(platforms.get("ios"), "iOS"),
        }
        if MANIFEST_URL:
            try:
                check_download_origin(normalized_platforms, manifest_origin(MANIFEST_URL))
            except ValueError as exc:
                raise UpdateError(str(exc)) from exc
        notes = payload.get("notes") or []
        if not isinstance(notes, list) or any(not isinstance(note, str) for note in notes):
            raise UpdateError("更新说明格式无效")
        return {
            "schema": 1,
            "channel": self._channel,
            "development": bool(payload.get("development")),
            "latestVersion": latest,
            "minSupportedVersion": minimum,
            "publishedAt": str(payload.get("publishedAt") or ""),
            "notes": notes[:20],
            "platforms": normalized_platforms,
            "resources": _validate_resources(payload.get("resources")),
        }

    def check_now(self) -> bool:
        # Keep /api/update/check harmless and silent in local test mode too.
        # The frontend may still poll /api/update/status while testing.
        if config.TEST_SERVER:
            with self._lock:
                self._last_error = ""
            return True
        if not self._check_lock.acquire(blocking=False):
            return True
        with self._lock:
            self._checking = True
        try:
            if not MANIFEST_URL:
                raise UpdateError("更新服务未配置")
            headers = {"Accept": "application/json"}
            if self._etag and self._payload is not None:
                headers["If-None-Match"] = self._etag
            with _http_client() as client:
                response = client.get(self.manifest_url(), headers=headers)
            if response.status_code == 304 and self._payload is not None:
                with self._lock:
                    self._last_checked_at = int(time.time() * 1000)
                    self._last_error = ""
                return True
            response.raise_for_status()
            if len(response.content) > 256 * 1024:
                raise UpdateError("更新清单异常过大")
            payload = self._validated_payload(verify_manifest_envelope(response.content))
            with self._lock:
                self._payload = payload
                self._etag = response.headers.get("ETag", "")
                self._last_checked_at = int(time.time() * 1000)
                self._last_error = ""
            return True
        except (httpx.HTTPError, UpdateSignatureError, UpdateError) as exc:
            with self._lock:
                self._last_checked_at = int(time.time() * 1000)
                self._last_error = str(exc)
            log.warning("检查更新失败：%s", exc)
            return False
        except Exception as exc:
            with self._lock:
                self._last_checked_at = int(time.time() * 1000)
                self._last_error = "检查更新时发生未知错误"
            log.exception("检查更新异常：%s", exc)
            return False
        finally:
            with self._lock:
                self._checking = False
            self._check_lock.release()

    def request_check(self) -> dict:
        self.check_now()
        return self.status()

    def manifest_url(self) -> str:
        if not MANIFEST_URL or self._channel == "stable":
            return MANIFEST_URL
        return manifest_origin(MANIFEST_URL) + "/releases/preview.json"

    def set_channel(self, channel: str) -> dict:
        if channel not in {"stable", "preview"}:
            raise UpdateError("无效的更新通道")
        if not self._install_lock.acquire(blocking=False):
            raise UpdateError("更新处理中，无法切换通道")
        try:
            with self._check_lock, self._lock:
                config.set_update_channel(channel)
                self._channel = channel
                self._payload = None
                self._etag = ""
                self._last_error = ""
                self._last_checked_at = None
        finally:
            self._install_lock.release()
        return self.request_check()

    def status(self) -> dict:
        with self._lock:
            payload = dict(self._payload or {})
            checking = self._checking
            installing = self._installing
            progress_phase = self._progress_phase
            progress_downloaded = self._progress_downloaded
            progress_total = self._progress_total
            last_checked = self._last_checked_at
            last_error = self._last_error
        current = config.APP_VERSION
        latest = payload.get("latestVersion")
        minimum = payload.get("minSupportedVersion")
        available = bool(latest and _newer(latest, current))
        forced = bool(minimum and _newer(minimum, current))
        ignored_version = config.get_ignored_update_version()
        platform = config.PLATFORM
        artifact = (payload.get("platforms") or {}).get(platform)
        install_supported = platform == "android" or (platform == "windows" and bool(getattr(sys, "frozen", False)))
        return {
            "checked": self._payload is not None,
            # Source-based start.bat runs without a published update manifest.
            # The frontend uses this explicit marker to bypass the production
            # login gate in local test mode instead of guessing from an empty
            # update payload.
            "testServer": config.TEST_SERVER,
            "channel": self._channel,
            "checking": checking,
            "available": available,
            "forced": forced,
            "ignored": bool(available and not forced and ignored_version == latest),
            "installing": installing,
            "progress": {
                "phase": progress_phase,
                "downloadedBytes": progress_downloaded,
                "totalBytes": progress_total,
                "percent": round(progress_downloaded * 100 / progress_total, 1)
                if progress_total else 0,
            },
            "installSupported": install_supported,
            "manualDownload": platform == "ios",
            "currentVersion": current,
            "latestVersion": latest,
            "minSupportedVersion": minimum,
            "publishedAt": payload.get("publishedAt"),
            "notes": payload.get("notes") or [],
            "resources": payload.get("resources"),
            "platform": platform,
            "artifactAvailable": artifact is not None,
            "lastCheckedAt": last_checked,
            "lastError": last_error,
        }

    def ignore(self, version: str) -> dict:
        state = self.status()
        if state["forced"]:
            raise UpdateError("此版本为强制更新，不能忽略")
        if not state["available"] or version != state["latestVersion"]:
            raise UpdateError("该版本当前不可忽略")
        config.set_ignored_update_version(version)
        return self.status()

    def is_installing(self) -> bool:
        with self._lock:
            # iOS only exports the IPA. Do not pause unrelated requests while
            # downloading it. The install lock still prevents a second download.
            return self._installing and config.PLATFORM != "ios"

    def _download(self, artifact: dict, version: str) -> Path:
        update_dir = config.data_dir() / "updates" / "downloads"
        update_dir.mkdir(parents=True, exist_ok=True)
        final = update_dir / artifact["fileName"]
        temporary = update_dir / f".{artifact['fileName']}.{uuid.uuid4().hex}.part"
        digest = hashlib.sha256()
        written = 0
        self._set_progress("downloading", downloaded=0, total=artifact["size"])
        try:
            with _http_client(read_timeout=120.0) as client:
                with client.stream("GET", artifact["url"]) as response:
                    response.raise_for_status()
                    with temporary.open("wb") as stream:
                        for chunk in response.iter_bytes(1024 * 1024):
                            written += len(chunk)
                            if written > artifact["size"] or written > MAX_ARTIFACT_SIZE:
                                raise UpdateError("更新文件大小与清单不一致")
                            digest.update(chunk)
                            stream.write(chunk)
                            self._set_progress("downloading", downloaded=written)
            if written != artifact["size"]:
                raise UpdateError("更新文件未下载完整")
            self._set_progress("verifying", downloaded=written)
            if digest.hexdigest() != artifact["sha256"]:
                raise UpdateError("更新文件校验失败")
            os.replace(temporary, final)
            return final
        finally:
            temporary.unlink(missing_ok=True)

    def _extract_windows(self, archive_path: Path, version: str) -> Path:
        stage_root = config.data_dir() / "updates" / "staging" / f"{version}-{uuid.uuid4().hex}"
        stage_root.mkdir(parents=True, exist_ok=False)
        total = 0
        try:
            with zipfile.ZipFile(archive_path) as archive:
                for entry in archive.infolist():
                    name = entry.filename.replace("\\", "/")
                    parts = [part for part in name.split("/") if part]
                    if not parts or name.startswith("/") or ".." in parts:
                        raise UpdateError("Windows 更新包包含非法路径")
                    target = (stage_root / Path(*parts)).resolve()
                    try:
                        target.relative_to(stage_root.resolve())
                    except ValueError as exc:
                        raise UpdateError("Windows 更新包包含越界路径") from exc
                    total += entry.file_size
                    if total > MAX_EXTRACTED_SIZE:
                        raise UpdateError("Windows 更新包解压后异常过大")
                    if entry.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(entry) as source, target.open("wb") as destination:
                        shutil.copyfileobj(source, destination)
            actual = {entry.name for entry in stage_root.iterdir()}
            if actual != {"LucimaTools.exe", "_internal"} \
                    or not (stage_root / "LucimaTools.exe").is_file() \
                    or not (stage_root / "_internal").is_dir():
                raise UpdateError("Windows 更新包结构无效")
            return stage_root
        except Exception:
            shutil.rmtree(stage_root, ignore_errors=True)
            raise

    def _launch_windows_helper(self, stage_root: Path, version: str) -> None:
        if not getattr(sys, "frozen", False):
            raise UpdateError("源码调试模式不执行程序覆盖，请使用打包版本测试更新")
        app_root = Path(sys.executable).resolve().parent
        if config.data_dir().resolve() != app_root:
            raise UpdateError("当前数据目录与应用目录不一致，拒绝自动覆盖")
        updates = app_root / "updates"
        updates.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        helper = updates / f"apply-{version}-{token}.ps1"
        pending = updates / "pending-launch.json"
        pending.write_text(json.dumps({"token": token}), encoding="utf-8")
        helper.write_text(_WINDOWS_HELPER, encoding="utf-8-sig")
        command = [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(helper), "-AppRoot", str(app_root), "-StageRoot", str(stage_root),
            "-OldPid", str(os.getpid()), "-Token", token, "-Version", version,
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(command, close_fds=True, creationflags=creationflags)
        threading.Thread(target=self._exit_for_update, daemon=True).start()

    @staticmethod
    def _wait_for_account_safe_point(timeout: float = 5 * 60) -> None:
        """Wait until in-flight game operations have released every account lock."""
        from . import accounts

        deadline = time.monotonic() + timeout
        while any(account.lock.locked() for account in accounts.all_accounts()):
            if time.monotonic() >= deadline:
                raise UpdateError("等待当前任务结束超时，请稍后重试更新")
            time.sleep(0.2)

    @staticmethod
    def _exit_for_update() -> None:
        time.sleep(1.0)
        os._exit(0)

    def install(self) -> dict:
        if not self._install_lock.acquire(blocking=False):
            raise UpdateError("更新正在处理中")
        keep_locked_until_exit = False
        prepared_stage = None
        with self._lock:
            self._installing = True
            self._progress_phase = "preparing"
            self._progress_downloaded = 0
            self._progress_total = 0
        try:
            with self._lock:
                state = self.status()
                artifact = ((self._payload or {}).get("platforms") or {}).get(state["platform"])
            if not state["available"]:
                raise UpdateError("当前没有可安装的更新")
            if not state["installSupported"] and not state["manualDownload"]:
                raise UpdateError("当前运行方式不支持自动覆盖更新")
            platform = state["platform"]
            if artifact is None:
                raise UpdateError("服务器尚未提供当前平台的安装包")
            if artifact["format"] != RELEASE_FORMATS.get(platform):
                raise UpdateError("当前平台的更新包格式不受支持")
            version = str(state["latestVersion"])
            if platform == "ios":
                # The user signs a complete, verified IPA outside this app.
                # Keep the current process and all running accounts alive.
                package = self._download(artifact, version)
                directory = config.default_download_directory()
                directory.mkdir(parents=True, exist_ok=True)
                destination = directory / package.name
                if destination.exists():
                    destination = directory / f"{package.stem}-{uuid.uuid4().hex[:8]}.ipa"
                package.replace(destination)
                return {"ok": True, "platform": "ios", "version": version, "fileName": destination.name}
            prepared, is_stage = self._prepare_update(artifact, version, platform)
            if is_stage:
                prepared_stage = prepared
            self._set_progress("waiting")
            self._wait_for_account_safe_point()
            if platform == "android":
                self._set_progress("ready")
                return {
                    "ok": True,
                    "platform": "android",
                    "version": version,
                    "installerPath": str(prepared.resolve()),
                }
            self._set_progress("preparing-install")
            stage_root = prepared if is_stage else self._extract_windows(prepared, version)
            prepared_stage = stage_root
            self._set_progress("restarting")
            self._launch_windows_helper(stage_root, version)
            # Keep requests blocked during the short hand-off to the helper.
            keep_locked_until_exit = True
            return {"ok": True, "platform": "windows", "version": version, "restarting": True}
        finally:
            if not keep_locked_until_exit:
                if prepared_stage is not None:
                    shutil.rmtree(prepared_stage, ignore_errors=True)
                with self._lock:
                    self._installing = False
                    self._progress_phase = "idle"
                self._install_lock.release()

    def _prepare_update(self, artifact: dict, version: str, platform: str) -> tuple[Path, bool]:
        kind = ANDROID_FORMAT if platform == "android" else WINDOWS_FORMAT
        options = [x for x in artifact.get("deltas", []) if x["fromVersion"] == config.APP_VERSION
                   and x["format"] == kind and x["size"] < artifact["size"]]
        if options:
            options.sort(key=lambda x: x["size"])
            patch = None
            output = None
            try:
                if platform == "android":
                    self._set_progress("checking-base", downloaded=0, total=0)
                    apk_path = os.environ.get("ARK_ANDROID_APK_PATH")
                    if not apk_path:
                        raise DeltaError("无法获取已安装的 APK 路径")
                    # Keep the verified file open so a path replacement during the
                    # download cannot switch the baseline or force a second hash.
                    with Path(apk_path).open("rb") as base:
                        delta = select_android_delta(base, options)
                        patch = self._download(delta, version)
                        self._set_progress("applying-delta", downloaded=0, total=0)
                        output = patch.parent / f".{uuid.uuid4().hex}.apk.part"
                        apply_android_from_stream(patch, base, output, artifact, delta)
                    final = patch.parent / artifact["fileName"]
                    os.replace(output, final)
                    return final, False
                patch = self._download(options[0], version)
                self._set_progress("applying-delta", downloaded=0, total=0)
                output = config.data_dir() / "updates" / "staging" / f"{version}-{uuid.uuid4().hex}"
                apply_windows(patch, Path(sys.executable).resolve().parent, output, version)
                return output, True
            except (DeltaError, UpdateError, OSError, ValueError, KeyError, TypeError,
                    zipfile.BadZipFile, RuntimeError, httpx.HTTPError) as exc:
                if output is not None:
                    if output.is_dir():
                        shutil.rmtree(output, ignore_errors=True)
                    else:
                        output.unlink(missing_ok=True)
                log.warning("增量更新不可用，改用完整包：%s", exc)
            finally:
                if patch is not None:
                    patch.unlink(missing_ok=True)
        return self._download(artifact, version), False


_WINDOWS_HELPER = r'''param(
  [Parameter(Mandatory=$true)][string]$AppRoot,
  [Parameter(Mandatory=$true)][string]$StageRoot,
  [Parameter(Mandatory=$true)][int]$OldPid,
  [Parameter(Mandatory=$true)][string]$Token,
  [Parameter(Mandatory=$true)][string]$Version
)
$ErrorActionPreference = "Stop"
$updates = Join-Path $AppRoot "updates"
$rollback = Join-Path $updates ("rollback-" + $Version + "-" + $Token)
$success = Join-Path $updates ("launch-success-" + $Token + ".flag")
$pending = Join-Path $updates "pending-launch.json"
$helperLog = Join-Path $updates ("update-helper-" + $Token + ".log")
$newProcess = $null
$oldExeMoved = $false
$oldInternalMoved = $false
$newExeMoved = $false
$newInternalMoved = $false

function Write-UpdateLog([string]$Message) {
  Add-Content -LiteralPath $helperLog -Value ((Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff") + " " + $Message) -Encoding UTF8
}

Write-UpdateLog ("helper started; old pid=" + $OldPid)
for ($i = 0; $i -lt 240; $i++) {
  if (-not (Get-Process -Id $OldPid -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 500
}
if (Get-Process -Id $OldPid -ErrorAction SilentlyContinue) {
  Write-UpdateLog "old process did not exit"
  exit 20
}

try {
  New-Item -ItemType Directory -Path $rollback -Force | Out-Null
  Write-UpdateLog "moving old executable"
  Move-Item -LiteralPath (Join-Path $AppRoot "LucimaTools.exe") -Destination (Join-Path $rollback "LucimaTools.exe")
  $oldExeMoved = $true
  Write-UpdateLog "moving old internal directory"
  Move-Item -LiteralPath (Join-Path $AppRoot "_internal") -Destination (Join-Path $rollback "_internal")
  $oldInternalMoved = $true
  Write-UpdateLog "installing new executable"
  Move-Item -LiteralPath (Join-Path $StageRoot "LucimaTools.exe") -Destination (Join-Path $AppRoot "LucimaTools.exe")
  $newExeMoved = $true
  Write-UpdateLog "installing new internal directory"
  $internalSource = Join-Path $StageRoot "_internal"
  $internalTarget = Join-Path $AppRoot "_internal"
  if (Test-Path -LiteralPath $internalTarget) { throw "New internal target already exists" }
  New-Item -ItemType Directory -Path $internalTarget | Out-Null
  $newInternalMoved = $true
  & robocopy.exe $internalSource $internalTarget /E /COPY:DAT /DCOPY:DAT /R:8 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
  $robocopyExit = $LASTEXITCODE
  if ($robocopyExit -gt 7) { throw ("Copying new internal directory failed with robocopy exit " + $robocopyExit) }
  Write-UpdateLog ("new internal directory copied; robocopy exit=" + $robocopyExit)
  Write-UpdateLog "starting updated application"
  $newProcess = Start-Process -FilePath (Join-Path $AppRoot "LucimaTools.exe") -WorkingDirectory $AppRoot -PassThru
  for ($i = 0; $i -lt 120; $i++) {
    if (Test-Path -LiteralPath $success) { break }
    if ($newProcess.HasExited) { throw "Updated application exited during startup" }
    Start-Sleep -Milliseconds 500
    $newProcess.Refresh()
  }
  if (-not (Test-Path -LiteralPath $success)) { throw "Updated application did not report startup success" }
  Write-UpdateLog "updated application reported startup success"
  Remove-Item -LiteralPath $rollback -Recurse -Force
  Remove-Item -LiteralPath $StageRoot -Recurse -Force -ErrorAction SilentlyContinue
  Remove-Item -LiteralPath $success -Force -ErrorAction SilentlyContinue
  Remove-Item -LiteralPath $pending -Force -ErrorAction SilentlyContinue
} catch {
  Write-UpdateLog ("update failed: " + $_.Exception.Message)
  if ($newProcess -and -not $newProcess.HasExited) { Stop-Process -Id $newProcess.Id -Force -ErrorAction SilentlyContinue }
  if ($newExeMoved) {
    Remove-Item -LiteralPath (Join-Path $AppRoot "LucimaTools.exe") -Force -ErrorAction SilentlyContinue
  }
  if ($newInternalMoved) {
    Remove-Item -LiteralPath (Join-Path $AppRoot "_internal") -Recurse -Force -ErrorAction SilentlyContinue
  }
  if ($oldExeMoved -and (Test-Path -LiteralPath (Join-Path $rollback "LucimaTools.exe"))) {
    Move-Item -LiteralPath (Join-Path $rollback "LucimaTools.exe") -Destination $AppRoot
  }
  if ($oldInternalMoved -and (Test-Path -LiteralPath (Join-Path $rollback "_internal"))) {
    Move-Item -LiteralPath (Join-Path $rollback "_internal") -Destination $AppRoot
  }
  Remove-Item -LiteralPath $pending -Force -ErrorAction SilentlyContinue
  Remove-Item -LiteralPath $rollback -Recurse -Force -ErrorAction SilentlyContinue
  Write-UpdateLog "rollback completed; restarting previous version"
  Start-Process -FilePath (Join-Path $AppRoot "LucimaTools.exe") -WorkingDirectory $AppRoot
  exit 30
}
'''


service = UpdateService()


def mark_launch_success() -> None:
    """Let the detached Windows helper know the new bundle started correctly."""
    if not getattr(sys, "frozen", False):
        return
    updates = config.data_dir() / "updates"
    pending = updates / "pending-launch.json"
    try:
        data = json.loads(pending.read_text(encoding="utf-8"))
        token = str(data.get("token") or "")
        if token and re.fullmatch(r"[0-9a-f]{32}", token):
            (updates / f"launch-success-{token}.flag").write_text("ok", encoding="ascii")
    except Exception:
        return
