"""Bundle the iPhone slice of BeeWare's CPython build and pinned pure wheels."""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
import plistlib
import subprocess
import sys
import tarfile
import urllib.request
import zipfile


SUPPORT = "Python-3.13-iOS-support.b20.tar.gz"
SOURCE = "https://github.com/beeware/Python-Apple-support/releases/download/3.13-b20/" + SUPPORT
SHA256 = "817b564fc4cc89be39ae1b165c8e1840efcbbfa3dfdd4e66dc2937319ce229a5"
LOCK = Path(__file__).with_name("requirements-ios.txt")
SLICE = "Python.xcframework/ios-arm64/"
STD = "lib/python3.13/"


def dependencies(output: Path):
    support = output / SUPPORT
    if not support.is_file():
        with urllib.request.urlopen(SOURCE, timeout=90) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise ValueError("Incorrect iOS support archive")
        support.write_bytes(data)
    if hashlib.sha256(support.read_bytes()).hexdigest() != SHA256:
        raise ValueError(f"Incorrect iOS support archive in {support}")
    wheels = output / "wheels"
    packages = dict(line.split(" --hash=sha256:") for line in LOCK.read_text().splitlines() if line)
    wanted = {pkg.replace("==", "-") + "-py3-none-any.whl": sha for pkg, sha in packages.items()}
    if not all((wheels / f).is_file() for f in wanted):
        subprocess.run([sys.executable, "-m", "pip", "download", "--dest", str(wheels),
                        "--platform", "any", "--only-binary=:all:", "--no-deps",
                        "--python-version", "3.13", "--require-hashes", "-r", str(LOCK)], check=True)
    for name, digest in wanted.items():
        if hashlib.sha256((wheels / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Incorrect wheel: {name}")
    return support, [wheels / name for name in wanted]


def install_module(files, path, content, bundle_id):
    # The iOS AppleFrameworkLoader follows .fwork and .origin markers in both
    # directions. Each dylib must be a separately signable, top-level framework.
    module = path.rsplit("/", 1)[1].split(".")[0]
    folder = f"Frameworks/{module}.framework"
    marker = path.removesuffix(".so") + ".fwork"
    binary = f"{folder}/{module}"
    files[marker] = (binary + "\n").encode()
    files[binary + ".origin"] = (marker + "\n").encode()
    files[binary] = content
    files[folder + "/Info.plist"] = plistlib.dumps({
        "CFBundleIdentifier": f"{bundle_id}.py{module.replace('_', '-')}",
        "CFBundleExecutable": module, "CFBundleName": module,
        "CFBundlePackageType": "FMWK", "CFBundleVersion": "1",
        "CFBundleShortVersionString": "1.0", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleSupportedPlatforms": ["iPhoneOS"], "MinimumOSVersion": "13.0",
    })


def python_files(output: Path, bundle_id: str) -> dict[str, bytes]:
    support, wheels = dependencies(output)
    result: dict[str, bytes] = {}
    excluded = {"test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip",
                "venv", "site-packages", "__pycache__", "pydoc_data", "__phello__"}
    with tarfile.open(support, "r|gz") as archive:
        for member in archive:
            path = member.name
            if not member.isfile() or ".." in PurePosixPath(path).parts:
                continue
            if path.startswith(SLICE + "Python.framework/"):
                rel = path.removeprefix(SLICE)
                if rel in ("Python.framework/Python", "Python.framework/Info.plist"):
                    result["Frameworks/" + rel] = archive.extractfile(member).read()
                if rel.startswith("Python.framework/Headers/") or rel == "Python.framework/Python":
                    header = output / rel
                    header.parent.mkdir(parents=True, exist_ok=True)
                    payload = result.get("Frameworks/" + rel) or archive.extractfile(member).read()
                    if not header.is_file() or header.read_bytes() != payload:
                        header.write_bytes(payload)
            elif path.startswith("Python.xcframework/" + STD):
                rel = path.removeprefix("Python.xcframework/" + STD)
                if excluded.intersection(PurePosixPath(rel).parts):
                    continue
                if rel.endswith(".py") or rel == "LICENSE.txt":
                    result["python/" + STD + rel] = archive.extractfile(member).read()
            elif path.startswith(SLICE + "lib-arm64/python3.13/"):
                rel = path.removeprefix(SLICE + "lib-arm64/python3.13/")
                if rel.endswith(".py"):
                    result["python/" + STD + rel] = archive.extractfile(member).read()
                elif rel.startswith("lib-dynload/") and rel.endswith(".so"):
                    name = PurePosixPath(rel).name
                    if name.startswith(("xx", "_test", "_xxtest", "_ctypes_test")):
                        continue
                    install_module(result, "python/" + STD + rel, archive.extractfile(member).read(), bundle_id)
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            for item in archive.infolist():
                path = PurePosixPath(item.filename)
                if item.is_dir() or path.is_absolute() or ".." in path.parts:
                    continue
                if path.suffix in (".py", ".pem") or "license" in item.filename.lower():
                    result["app_packages/" + str(path)] = archive.read(item)
    return result
