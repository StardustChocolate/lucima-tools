"""Shared packaging contract for the unsigned iOS client, debug and release."""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import struct
import zipfile

from backend.version import APP_VERSION
from .bundle import MIN_OS, validate_program

APP = "LucimaTools"
PREFIX = f"Payload/{APP}.app/"
BUNDLE_ID = "com.openrubi.lucimatools"
SERVICE_ENDPOINTS = ("encyclopedia-endpoint.json", "redeem-codes-endpoint.json")
ROOT = Path(__file__).resolve().parents[1]
ICONS = (120, 180, 152, 167)


def filename(version: str, debug: bool = False) -> str:
    return f"{APP}-ios-{'debug-' if debug else ''}{version}.ipa"


def info(debug: bool) -> dict:
    iphone = [f"Icon-{n}.png" for n in ICONS[:2]]
    ipad = [f"Icon-{n}.png" for n in ICONS[2:]]
    return {
        "CFBundleExecutable": APP, "CFBundleName": APP, "CFBundlePackageType": "APPL",
        "CFBundleIdentifier": BUNDLE_ID + (".debug" if debug else ""),
        "CFBundleDisplayName": APP + (" 调试" if debug else ""),
        "CFBundleShortVersionString": APP_VERSION, "CFBundleVersion": APP_VERSION,
        "CFBundleDevelopmentRegion": "zh_CN", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleSupportedPlatforms": ["iPhoneOS"], "LSRequiresIPhoneOS": True,
        "CFBundleIconFiles": iphone,
        "CFBundleIcons": {"CFBundlePrimaryIcon": {"CFBundleIconFiles": iphone}},
        "CFBundleIcons~ipad": {"CFBundlePrimaryIcon": {"CFBundleIconFiles": ipad}},
        "MinimumOSVersion": MIN_OS, "UIDeviceFamily": [1, 2],
        "UIRequiredDeviceCapabilities": ["arm64"],
        "UISupportedInterfaceOrientations": ["UIInterfaceOrientationPortrait",
            "UIInterfaceOrientationLandscapeLeft", "UIInterfaceOrientationLandscapeRight"],
        "UISupportedInterfaceOrientations~ipad": ["UIInterfaceOrientationPortrait",
            "UIInterfaceOrientationPortraitUpsideDown", "UIInterfaceOrientationLandscapeLeft",
            "UIInterfaceOrientationLandscapeRight"],
        "UILaunchScreen": {}, "UIBackgroundModes": ["audio"], "LucimaDebug": debug,
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        "UIFileSharingEnabled": True, "LSSupportsOpeningDocumentsInPlace": True,
        "UIApplicationSceneManifest": {
            "UIApplicationSupportsMultipleScenes": False,
            "UISceneConfigurations": {"UIWindowSceneSessionRoleApplication": [
                {"UISceneConfigurationName": APP, "UISceneDelegateClassName": "LTScene"}]},
        },
    }


def service_files(root: Path) -> dict[str, bytes]:
    result = {}
    for name in SERVICE_ENDPOINTS:
        path = root / name
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            key = "manifestUrl" if name == "encyclopedia-endpoint.json" else "apiUrl"
            if not isinstance(data.get(key), str) or not data[key].startswith(("https://", "http://")):
                raise ValueError(f"Invalid service endpoint: {name}")
            result["app/" + name] = json.dumps({key: data[key]}, ensure_ascii=False).encode()
    return result


def _resources(directory: Path, extensions: set[str], *, skip: str = ""):
    # Prune the external media library before walking it. Directory entries
    # provide file type information without resolving every icon twice.
    with os.scandir(directory) as entries:
        for entry in sorted(entries, key=lambda item: item.name):
            if entry.name.startswith(".") or entry.name in (skip, "__pycache__"):
                continue
            path = Path(entry.path)
            if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
                raise ValueError(f"Linked resource in iOS build: {path}")
            if entry.is_dir(follow_symlinks=False):
                yield from _resources(path, extensions)
            elif entry.is_file(follow_symlinks=False) and path.suffix.lower() in extensions:
                yield path


def application_paths(root: Path):
    yield "app/ios_entry.py", root / "ios/client/ios_entry.py"
    # Only the portable runtime and its data, never settings, logs, dumps,
    # unfiltered assets, tests, local scripts or desktop build directories.
    for folder, extensions in (
        ("backend", {".py", ".json"}),
        ("frontend", {".js", ".css", ".html", ".png", ".webp", ".svg", ".mp4", ".license"}),
        ("assets", {".png", ".webp", ".json"}),
    ):
        skip = "encyclopedia" if folder == "assets" else ""
        for path in _resources(root / folder, extensions, skip=skip):
            if folder == "backend" and path.name == "android_entry.py":
                continue
            yield "app/" + path.relative_to(root).as_posix(), path


