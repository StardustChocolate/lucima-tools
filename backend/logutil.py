"""开发者日志（落盘，供排查用户端异常）。

写到数据目录下的 logs/app.log（每份 20 MB，含当前文件共保留五份）。记录：启动信息、每个 API
请求的 method/path/状态、未预期异常的完整 traceback。用户遇到问题时把这个文件
发来分析即可。

数据目录：
- 桌面：exe 同级（ARK_DATA_DIR，desktop/run.py 设置）
- Android：app 私有目录 filesDir（android_entry.start 设置）
- iOS：应用私有的 Library/Application Support/LucimaTools（ios_entry.start 设置）
"""
from __future__ import annotations

import json
import logging
import platform as host_platform
import queue
import re
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import zipfile
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import httpx

try:
    from websockets.exceptions import ConnectionClosedError
except ImportError:  # 缺少房间战依赖时，其他任务仍然可以运行。
    ConnectionClosedError = None

from . import config

_LOG_DIR = Path(config._DATA_DIR) / "logs"
# The source test server can run beside a preview/desktop process. Keep its
# rotating file separate so Windows does not fail when another process holds
# the normal app.log during rollover. Packaged builds continue using app.log.
LOG_FILE = _LOG_DIR / ("app-test.log" if config.TEST_SERVER else "app.log")
LOG_MAX_BYTES = 20_000_000
LOG_BACKUPS = 4

REDACTED = "[REDACTED]"

# Credential/session fields are retained structurally but never with values.
_REDACT_KEYS = frozenset({
    "aid", "sessionid", "token", "accesstoken", "refreshtoken",
    "password", "password_b64", "authorization", "cookie", "set-cookie",
    "proxy-authorization",
})

# Failed responses may be plain text or incomplete JSON. Keep their diagnostic
# text while masking the same credential fields as structured responses.
_TEXT_CREDENTIAL = re.compile(
    r"(?<![\w-])(?P<prefix>[\"']?(?:"
    + "|".join(re.escape(key) for key in sorted(_REDACT_KEYS, key=lambda key: (-len(key), key)))
    + r")[\"']?\s*[:=]\s*)"
    + r"(?:\"(?:\\.|[^\"\\])*\"?|'(?:\\.|[^'\\])*'?|(?:Bearer|Basic)\s+[^\s,;&<>{}\[\]\"']+|[^\s,;&<>{}\[\]\"']+)",
    re.IGNORECASE,
)
_TEXT_CREDENTIAL_HEADER = re.compile(
    r"^([ \t]*(?:authorization|proxy-authorization|cookie|set-cookie)[ \t]*:[ \t]*)[^\r\n]*",
    re.IGNORECASE | re.MULTILINE,
)


def _redact_text(value: str) -> str:
    value = _TEXT_CREDENTIAL_HEADER.sub(lambda match: match[1] + REDACTED, value)
    return _TEXT_CREDENTIAL.sub(lambda match: match['prefix'] + REDACTED, value)


