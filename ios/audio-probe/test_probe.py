"""Offline IPA and WebKit checks. This does not emulate iOS process suspension."""
from io import BytesIO
import plistlib
import struct
import tempfile
import wave
import zipfile
from pathlib import Path

from playwright.sync_api import sync_playwright

from build import APP, IPA, OUTPUT, VERSION, validate_program
from scenario import http_server, schedule


def check_program(program):
    validate_program(program)
    # Reproduce the 0.2.0 layout in memory. A root class declared without
    # its isa pointer placed the worker's weak delegate at byte zero.
    section = program.index(b"__objc_ivar\0")
    pos, = struct.unpack_from("<I", program, section + 48)
    broken = bytearray(program)
    struct.pack_into("<I", broken, pos, 0)
    try:
        validate_program(broken)
    except ValueError as exc:
        assert "NSObject header" in str(exc)
    else:
        raise AssertionError("An ivar overlapping the object header was accepted")


def unpack(directory):
    prefix = f"Payload/{APP}.app/"
    expected = {APP, "Info.plist", "index.html", "waves.wav", "Icon-120.png", "Icon-180.png"}
    with zipfile.ZipFile(IPA) as archive:
        assert archive.testzip() is None
        names = [n.removeprefix(prefix) for n in archive.namelist()]
        assert len(set(names)) == len(names)
        assert {name for name in names if "/" not in name} == expected
        assert {name.split("/")[0] for name in names if "/" in name} == {
            "Frameworks", "app", "python", "app_packages"}
        assert [n for n in names if n.startswith("app/")] == ["app/scenario.py"]
        assert not any(n.endswith((".pyc", ".so", ".log", ".mobileprovision", "settings.json")) for n in names)
        assert all(n in names for n in ("app_packages/certifi/cacert.pem",
                                        "app_packages/websockets/legacy/client.py",
                                        "app_packages/httpx/__init__.py",
                                        "python/lib/python3.13/encodings/utf_8.py"))
        assert archive.read(prefix+"app/scenario.py") == Path(__file__).with_name("scenario.py").read_bytes()
        assert archive.getinfo(prefix + APP).external_attr >> 16 & 0o111 == 0o111
        info = plistlib.loads(archive.read(prefix + "Info.plist"))
        assert info["CFBundleExecutable"] == APP
        assert info["CFBundleShortVersionString"] == VERSION
        assert b"__PROBE_VERSION__" not in archive.read(prefix + "index.html")
        assert info["UIBackgroundModes"] == ["audio"]
        assert info["NSAppTransportSecurity"] == {"NSAllowsLocalNetworking": True}
        assert not any(k.endswith("UsageDescription") for k in info)
        check_program(archive.read(prefix + APP))
        ids = set()
        modules = set()
        for name in names:
            if not name.startswith("Frameworks/") or not name.endswith("/Info.plist"):
                continue
            metadata = plistlib.loads(archive.read(prefix + name))
            mod = metadata["CFBundleExecutable"]
            assert metadata["CFBundleIdentifier"] not in ids
            ids.add(metadata["CFBundleIdentifier"])
            modules.add(mod)
            binary = f"Frameworks/{mod}.framework/{mod}"
            assert archive.getinfo(prefix + binary).external_attr >> 16 & 0o111 == 0o111
            executable = archive.read(prefix + binary)
            if struct.unpack_from(">I", executable)[0] == 0xCAFEBABE:
                # BeeWare wraps the one physical-device Python slice in a universal header.
                count, cpu, _, offset, size = struct.unpack_from(">IIIII", executable, 4)
                assert count == 1 and cpu == 0x0100000C and offset + size <= len(executable)
                executable = executable[offset:offset + size]
            assert struct.unpack_from("<II", executable) == (0xFEEDFACF, 0x0100000C)
            if mod != "Python":
                marker = archive.read(prefix + binary + ".origin").decode().strip()
                assert marker == f"python/lib/python3.13/lib-dynload/{mod}.cpython-313-iphoneos.fwork"
                assert archive.read(prefix + marker).decode().strip() == binary
                assert ("PyInit_" + mod).encode() in executable
        assert {"Python", "_ssl", "_socket", "_asyncio", "_hashlib", "_struct",
                "select", "array", "math", "zlib"} <= modules
        assert len(modules) == sum(name.endswith(".fwork") for name in names) + 1
        with wave.open(BytesIO(archive.read(prefix + "waves.wav"))) as w:
            assert w.getnchannels() == 1 and w.getsampwidth() == 2
            assert w.getnframes() / w.getframerate() == 6
            pcm = struct.unpack("<%dh" % w.getnframes(), w.readframes(w.getnframes()))
            assert pcm[0] == pcm[-1] == 0 and 0 < max(map(abs, pcm)) < 100
        for file in ("index.html", "Icon-120.png"):
            (directory / file).write_bytes(archive.read(prefix + file))
    return (directory / "index.html").as_uri()


