"""Produce the unsigned combined iPhone probe. No account or local app data."""
from __future__ import annotations

import argparse
from io import BytesIO
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

from PIL import Image


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from ios.embedded import python_files  # noqa: E402
from ios.bundle import MIN_OS, validate_program, waves, write_ipa  # noqa: E402
OUTPUT = ROOT / "build" / "ios-integrated"
APP = "LucimaAudioProbe"
VERSION = "0.2.2"
IPA = OUTPUT / f"LucimaCombinedProbe-{VERSION}-unsigned.ipa"


def info() -> dict:
    icons = ["Icon-120.png", "Icon-180.png"]
    return {
        "CFBundleIdentifier": "com.openrubi.lucimatools.audioprobe",
        "CFBundleExecutable": APP,
        "CFBundleName": APP,
        "CFBundleDisplayName": "Lucima 测试",
        "CFBundlePackageType": "APPL",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": "4",
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleSupportedPlatforms": ["iPhoneOS"],
        "CFBundleIconFiles": icons,
        "CFBundleIcons": {"CFBundlePrimaryIcon": {"CFBundleIconFiles": icons}},
        "LSRequiresIPhoneOS": True,
        "MinimumOSVersion": MIN_OS,
        "UIDeviceFamily": [1],
        "UIRequiredDeviceCapabilities": ["arm64"],
        "UISupportedInterfaceOrientations": ["UIInterfaceOrientationPortrait"],
        "UIBackgroundModes": ["audio"],
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        "UILaunchScreen": {},
        "UIApplicationSceneManifest": {
            "UIApplicationSupportsMultipleScenes": False,
            "UISceneConfigurations": {
                "UIWindowSceneSessionRoleApplication": [{
                    "UISceneConfigurationName": "Audio Probe",
                    "UISceneDelegateClassName": "LTScene",
                }]
            },
        },
    }


def resources() -> dict[str, bytes]:
    files = {
        "Info.plist": plistlib.dumps(info(), fmt=plistlib.FMT_BINARY),
        "index.html": (HERE / "index.html").read_bytes().replace(b"__PROBE_VERSION__", VERSION.encode()),
        "waves.wav": waves(),
    }
    with Image.open(ROOT / "assets" / "app-icon.png") as source:
        icon = Image.new("RGB", source.size, "#301c32")
        icon.paste(source, mask=source.convert("RGBA").getchannel("A"))
        for size in (120, 180):
            buf = BytesIO()
            icon.resize((size, size), Image.Resampling.LANCZOS).save(buf, "PNG")
            files[f"Icon-{size}.png"] = buf.getvalue()
    return files


def compile_app() -> Path:
    if sys.platform != "darwin":
        raise SystemExit("Use Xcode on macOS, or pass --binary with a prebuilt arm64 iPhone executable.")
    target = OUTPUT / APP
    subprocess.run([
        "xcrun", "--sdk", "iphoneos", "clang", "-arch", "arm64", "-Os", "-fobjc-arc",
        "-fblocks", "-Wall", "-Wextra", "-miphoneos-version-min=" + MIN_OS,
        "-framework", "UIKit", "-framework", "WebKit", "-framework", "Foundation",
        "-framework", "AVFoundation", "-framework", "AVFAudio", "-Wl,-no_adhoc_codesign",
        "-F", str(OUTPUT), "-framework", "Python", "-Wl,-rpath,@executable_path/Frameworks",
        str(HERE / "main.m"), str(HERE / "Runtime.m"), "-o", str(target),
    ], check=True)
    return target


def package(binary: Path, target: Path, runtime: dict[str, bytes]) -> None:
    program = binary.read_bytes()
    validate_program(program)
    write_ipa(target, APP, {APP: program, **resources(), **runtime})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, help="Package an already compiled iPhone executable.")
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    runtime = python_files(OUTPUT, info()["CFBundleIdentifier"])
    runtime["app/scenario.py"] = (HERE / "scenario.py").read_bytes()
    package(args.binary or compile_app(), IPA, runtime)
    shutil.copyfile(HERE / "README.md", OUTPUT / "README.md")
    print(IPA)