def redact(value: Any) -> Any:
    """Recursively redact credential/session fields before writing a trace."""
    if isinstance(value, dict):
        return {
            key: REDACTED if str(key).casefold() in _REDACT_KEYS else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    if isinstance(value, str):
        return _redact_text(value)
    return value


def format_payload(value: Any) -> str:
    """Serialize a redacted payload without truncating its contents."""
    safe = redact(value)
    if isinstance(safe, (dict, list, tuple)):
        return json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
    return str(safe)


def request_error_text(error: Exception) -> str:
    """保留请求错误原文，沿用协议日志的凭证脱敏规则。"""
    # 代理异常可能把用户名和密码带在 URL 中。
    return re.sub(r"(://)[^/\s?#@]+@", r"\1[REDACTED]@", format_payload(str(error)))


_NETWORK_ERRORS = (
    httpx.NetworkError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout,
    httpx.ProxyError, httpx.RemoteProtocolError, ConnectionError, socket.gaierror, ssl.SSLError,
)


def network_error_message(error: Exception, summary: str = "") -> str | None:
    """仅为连接或传输异常添加用户提示。HTTP 状态、连接池等待和游戏消息另行处理。"""
    # 未收到关闭帧才按断线提示，保留服务端主动关闭时给出的具体原因。
    lost_room = (ConnectionClosedError is not None and isinstance(error, ConnectionClosedError)
                 and error.rcvd is None)
    if not lost_room and not isinstance(error, _NETWORK_ERRORS):
        return None
    detail = request_error_text(error)
    if not detail.strip():
        detail = type(error).__name__
    return (f"{summary}，" if summary else "") + f"网络连接异常：{detail}"


def failure_message(summary: str, error: Exception) -> str:
    return network_error_message(error, summary) or f"{summary}：{error}"


class _ConsoleHandler(logging.Handler):
    """Mirror logs without letting a paused terminal block application threads."""

    def __init__(self, stream):
        super().__init__()
        self._stream = stream
        self._messages: queue.Queue[str | None] = queue.Queue(maxsize=256)
        threading.Thread(target=self._write_messages, name="console-log", daemon=True).start()

    def emit(self, record: logging.LogRecord) -> None:
        if self._closed:
            return
        try:
            self._messages.put_nowait(self.format(record))
        except queue.Full:
            # The rotating file handler already has the full log.
            pass

    def _write_messages(self) -> None:
        while not self._closed:
            message = self._messages.get()
            if message is None:
                return
            try:
                self._stream.write(message + '\n')
                self._stream.flush()
            except (OSError, ValueError):
                pass

    def close(self) -> None:
        super().close()
        try:
            self._messages.put_nowait(None)
        except queue.Full:
            pass


_configured = False
_file_handler = None


def setup() -> logging.Logger:
    """配置并返回根 logger（幂等）。"""
    global _configured, _file_handler
    logger = logging.getLogger("lucima")
    if _configured:
        return logger
    logger.setLevel(logging.INFO)
    try:
        _LOG_DIR.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(
            LOG_FILE, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
        )
        fh.setFormatter(logging.Formatter(
            "%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"
        ))
        logger.addHandler(fh)
        _file_handler = fh
    except Exception:
        pass  # 日志目录不可写时不影响主流程
    # 源码运行时也往 stderr 打一份（冻结后无控制台，写文件为主）
    if config.PLATFORM != "ios" and not getattr(sys, "frozen", False) and sys.stderr is not None:
        sh = _ConsoleHandler(sys.stderr) if config.TEST_SERVER else logging.StreamHandler(sys.stderr)
        sh.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
        logger.addHandler(sh)
    _configured = True
    logger.info("=" * 50)
    logger.info("LucimaTools 启动 platform=%s proxy_mode=%s log=%s",
                config.PLATFORM, config.PROXY_MODE, LOG_FILE)
    return logger


log = logging.getLogger("lucima")


def collect_ios_events() -> None:
    """Drain timestamped native events, including a just-completed background interval."""
    import _lucima_ios
    for line in _lucima_ios.sample().splitlines():
        log.info("[iOS] %s", line)


def _copy_retained_logs(output):
    paths = [Path(f"{LOG_FILE}.{index}") for index in range(LOG_BACKUPS, 0, -1)] + [LOG_FILE]
    has_content = False
    for path in paths:
        try:
            source = path.open("rb")
        except FileNotFoundError:
            continue
        with source:
            last = b""
            while chunk := source.read(256 * 1024):
                output.write(chunk)
                last = chunk[-1:]
            if last:
                has_content = True
                if last != b"\n":
                    output.write(b"\n")
    if not has_content:
        output.write("（暂无日志）\n".encode())


def developer_log_filename() -> str:
    return f"LucimaTools-developer-log-{datetime.now():%Y%m%d-%H%M%S}.zip"


def _platform_details() -> str:
    system = host_platform.system()
    release = host_platform.release()
    machine = host_platform.machine() or "unknown architecture"
    if system == "Windows":
        return f"Windows {release} ({host_platform.version()}; {machine})"
    return f"{system} {release} ({machine})"


def _game_data_version() -> str:
    try:
        from .resource_update import service as resource_service

        state = resource_service.status()
        version = str(state.get("version") or "").removeprefix("catalog_")
        return version or ("内置数据" if state.get("bundled") else "未知")
    except Exception:
        return "未知"


def developer_log_header() -> str:
    return (
        f"应用版本：{config.APP_VERSION}\n"
        f"平台：{_platform_details()}\n"
        f"游戏数据版本：{_game_data_version()}\n\n"
    )


def write_developer_log_archive(destination, entry_name, header):
    # Capture a consistent set while rollover is paused. Compression and writing
    # to the download directory then proceed independently of the log writer.
    with tempfile.TemporaryFile(dir=LOG_FILE.parent) as snapshot:
        handler = _file_handler
        if handler:
            handler.acquire()
        try:
            _copy_retained_logs(snapshot)
        finally:
            if handler:
                handler.release()
        snapshot.seek(0)
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            with archive.open(entry_name, "w") as member:
                member.write(header.encode("utf-8"))
                shutil.copyfileobj(snapshot, member, 256 * 1024)


def save_developer_logs() -> Path:
    if config.PLATFORM == "ios":
        try:
            collect_ios_events()
        except Exception:
            log.exception("读取 iOS 后台状态失败")
    directory = config.get_download_directory()
    directory.mkdir(parents=True, exist_ok=True)
    base = directory / developer_log_filename()
    target = base
    suffix = 1
    while True:
        try:
            stream = target.open("xb")
            break
        except FileExistsError:
            target = directory / f"{base.stem}-{suffix}{base.suffix}"
            suffix += 1
    try:
        with stream:
            write_developer_log_archive(stream, target.stem + ".txt", developer_log_header())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target