def check_completion_reports(page, base, combined):
    """Replay both reported outcomes via the bundled page, including upgrades."""
    def copy_report(run):
        page.evaluate("v => receive(v)", dict(base, combined=run))
        page.locator("#copy").click()
        return page.evaluate("calls.at(-1).text")

    def results(count, **extra):
        row = dict(ok=count, bg=count, attempts=count, lastError="", maxMs=163)
        return dict(versions="Python 3.13.18", http=row, ws=row, https=row,
                    planned=schedule(4200), **extra)

    common = dict(combined, nativeGap=1.0, pythonGap=1.0, batteryEnd=95, batteryStart=75)
    full = dict(common, elapsed=4200, background=4193.6, nativeCount=4193, pythonCount=4193,
                webGap=2.7, charged=True,
                webCount=2097, result="到时结束", pageOK=136, pageSent=136,
                checks=results(15, due=dict(delay=.01, background=True)))
    early = dict(common, elapsed=938.5, background=933.7, nativeCount=933, pythonCount=933,
                 webGap=2.1, batteryStart=100, batteryEnd=100, charged=False,
                 webCount=469, result="到时结束", pageOK=30, pageSent=30, checks=results(4))
    report = copy_report(full)
    assert "用时 70:00 / 70:00" in report and "到时结束" in report
    assert "延迟 0.01 秒" in report and "后台 136/136" in report
    assert "电量 75% → 95% · 接过电源" in report
    assert "剩余" not in report and "提前结束" not in report
    report = copy_report(early)
    assert "用时 15:38 / 70:00" in report and "到时结束" not in report
    assert "音频提前结束（旧版记录） · 剩余 54:22" in report
    assert "60 分 01 秒 未到时" in report and "到期未完成 0" in report
    assert "网页 → 本机 前台正常 · 后台 30/30" in report
    assert "电量 100% → 100%" in report and "接过电源" not in report
    assert VERSION not in report.splitlines()[0]
    assert "提前结束" in page.locator("#combined .error").inner_text()
    end = dict(source="播放器完成回调（成功）", at=938.5, background=True, position=0, clip=6, plays=700)
    new = dict(early, version=VERSION, end=end, result="音频提前结束",
               routeCount=2, lastRoute=dict(code=2, at=937.7))
    report = copy_report(new)
    assert VERSION in report.splitlines()[0] and "旧版" not in report
    assert "音频提前结束 · 剩余 54:22" in report and "到时结束" not in report
    assert "播放器完成回调（成功） · 后台 · 开始后 938.50 秒" in report
    assert "音频计划 6.00 秒 × 700" in report and "最近 15:37 设备断开" in report
    assert "NaN" not in report and "undefined" not in report
    page.screenshot(path=OUTPUT / "preview-early.png", full_page=True)
    report = copy_report(dict(new, result="音频被系统中断", end=dict(end, source="系统音频中断通知")))
    assert "音频被系统中断" in report and "系统音频中断通知" in report and "到时结束" not in report
    report = copy_report(dict(full, version=VERSION, end=dict(end, at=4200.01, source="原生计时器")))
    assert "原生计时器 · 后台" in report and "到时结束" in report and "剩余" not in report


