"""Build an arm64 iPhone executable with Xcode or the pinned Windows tools."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys
import tarfile
import urllib.request

from .bundle import MIN_OS

HERE = Path(__file__).resolve().parent
CROSS = HERE / "cross"
RUST = "rustc-1.87.0-x86_64-pc-windows-msvc"
RUST_SHA256 = "4aa91aa69899eaf41c2643320ad1fc295a70dac60472cbab6ec4575c63c95f03"
LLD_FILES = {"rust-lld.exe", "rustc_driver-1a38f3354d6dc764.dll", "std-41414eb11fafff20.dll"}


def windows_tools(cache: Path) -> tuple[Path, Path]:
    zig = cache / "tooling" / "ziglang" / "zig.exe"
    if not zig.is_file():
        subprocess.run([sys.executable, "-m", "pip", "install", "--target", str(cache / "tooling"),
                        "--no-deps", "--only-binary=:all:", "--require-hashes", "-r",
                        str(CROSS / "requirements-windows.txt")], check=True)
    if subprocess.check_output([zig, "version"], text=True).strip() != "0.14.1":
        raise RuntimeError("The iOS cross compiler requires Zig 0.14.1")
    # The official Rust compiler archive includes the Darwin port of LLVM LLD.
    llvm = cache / "llvm"
    llvm.mkdir(parents=True, exist_ok=True)
    if not all((llvm / name).is_file() for name in LLD_FILES):
        archive = llvm / "rustc.tar.xz"
        if not archive.is_file():
            url = f"https://static.rust-lang.org/dist/{RUST}.tar.xz"
            with urllib.request.urlopen(url, timeout=180) as response:
                data = response.read()
            if hashlib.sha256(data).hexdigest() != RUST_SHA256:
                raise ValueError("Unexpected LLVM linker download")
            archive.write_bytes(data)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != RUST_SHA256:
            raise ValueError("Unexpected LLVM linker archive")
        with tarfile.open(archive, "r|xz") as tar:
            for member in tar:
                name = member.name.rsplit("/", 1)[-1]
                if member.isfile() and member.name.startswith(RUST + "/rustc/") and name in LLD_FILES:
                    (llvm / name).write_bytes(tar.extractfile(member).read())
        if not all((llvm / name).is_file() for name in LLD_FILES):
            raise RuntimeError("Incomplete Windows linker installation")
    return zig, llvm / "rust-lld.exe"


# Allow only the public system symbols used by this app. These text stubs are
# link inputs only. The real frameworks are provided by the device.
EXPORTS = {
    "libSystem.B": """__Unwind_Resume _mach_continuous_time _mach_timebase_info ___stack_chk_guard
                      ___stack_chk_fail _memcpy _memset dyld_stub_binder""",
    "libobjc.A": """_OBJC_METACLASS_$_NSObject __objc_empty_cache _objc_msgSend _objc_alloc _objc_alloc_init
                   _objc_autoreleasePoolPop _objc_autoreleasePoolPush _objc_autoreleaseReturnValue
                   _objc_release _objc_retain _objc_retainAutoreleasedReturnValue _objc_storeStrong
                   _objc_unsafeClaimAutoreleasedReturnValue ___objc_personality_v0 _objc_destroyWeak
                   _objc_loadWeakRetained _objc_storeWeak _objc_retainAutoreleaseReturnValue
                   _objc_sync_enter _objc_sync_exit""",
    "UIKit": "_OBJC_METACLASS_$_UIResponder _UIApplicationMain",
    "CoreFoundation": "___CFConstantStringClassReference",
    "Foundation": "_NSRunLoopCommonModes _NSHomeDirectory",
    "WebKit": "",
    "AVFAudio": """_AVAudioSessionCategoryPlayback _AVAudioSessionInterruptionNotification
                   _AVAudioSessionInterruptionTypeKey _AVAudioSessionInterruptionReasonKey
                   _AVAudioSessionRouteChangeNotification _AVAudioSessionRouteChangeReasonKey
                   _AVAudioSessionMediaServicesWereResetNotification""",
    "Security": """_kSecClass _kSecClassGenericPassword _kSecAttrService _kSecAttrAccount _kSecValueData
                   _kSecReturnData _kSecAttrAccessible _kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
                   _SecItemAdd _SecItemCopyMatching _SecItemDelete""",
}
CLASSES = {
    "libobjc.A": "NSObject",
    "Foundation": """NSBundle NSDate NSDictionary NSJSONSerialization NSNumber NSRunLoop NSString NSTimer NSUUID
                     NSUserDefaults NSNotificationCenter NSProcessInfo NSThread NSMutableDictionary
                     NSMutableArray NSURL NSMutableURLRequest""",
    "UIKit": "UIApplication UIColor UIDevice UIResponder UIViewController UIWindow",
    "WebKit": "WKWebView WKWebViewConfiguration WKWebsiteDataStore",
    "AVFAudio": "AVAudioPlayer AVAudioSession",
}


def stubs(work: Path) -> list[Path]:
    paths = []
    for name, exports in EXPORTS.items():
        install = (f"/usr/lib/{name}.dylib" if name.startswith("lib") else
                   f"/System/Library/Frameworks/{name}.framework/{name}")
        symbols = exports.split() + ["_OBJC_CLASS_$_" + cls for cls in CLASSES.get(name, "").split()]
        filename = work / (name + ".tbd")
        filename.write_text(
            "--- !tapi-tbd\ntbd-version: 4\ntargets: [ arm64-ios ]\n"
            f"install-name: '{install}'\ncurrent-version: 1.0\ncompatibility-version: 1.0\n"
            f"exports:\n  - targets: [ arm64-ios ]\n    symbols: {symbols!r}\n...\n", encoding="ascii")
        paths.append(filename)
    return paths


def compile_client(work: Path, runtime: Path, cache: Path) -> Path:
    target = work / "LucimaTools"
    sources = sorted((HERE / "client").glob("*.m"))
    flags = ["-Os", "-fobjc-arc", "-fblocks", "-Wall", "-Wextra", "-Werror",
             "-Wno-unused-parameter", "-F", str(runtime)]
    if sys.platform == "darwin":
        frameworks = [arg for name in ("UIKit", "WebKit", "Foundation", "AVFoundation", "AVFAudio",
                                        "Security", "Python") for arg in ("-framework", name)]
        subprocess.run(["xcrun", "--sdk", "iphoneos", "clang", "-arch", "arm64", *flags,
                        "-miphoneos-version-min=" + MIN_OS, "-Wl,-no_adhoc_codesign",
                        "-Wl,-rpath,@executable_path/Frameworks", *frameworks, *sources, "-o", target], check=True)
    elif sys.platform == "win32":
        zig, lld = windows_tools(cache)
        includes = zig.parent / "lib"
        objects = []
        for source in sources:
            obj = work / (source.stem + ".o")
            subprocess.run([zig, "clang", "-target", "arm64-apple-ios" + MIN_OS, *flags,
                            "-DLUCIMA_CROSS=1", "-I", CROSS, "-isystem", includes / "libc/include/any-macos-any",
                            "-isystem", includes / "include", "-c", source, "-o", obj], check=True)
            objects.append(obj)
        subprocess.run([lld, "-flavor", "darwin", "-arch", "arm64", "-platform_version", "ios", MIN_OS, MIN_OS,
                        "-pie", "-e", "_main", "-no_adhoc_codesign", "-dead_strip", "-x", "-o", target,
                        *objects, "-rpath", "@executable_path/Frameworks", runtime / "Python.framework/Python",
                        *stubs(work)], check=True)
    else:
        raise SystemExit("iOS builds require Windows x64 or macOS with Xcode.")
    return target
