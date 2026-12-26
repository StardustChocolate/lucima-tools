"""Build the full, unsigned LucimaTools app for an arm64 iOS device."""
from __future__ import annotations

import argparse
from io import BytesIO
import json
import os
from pathlib import Path
import plistlib
import sys
import uuid

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ios.bundle import waves, write_ipa  # noqa: E402
from ios.client_package import APP, ICONS, application_paths, info, service_files, validate_ipa  # noqa: E402
from ios.compiler import compile_client  # noqa: E402
from ios.embedded import python_files  # noqa: E402

BUILD = ROOT / "build/ios"


def build(debug: bool, update_url: str) -> Path:
    if not debug and not update_url.startswith(("https://", "http://")):
        raise SystemExit("Release builds require LUCIMA_UPDATE_URL")
    runtime = BUILD / "runtime"
    output = BUILD / ("debug" if debug else "release")
    output.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(exist_ok=True)
    metadata = info(debug)
    files = python_files(runtime, metadata["CFBundleIdentifier"])
    print("Compiling iOS client...", flush=True)
    program = compile_client(output, runtime, BUILD / "toolchain")
    files.update({APP: program.read_bytes(), "Info.plist": plistlib.dumps(metadata, fmt=plistlib.FMT_BINARY),
                  "waves.wav": waves()})
    files.update(service_files(ROOT))
    if not debug:
        files["app/update-endpoint.json"] = json.dumps({"manifestUrl": update_url}).encode()
    with Image.open(ROOT / "assets/app-icon.png") as source:
        icon = Image.new("RGB", source.size, "#301c32")
        icon.paste(source, mask=source.convert("RGBA").getchannel("A"))
        for size in ICONS:
            image = BytesIO()
            icon.resize((size, size), Image.Resampling.LANCZOS).save(image, "PNG")
            files[f"Icon-{size}.png"] = image.getvalue()
    files.update({name: path.read_bytes() for name, path in application_paths(ROOT)})
    target = output / f"{APP}.ipa"
    temporary = output / f".{uuid.uuid4().hex}.tmp"
    try:
        print("Packaging application and verifying frameworks...", flush=True)
        write_ipa(temporary, APP, files)
        validate_ipa(temporary, debug=debug, update_url=update_url)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--debug", action="store_true")
    cli = parser.parse_args()
    print(build(cli.debug, os.environ.get("LUCIMA_UPDATE_URL", "").strip()))