def test_webkit():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw, http_server() as port:
        url = unpack(Path(tmp))
        browser = pw.webkit.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.add_init_script("""window.calls = [];
            window.webkit = {messageHandlers:{probe:{postMessage: obj => window.calls.push(obj)}}};
        """)
        page.goto(url)
        assert page.evaluate("window.calls") == [{"op": "ready"}], errors
        base = dict(run="", system="测试", current={}, combined={}, control={}, audio={}, notice="")
        page.evaluate("v => receive(v)", base)
        assert page.locator("img").evaluate("img => img.naturalWidth") == 120
        assert page.locator(".brand small").inner_text() == "v" + VERSION
        page.screenshot(path=OUTPUT / "preview.png", full_page=True)
        interrupted = dict(base, noticeMode="combined", notice="上次自检中断 · 初始化 Python")
        page.evaluate("v => receive(v)", interrupted)
        assert page.locator("#brief").is_hidden()
        assert page.locator("#note").inner_text() == interrupted["notice"]
        page.locator("#copy").click()
        msg = page.evaluate("calls.at(-1)")
        assert msg["op"] == "copy" and VERSION in msg["text"] and interrupted["notice"] in msg["text"]
        page.locator('[data-value="audio"]').click()
        assert page.locator("#note").is_hidden() and page.locator("#copy").is_disabled()
        page.locator('[data-value="combined"]').click()
        assert page.locator("#note").inner_text() == interrupted["notice"]
        page.locator("#action").click()
        assert page.evaluate("calls.at(-1)") == {"op":"start", "mode":"combined", "seconds":4200}
        page.evaluate("v => receive(v)", dict(base,run="one",preparing=True,notice="检查网络"))
        assert page.locator("#brief").is_hidden() and page.locator("#state").inner_text() == "自检中"
        assert page.locator("#lengths button").first.is_disabled()
        page.locator("#action").click()
        assert page.evaluate("calls.at(-1)") == {"op":"stop", "run":"one"}
        page.evaluate("v => receive(v)", dict(base,notice="自检已取消"))
        assert page.locator("#copy").is_disabled()
        page.locator('[data-value="control"]').click()
        page.locator('[data-value="180"]').click()
        page.locator("#action").click()
        assert page.evaluate("calls.at(-1)") == {"op":"start", "mode":"control", "seconds":180}
        page.locator('[data-value="audio"]').click()
        page.locator('[data-value="4200"]').click()
        page.locator("#action").click()
        assert page.evaluate("calls.at(-1)") == {"op":"start", "mode":"audio", "seconds":4200}
        sample = dict(audio=True, mode="audio", start=1760000000, elapsed=174, limit=4200, background=168,
                      restarts=0,batteryStart=90,batteryEnd=87,charged=False,lowPower=False,
                      nativeCount=167, nativeGap=1.1, webCount=3, webGap=165.3, result="测试中")
        stats = dict(ok=14,bg=13,attempts=15,lastError="3900s ReadTimeout",last=4170,maxMs=6050)
        checks = dict(versions="Python 3.13",http=stats,ws=stats,https=stats,planned=schedule(4200),
                      due=dict(delay=0.35,background=True))
        combined = dict(sample,mode="combined",pythonCount=167,pythonGap=1.1,checks=checks,
                        pageSent=5,pageOK=4,pageReady=True,
                        milestones={"3":dict(background=176,native=176,python=174,web=90,battery=88)})
        page.locator('[data-value="combined"]').click()
        page.evaluate("v => receive(v)", dict(base,run="one",preparing=True,port=port))
        for _ in range(40):
            if page.evaluate("calls.some(item => item.op === 'webcheck' && item.ok)"):
                break
            page.wait_for_timeout(100)
        else:
            raise AssertionError(("No preflight response",page.evaluate("calls")))
        page.evaluate("v => receive(v)", dict(base, run="one", current=combined,port=port))
        assert "可以锁屏" in page.locator("#brief").inner_text()
        page.evaluate("() => {nextPing=0;}")
        assert page.locator('#lengths button').first.is_disabled()
        # WebKit implements wait_for_function using eval, disallowed by the page's CSP.
        for _ in range(30):
            if page.evaluate("calls.some(item => item.op === 'reply' && item.run === 'one' && item.ok)"):
                break
            page.wait_for_timeout(100)
        else:
            raise AssertionError(("Missing WebKit to Python reply",page.evaluate("calls")))
        page.locator("#action").click()
        assert page.evaluate("calls.at(-1)") == {"op": "stop", "run": "one"}
        saved = dict(base, combined=dict(combined,result="到时结束",elapsed=4200,background=4195),
                     audio=dict(sample, result="手动结束"),
                     control=dict(sample, audio=False, nativeCount=4, nativeGap=164.3, result="恢复执行时已到期"))
        page.evaluate("v => receive(v)", saved)
        count = page.evaluate("calls.length")
        page.wait_for_timeout(1200)
        assert page.evaluate("calls.length") == count
        for width in [320, 375, 430]:
            page.set_viewport_size({"width":width, "height":780})
            assert page.evaluate("document.body.scrollWidth <= innerWidth")
        page.locator("#copy").click()
        msg = page.evaluate("calls.at(-1)")
        assert msg["op"] == "copy" and "最长间隔 165.3 秒" in msg["text"] and "164.3 秒" not in msg["text"]
        assert "到时结束" in msg["text"] and "手动结束" not in msg["text"]
        assert "延迟 0.35 秒" in msg["text"] and "3900s ReadTimeout" in msg["text"]
        assert "Python 167 次" in msg["text"] and "网页 → 本机 前台正常 · 后台 4/5" in msg["text"]
        assert "3 分钟 · 后台 176s" in msg["text"] and "10 分钟 · 未按时采样" in msg["text"]
        assert "undefined" not in msg["text"] and "NaN" not in msg["text"]
        page.evaluate("v => receive(v)", dict(saved, noticeMode="combined", notice=interrupted["notice"]))
        page.locator("#copy").click()
        msg = page.evaluate("calls.at(-1)")
        assert interrupted["notice"] in msg["text"] and "到时结束" not in msg["text"]
        page.set_viewport_size({"width":320, "height":650})
        page.screenshot(path=OUTPUT / "preview-interrupted.png", full_page=True)
        page.locator('[data-value="control"]').click()
        page.locator("#copy").click()
        assert "恢复执行时已到期" in page.evaluate("calls.at(-1).text")
        page.locator('[data-value="combined"]').click()
        check_completion_reports(page, base, combined)
        page.evaluate("v => receive(v)", dict(base,notice="Python 检查失败 · ImportError"))
        page.locator("#copy").click()
        assert "ImportError" in page.evaluate("calls.at(-1).text")
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    test_webkit()
    print("IPA resources and WebKit controls passed")