def _check_framework(blob: bytes) -> None:
    if struct.unpack_from(">I", blob)[0] == 0xCAFEBABE:
        count, cpu, _, start, size = struct.unpack_from(">IIIII", blob, 4)
        if count != 1 or cpu != 0x0100000C or start + size > len(blob):
            raise ValueError("Invalid iOS framework slice")
        blob = blob[start:start + size]
    if struct.unpack_from("<II", blob) != (0xFEEDFACF, 0x0100000C) or struct.unpack_from("<I", blob, 12)[0] != 6:
        raise ValueError("Expected an arm64 dynamic library")
    offset = 32
    device = False
    for _ in range(struct.unpack_from("<I", blob, 16)[0]):
        command, length = struct.unpack_from("<II", blob, offset)
        if length < 8 or offset + length > len(blob):
            raise ValueError("Invalid iOS framework")
        if command == 0x32:
            platform, minimum = struct.unpack_from("<II", blob, offset + 8)
            device = platform == 2 and minimum <= (15 << 16)
        offset += length
    if not device:
        raise ValueError("A framework is incompatible with the target device")


def validate_ipa(path: Path, *, debug: bool, update_url: str = "", root: Path = ROOT) -> None:
    """Reject stale, signed, incomplete, test-probe and wrong-channel inputs."""
    if not debug and not update_url:
        raise ValueError("Release IPA requires an update endpoint")
    required = {"Info.plist", APP, "waves.wav", "Frameworks/Python.framework/Python",
                "python/lib/python3.13/encodings/utf_8.py", "app_packages/certifi/cacert.pem",
                "app_packages/httpx/__init__.py", "app_packages/websockets/legacy/client.py",
                "app/backend/version.py", "app/frontend/index.html", "app/ios_entry.py",
                "app/backend/server.py", "app/assets/game_config.json", *(f"Icon-{n}.png" for n in ICONS)}
    with zipfile.ZipFile(path) as archive:
        def read(name):
            return archive.read(PREFIX + name)

        names = {n.removeprefix(PREFIX) for n in archive.namelist()}
        if len(names) != len(archive.infolist()) or not required.issubset(names) or archive.testzip():
            raise ValueError("Incomplete or corrupt LucimaTools IPA")
        for name in archive.namelist():
            entry = PurePosixPath(name)
            if (not name.startswith(PREFIX) or ".." in entry.parts or "\\" in name
                    or entry.name in {"settings.json", "scenario.py", "LucimaAudioProbe"}
                    or "_CodeSignature" in entry.parts or entry.suffix in {".pyc", ".log", ".so", ".mobileprovision", ".p12"}):
                raise ValueError(f"Unexpected IPA entry: {name}")
        if plistlib.loads(read("Info.plist")) != info(debug):
            raise ValueError("IPA identity, build type or version mismatch")
        program = read(APP)
        validate_program(program)
        if not all(marker in program for marker in (b"_lucima_ios", b"ios_entry", b"_SecItemAdd", b"LTBackground")):
            raise ValueError("Expected the full LucimaTools application")
        expected = service_files(root)
        if not debug:
            expected["app/update-endpoint.json"] = json.dumps({"manifestUrl": update_url}).encode()
        for name in (*SERVICE_ENDPOINTS, "update-endpoint.json"):
            key = "app/" + name
            if (key in names) != (key in expected) or key in names and json.loads(read(key)) != json.loads(expected[key]):
                raise ValueError(f"IPA endpoint mismatch: {name}")
        entries = {n for n in names if n.startswith("app/")}
        files = dict(application_paths(root))
        if entries != files.keys() | expected.keys():
            raise ValueError("Unexpected or missing application files in IPA")
        for name, source in files.items():
            if name.endswith((".py", ".html", ".js", ".css", ".json")) and read(name) != source.read_bytes():
                raise ValueError(f"Stale application file in IPA: {name}")
        ids, modules = set(), set()
        for name in names:
            if not name.startswith("Frameworks/") or not name.endswith("/Info.plist"):
                continue
            framework = plistlib.loads(read(name))
            module = framework["CFBundleExecutable"]
            bundle_id = framework["CFBundleIdentifier"]
            if bundle_id in ids or module in modules or name != f"Frameworks/{module}.framework/Info.plist":
                raise ValueError("Duplicate or invalid Python framework")
            ids.add(bundle_id)
            modules.add(module)
            binary = f"Frameworks/{module}.framework/{module}"
            _check_framework(read(binary))
            if module != "Python":
                marker = f"python/lib/python3.13/lib-dynload/{module}.cpython-313-iphoneos.fwork"
                if read(binary + ".origin").decode().strip() != marker or read(marker).decode().strip() != binary:
                    raise ValueError(f"Invalid module location: {module}")
        if (not {"Python", "_ssl", "_socket", "_asyncio", "_ctypes", "_struct", "select", "zlib"} <= modules
                or sum(n.endswith(".fwork") for n in names) != len(modules) - 1):
            raise ValueError("Missing embedded Python framework")
        for name in [APP, *(f"Frameworks/{m}.framework/{m}" for m in modules)]:
            if archive.getinfo(PREFIX + name).external_attr >> 16 & 0o111 != 0o111:
                raise ValueError(f"Missing execute permissions: {name}")
