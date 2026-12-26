"""Entry point for the embedded, on-device LucimaTools server."""
from __future__ import annotations

import hmac
import os
from pathlib import Path
import secrets
import threading
import time


def _webview_handler(base, launch_key):
    # A non-persistent WKWebView receives the first response via a private
    # native request. Other browser tabs and apps must not access the API.
    session = secrets.token_hex(32)

    class WebViewHandler(base):
        def _dispatch(self, method):
            host = f"127.0.0.1:{self.server.server_port}"
            origin = self.headers.get("Origin")
            if self.headers.get("Host") != host or origin not in (None, "http://" + host):
                self.send_error(403)
                return
            header = self.headers.get("X-Lucima-Launch", "")
            self._bootstrap = (method == "GET" and self.path == "/" and header.isascii()
                               and hmac.compare_digest(header, launch_key))
            if not self._bootstrap:
                cookies = self.headers.get("Cookie", "").split(";")
                if not any(c.isascii() and hmac.compare_digest(c.strip(), "lucima=" + session)
                           for c in cookies):
                    self.send_error(403)
                    return
            if method == "POST" and self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            super()._dispatch(method)

        def end_headers(self):
            if getattr(self, "_bootstrap", False):
                self.send_header("Set-Cookie", f"lucima={session}; Path=/; HttpOnly; SameSite=Strict")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            super().end_headers()

    return WebViewHandler


def _diagnostics():
    from backend.logutil import collect_ios_events, log

    while True:
        # The native side only queues transitions and periodic summaries.
        # The regular Python file handler owns rotation and developer exports.
        try:
            collect_ios_events()
        except Exception:
            log.exception("读取 iOS 后台状态失败")
            time.sleep(30)
        else:
            time.sleep(1)


def start(home: str, launch_key: str, debug: int) -> int:
    # Set every path before importing the backend. Only explicit user exports
    # go into Documents, which the iOS Files app can display.
    root = Path(home)
    data = root / "Library" / "Application Support" / "LucimaTools"
    documents = root / "Documents"
    data.mkdir(parents=True, exist_ok=True)
    documents.mkdir(parents=True, exist_ok=True)
    os.environ.update(ARK_PLATFORM="ios", ARK_DATA_DIR=str(data),
                      ARK_ASSET_ROOT=str(Path(__file__).resolve().parent),
                      ARK_IOS_DOCUMENTS=str(documents), ARK_TEST_SERVER="1" if debug else "0")
    threading.stack_size(2 * 1024 * 1024)
    from backend import server

    handler = _webview_handler(server.Handler, launch_key)
    http = server.make_server(port=0, host="127.0.0.1", handler=handler)
    threading.Thread(target=http.serve_forever, name="ios-http", daemon=True).start()
    threading.Thread(target=_diagnostics, name="ios-diagnostics", daemon=True).start()
    return http.server_port
