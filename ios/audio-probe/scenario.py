"""On-device checks. Only the fixed Apple connectivity page leaves loopback."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import queue
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


URL = "https://www.apple.com/library/test/success.html"
CHANNELS = ("http", "ws", "https")
COOLDOWN = 3601
GRACE = 15


def schedule(seconds):
    """One early sample, five-minute checks and one near the end."""
    return sorted({15, seconds - 30, *(COOLDOWN if t == 3600 else t
                                      for t in range(300, seconds - 30, 300))})


def error_name(exc):
    # Do not put filesystem paths, device identifiers or URLs in the report.
    detail = type(exc).__name__
    if isinstance(exc, ImportError) and exc.name:
        detail += " " + exc.name
    if getattr(exc, "response", None) is not None:
        detail += " " + str(exc.response.status_code)
    if isinstance(exc, CheckFailed):
        detail = str(exc)
    return detail


class CheckFailed(Exception):
    pass


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/ping":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", "4")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(b"pong")

    def log_message(self, *_):
        pass


@contextmanager
def http_server():
    # Use only a loopback address. No file serving, accounts or real task routes.
    with ThreadingHTTPServer(("127.0.0.1", 0), _Handler) as server:
        worker = threading.Thread(target=server.serve_forever, args=(.2,), daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join(timeout=1)


async def websocket_roundtrip():
    # Match the legacy asyncio client used by backend/abyss_battle.py.
    from websockets.legacy.client import connect
    from websockets.legacy.server import serve

    async def respond(ws):
        if await asyncio.wait_for(ws.recv(), timeout=2) == "ping":
            await ws.send("pong")

    async with serve(respond, "127.0.0.1", 0, close_timeout=.5,
                     open_timeout=2, max_size=32) as server:
        port = server.sockets[0].getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}", open_timeout=2, close_timeout=.5) as ws:
            await ws.send("ping")
            if await asyncio.wait_for(ws.recv(), timeout=2) != "pong":
                raise CheckFailed("WebSocket 响应不符")


def check(channel, port):
    import httpx
    if channel == "ws":
        asyncio.run(websocket_roundtrip())
        return
    if channel == "http":
        response = httpx.get(f"http://127.0.0.1:{port}/ping", trust_env=False, timeout=3)
        response.raise_for_status()
        if response.content != b"pong":
            raise CheckFailed("本机响应不符")
        return
    # Fresh TLS connection each time. No account, cookies, uploads or redirects.
    with httpx.stream("GET", URL, trust_env=False, follow_redirects=False, timeout=6,
                      headers={"Cache-Control": "no-cache"}) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes(1024):
            body.extend(chunk)
            if len(body) > 1024:
                break
        if len(body) > 1024 or b"<body>success</body>" not in body.lower():
            raise CheckFailed("连通性页面不符")


def packet(kind, **payload):
    return json.dumps(dict(kind=kind, **payload), ensure_ascii=False, separators=(",", ":"))


def wait_until(clock, stop, target):
    """Wait on a real Python Event, not a UI timer. Never replay missed slots."""
    while not stop.is_set():
        now, _, segment, cancelled = clock(False)
        if cancelled:
            return None
        if now >= target:
            return now, segment
        stop.wait(target - now)
    return None


def due_job(clock, stop, events, start, duration):
    due = start + COOLDOWN
    actual = wait_until(clock, stop, due)
    if actual and actual[0] < start + duration:
        events.put(("due", dict(delay=round(actual[0] - due, 2), background=bool(actual[1]))))


def network_job(clock, stop, events, port, start, duration):
    for offset in schedule(duration):
        target = start + offset
        actual = wait_until(clock, stop, target)
        if not actual or actual[0] >= start + duration:
            return
        if actual[0] - target > GRACE:
            continue
        for channel in CHANNELS:
            before, _, segment, cancelled = clock(False)
            if cancelled or stop.is_set() or before >= start + duration:
                return
            if before - target > GRACE:
                break
            error = ""
            try:
                check(channel, port)
            except Exception as exc:
                error = error_name(exc)
            after, _, end_segment, cancelled = clock(False)
            if cancelled or stop.is_set() or after >= start + duration:
                return
            events.put((channel, (offset, bool(segment and segment == end_segment),
                                  round((after - before) * 1000), error)))


def collect(results, events):
    changed = False
    while True:
        try:
            key, value = events.get_nowait()
        except queue.Empty:
            return changed
        changed = True
        if key == "due":
            results[key] = value
            continue
        offset, background, ms, error = value
        row = results[key]
        row["attempts"] += 1
        if not error:
            row["ok"] += 1
            row["bg"] += int(background)
        else:
            row["lastError"] = f"{offset}s {error}"
        row["maxMs"] = max(ms, row["maxMs"])
        row["last"] = offset


def report(clock, duration):
    """Yield JSON to the native UI. The native continuous clock includes sleep.

    clock(tick) returns (now, start or 0, background segment or 0, cancelled).
    Only the independent Python timing loop records ticks.
    """
    stage = "Python"
    stop = threading.Event()
    try:
        threading.stack_size(2 * 1024 * 1024)
        import httpx
        import websockets
        versions = f"Python {sys.version.split()[0]} · httpx {httpx.__version__} · websockets {websockets.__version__}"
        with http_server() as port:
            for channel in CHANNELS:
                stage = channel.upper()
                yield packet("checking", stage=stage)
                if clock(False)[3]:
                    return
                try:
                    check(channel, port)
                except Exception:
                    # The first request may coincide with iOS network permission.
                    if channel != "https" or clock(False)[3]:
                        raise
                    time.sleep(1)
                    if clock(False)[3]:
                        return
                    check(channel, port)
            results = {k: dict(attempts=0, ok=0, bg=0, maxMs=0, last=0, lastError="")
                       for k in CHANNELS}
            results.update(versions=versions, planned=schedule(duration))
            yield packet("prepared", port=port, results=results)
            while True:
                now, start, _, cancelled = clock(False)
                if cancelled:
                    return
                if start:
                    break
                time.sleep(.04)
            stage = "Python"
            events = queue.SimpleQueue()
            jobs = [(network_job, (port, start, duration))]
            if duration > COOLDOWN:
                jobs.append((due_job, (start, duration)))
            for fn, args in jobs:
                threading.Thread(target=fn, args=(clock, stop, events, *args), daemon=True).start()
            target = start + 1
            while target < start + duration:
                if not wait_until(clock, stop, target):
                    return
                now, _, _, cancelled = clock(True)
                if cancelled or now >= start + duration:
                    return
                if collect(results, events):
                    yield packet("sample", results=results)
                target = start + int(now - start) + 1
    except Exception as exc:
        yield packet("error", stage=stage, error=error_name(exc))
    finally:
        stop.set()
