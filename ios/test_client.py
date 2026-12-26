"""Exercise the actual IPA's Python app and UI offline. No real accounts or external services."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import plistlib
import secrets
import subprocess
import sys
import tempfile
import zipfile

from .client_package import APP, PREFIX

ROOT = Path(__file__).resolve().parents[1]

# Let the packaged entry point set up the environment and import the backend.
# Suppress the three external schedulers and serve a local signed manifest for
# a release build, without bypassing the release client's update checks.
SERVER = """
import os, sys, types, threading, json
from pathlib import Path
root = Path(sys.argv[1])
debug = int(sys.argv[2])
sys.path.extend([str(root / "app_packages"), str(root / "app")])
for name in list(os.environ):
    if name.startswith(("ARK_", "LUCIMA_")):
        del os.environ[name]
import ios_entry
key = sys.stdin.readline().strip()
home = root / "sandbox"
data = home / "Library" / "Application Support" / "LucimaTools"
def local_only(event, args):
    if event == "socket.connect" and args[1][0] != "127.0.0.1":
        raise RuntimeError("External network in offline test")
sys.addaudithook(local_only)
samples = iter(["测试音频启动", "后台运行 ticks/maxGap native=5/1.01s"])
sys.modules["_lucima_ios"] = types.SimpleNamespace(sample=lambda: next(samples, ""))
original = threading.Thread.start
def offline_start(thread):
    if thread.name not in {"game-data-update", "redeem-code-refresh", "update-check"}:
        return original(thread)
threading.Thread.start = offline_start
port = ios_entry.start(str(home), key, debug)
threading.Thread.start = original
from backend import server, config, runtime_data, updater
assert config.data_dir() == data and config.PLATFORM == "ios"
assert config.TEST_SERVER == bool(debug)
assert bool(updater.MANIFEST_URL) != bool(debug)
assert Path(server.__file__).is_relative_to(root)
assert Path(server.redeem_codes.httpx.__file__).is_relative_to(root)
if not debug:
    import httpx
    stable = Path(sys.argv[3]).read_bytes()
    def manifest(request):
        assert str(request.url) == updater.MANIFEST_URL
        return httpx.Response(200, content=stable)
    updater._http_client = lambda: httpx.Client(transport=httpx.MockTransport(manifest))
for name in sorted(runtime_data.DATA_FILES):
    assert runtime_data.read_json(name), name
