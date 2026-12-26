"""Common resources and Mach-O checks for self-signed iOS packages."""
from __future__ import annotations

from io import BytesIO
import math
from pathlib import Path
import random
import struct
import wave
import zipfile

MIN_OS = "15.0"


def waves() -> bytes:
    """A quiet, finite six-second loop of gently filtered surf. Peak -51 dBFS."""
    sample_rate = 16000
    rng = random.Random(731)
    smoothed = 0.0
    samples = []
    for i in range(6 * sample_rate):
        x = i / (6 * sample_rate - 1)
        smoothed = .94 * smoothed + .06 * rng.uniform(-1, 1)
        samples.append(smoothed * math.sin(math.pi * x) ** 2)
    peak = max(map(abs, samples))
    pcm = struct.pack("<%dh" % len(samples), *(round(92 * v / peak) for v in samples))
    buf = BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    return buf.getvalue()


def validate_program(program: bytes) -> None:
    if len(program) < 32 or struct.unpack_from("<II", program) != (0xFEEDFACF, 0x0100000C):
        raise ValueError("Expected a thin arm64 Mach-O binary")
    if struct.unpack_from("<I", program, 12)[0] != 2:
        raise ValueError("Expected a Mach-O executable")
    offset = 32
    is_ios = False
    has_ivars = False
    for _ in range(struct.unpack_from("<I", program, 16)[0]):
        command, size = struct.unpack_from("<II", program, offset)
        if size < 8 or offset + size > len(program):
            raise ValueError("Invalid load command")
        if command == 0x1D:
            raise ValueError("The input binary already contains a code signature")
        if command == 0x32:  # LC_BUILD_VERSION, PLATFORM_IOS (not IOS_SIMULATOR)
            platform, minimum = struct.unpack_from("<II", program, offset + 8)
            is_ios = platform == 2 and minimum == 15 << 16
        if command == 0x19:  # LC_SEGMENT_64
            count, = struct.unpack_from("<I", program, offset + 64)
            if 72 + 80 * count > size:
                raise ValueError("Invalid segment section table")
            for section in range(offset + 72, offset + 72 + count * 80, 80):
                if program[section:section + 16].rstrip(b"\0") != b"__objc_ivar":
                    continue
                length, pos = struct.unpack_from("<QI", program, section + 40)
                if not length or length % 4 or pos + length > len(program):
                    raise ValueError("Invalid Objective-C ivar table")
                # Every class in this app inherits NSObject. arm64 iOS uses
                # 32-bit ivar offsets and reserves the first 8 bytes for isa.
                for (ivar,) in struct.iter_unpack("<I", program[pos:pos + length]):
                    if ivar < 8:
                        raise ValueError("Objective-C ivar overlaps the NSObject header")
                has_ivars = True
        offset += size
    if not is_ios:
        raise ValueError(f"Expected a device build targeting iOS {MIN_OS}")
    if not has_ivars:
        raise ValueError("Missing Objective-C ivar metadata")
    if b"@rpath/Python.framework/Python" not in program:
        raise ValueError("Expected a Python-enabled application")


def write_ipa(target: Path, app: str, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(target, "w") as archive:
        for name, data in files.items():
            entry = zipfile.ZipInfo(f"Payload/{app}.app/{name}")
            entry.create_system = 3
            executable = name == app or name.startswith("Frameworks/") and not name.endswith((".plist", ".origin"))
            entry.external_attr = (0o100755 if executable else 0o100644) << 16
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
