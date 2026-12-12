"""Rebuild the bundled main-story fallback from checked-in official tables."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.build_battle_metadata import build_main_story, read_rows
from backend.runtime_data import Snapshot


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "assets_full"
OUTPUT = ROOT / "assets" / "main_story.json"


def build() -> dict:
    scenes = build_main_story(SOURCE, read_rows(SOURCE, "Scene"))
    hashes = {
        Snapshot().read("assets/abyss_battle_static.json")["table_sha256"]["Scene"],
        hashlib.sha256((SOURCE / "文本/数据表/sd_Scene.txt").read_bytes()).hexdigest(),
    }
    if OUTPUT.exists():
        hashes.update(json.loads(OUTPUT.read_text(encoding="utf-8"))["sceneHashes"])
    return {"sceneHashes": sorted(hashes), "scenes": scenes}


if __name__ == "__main__":
    OUTPUT.write_text(json.dumps(build(), ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