print(json.dumps({"port":port,"version":config.APP_VERSION}), flush=True)
sys.stdin.readline()
"""


@contextmanager
def extracted(ipa: Path, interpreter: Path, manifest: Path):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with zipfile.ZipFile(ipa) as archive:
            debug = plistlib.loads(archive.read(PREFIX + "Info.plist"))["LucimaDebug"]
            for name in archive.namelist():
                rel = name.removeprefix(PREFIX)
                if rel.startswith(("app/", "app_packages/")):
                    path = root / rel
                    assert path.resolve().is_relative_to(root.resolve())
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(archive.read(name))
        key = secrets.token_hex(16)
        process = subprocess.Popen([str(interpreter), "-I", "-S", "-B", "-X", "utf8", "-c", SERVER,
                                    str(root), str(int(debug)), str(manifest.resolve())],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   cwd=root, encoding="utf8", errors="replace")
        try:
            process.stdin.write(key + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
            if not line:
                raise RuntimeError(process.stderr.read())
            data = json.loads(line)
            yield root, data["port"], key, data["version"]
        finally:
            try:
                process.communicate("\n" if process.poll() is None else None, timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()


def request(port, path, *, headers=None, body=None, expected=200):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET" if body is None else "POST", path, body, headers or {})
        response = conn.getresponse()
        data = response.read()
        assert response.status == expected, (response.status, path, data[:150])
        return response, data
    finally:
        conn.close()


def check_app(ipa, interpreter, output, manifest):
    from playwright.sync_api import sync_playwright

    with extracted(ipa, interpreter, manifest) as (root, port, key, version):
        origin = f"http://127.0.0.1:{port}"
        request(port, "/api/config", expected=403)
        response, _ = request(port, "/", headers={"X-Lucima-Launch": key})
        cookie = response.getheader("Set-Cookie")
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
        headers = {"Cookie": cookie.split(";", 1)[0]}
        request(port, "/api/config", headers={**headers, "Host": "localhost"}, expected=403)
        request(port, "/api/config", headers={**headers, "Origin": "https://example.invalid"}, expected=403)
        request(port, "/api/config", headers=headers, body="{}", expected=415)
        config = json.loads(request(port, "/api/config", headers=headers)[1])
        assert config["platform"] == "ios" and config["version"] == version
        accounts = json.loads(request(port, "/api/accounts", headers=headers)[1])
        assert accounts["accounts"] == [] and accounts["autoRestore"]
        post = {**headers, "Content-Type":"application/json"}
        update = json.loads(request(port, "/api/update/check", headers=post, body="{}")[1])
        assert update["testServer"] or (update["checked"] and not update["lastError"])
        assert update["platform"] == "ios" and update["manualDownload"] and not update["installSupported"]
        _, chunk = request(port, "/static/intro/media/phone-intro.mp4", headers={**headers, "Range":"bytes=0-31"}, expected=206)
        assert len(chunk) == 32 and b"ftyp" in chunk
        print("iOS server, static tables, update configuration and media range checks passed", flush=True)
        with sync_playwright() as pw:
            browser = pw.webkit.launch()
            page = browser.new_page(viewport={"width":390, "height":844}, is_mobile=True, has_touch=True)
            errors = []
            page.set_default_timeout(15000)
            page.set_default_navigation_timeout(45000)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("response", lambda response: errors.append((response.status, response.url))
                    if response.status >= 400 else None)
            # Only the initial navigation gets a native launch header.
            def initial(route):
                route.continue_(headers={**route.request.headers, "X-Lucima-Launch":key})
            page.route(origin + "/", initial, times=1)
            page.add_init_script("""window.events = [];
              window.webkit = {messageHandlers:{lucima:{postMessage: value => {
                events.push(value);
                if (value.op !== 'pulse') window.onLucimaAudio({playing: !!value.enabled});
              }}}};""")
            try:
                page.goto(origin + "/")
                page.wait_for_function("window.onLucimaAudio && updateStartupReady && !updateStartupCheckPending")
            except Exception:
                print("Startup errors:", errors, flush=True)
                raise
            print("WebKit login page ready", flush=True)
            assert page.locator("#loginBtn").is_visible()
            assert page.locator("#aboutVer").text_content() == "v" + version
            page.screenshot(path=output / "login.png")
            page.evaluate("enterApp(); showSection('settings')")
            control = page.locator("#iosAudioEnabled")
            assert control.is_enabled() and not control.is_checked()
            page.locator(".ios-audio-row").click()
            assert control.is_checked() and page.evaluate("events.at(-1)") == {"op":"audio","enabled":True}
            assert page.locator("#downloadPathInput").is_hidden()
            assert page.locator("#iosDownloadPath").inner_text() == config["downloadPath"]
            assert "LucimaTools" in config["downloadPath"] and str(root) not in config["downloadPath"]
            assert page.locator("#browseDownloadPathBtn").is_hidden()
            # A composited offscreen drawer may cover part of the menu icon
            # with a transparent rectangle in WebKit. Hide it once it slides out.
            drawer = page.locator("#sidebar")
            drawer.wait_for(state="hidden")
            page.locator("#menuBtn").tap()
            page.wait_for_function("document.getElementById('sidebar').getBoundingClientRect().left === 0")
            assert drawer.is_visible()
            page.locator("#sidebarBackdrop").tap(position={"x":365, "y":300})
            drawer.wait_for(state="hidden")
            page.screenshot(path=output / "settings.png")
            page.evaluate("""() => {
              Object.defineProperty(document, "hidden", {value:true, configurable:true});
              document.dispatchEvent(new Event("visibilitychange"));
            }""")
            page.wait_for_function("events.some(e => e.op === 'pulse')")
            page.evaluate("""() => {
              delete document.hidden;
              document.dispatchEvent(new Event("visibilitychange"));
            }""")
            assert page.evaluate("events.at(-1).op") == "state"
            page.evaluate("window.onLucimaAudio({playing:false,notice:'音频被系统中断，请按需重新开启'})")
            assert not control.is_checked() and "中断" in page.locator("#iosAudioNotice").inner_text()
            for width in [320, 390, 820, 1024]:
                page.set_viewport_size({"width":width, "height":844})
                # WebKit applies a mobile viewport change asynchronously.
                page.wait_for_function("""width => innerWidth === width &&
                  document.documentElement.clientWidth === width &&
                  document.body.scrollWidth <= width""", arg=width)
                assert page.locator("#iosDownloadPath").evaluate("node => node.scrollWidth <= node.clientWidth")
                assert page.locator(".ios-audio-row").evaluate("node => node.scrollWidth <= node.clientWidth")
                if width == 1024:
                    drawer.wait_for(state="visible")
                if width == 320:
                    page.screenshot(path=output / "settings-320.png")
            page.evaluate("openUpdateDialog({platform:'ios', manualDownload:true, available:true, forced:true,"
                          "artifactAvailable:true, installSupported:false, latestVersion:'2.0.0'})")
            assert page.locator("#updateInstallBtn").is_enabled()
            assert page.locator("#updateInstallBtn").inner_text() == "下载 IPA"
            assert "重新签名" in page.locator("#updateStatus").inner_text()
            page.route(origin + "/api/update/install", lambda route: route.fulfill(
                json={"ok":True, "platform":"ios", "version":"2.0.0", "fileName":"test.ipa"}))
            page.locator("#updateInstallBtn").click()
            page.wait_for_function("document.querySelector('#updateStatus').textContent.includes('test.ipa')")
            assert page.locator("#updateInstallBtn").inner_text() == "重新下载"
            assert not errors, errors
            browser.close()
        request(port, "/api/preferences", headers=post, body='{"settings":{"test":"yes"}}')
        saved = json.loads(request(port, "/api/logs/save", headers=post, body="{}")[1])
        assert saved["path"].startswith(config["downloadPath"] + " → ")
        container = root / "sandbox"
        docs = container / "Documents"
        assert not (docs / "settings.json").exists()
        assert (container / "Library/Application Support/LucimaTools/settings.json").exists()
        with zipfile.ZipFile(next(docs.glob("*.zip"))) as archive:
            log = archive.read(archive.namelist()[0]).decode("utf8")
            assert "[iOS] 测试音频启动" in log and "ticks/maxGap" in log
            assert key not in log and headers["Cookie"] not in log
        print("WebKit startup, audio switch, update UI and sandboxed log export passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ipa", type=Path, default=ROOT / f"build/ios/debug/{APP}.ipa")
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--manifest", type=Path, default=ROOT / "releases/stable.json",
                        help="Local signed stable manifest for offline release checks")
    args = parser.parse_args()
    output = ROOT / "build/ios/verification"
    output.mkdir(parents=True, exist_ok=True)
    check_app(args.ipa, args.python.resolve(), output, args.manifest)
