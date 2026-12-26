"""The packaged endpoint and release tools share one HTTPS update origin."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


STABLE_PATH = "/releases/stable.json"


def update_origin(base_url: str) -> str:
    """Accept a CDN domain at its HTTPS root, never a literal address."""
    base = base_url.strip().rstrip("/")
    host = urlsplit(base).hostname
    if not host or base != f"https://{host}" or not re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host
    ):
        raise ValueError("更新服务器必须是 HTTPS 域名根地址")
    return base


def manifest_origin(url: str) -> str:
    base = update_origin(url.removesuffix(STABLE_PATH))
    if url != base + STABLE_PATH:
        raise ValueError("更新入口必须是 /releases/stable.json")
    return base


def load_manifest_url() -> str:
    """A packaged client uses only the endpoint in its own asset root."""
    asset_root = os.environ.get("ARK_ASSET_ROOT", "").strip()
    try:
        if not asset_root:
            # A stale URL alone must never enable updates in a source session.
            base = update_origin(os.environ.get("LUCIMA_UPDATE_BASE_URL", ""))
            url = os.environ.get("LUCIMA_UPDATE_URL", "").strip()
            return base + STABLE_PATH if not url or url == base + STABLE_PATH else ""
        data = json.loads((Path(asset_root) / "update-endpoint.json").read_bytes())
        url = data.get("manifestUrl") if isinstance(data, dict) else None
        if not isinstance(url, str) or not url:
            return ""
        return manifest_origin(url) + STABLE_PATH
    except (OSError, ValueError):
        return ""


def check_download_origin(platforms: dict, origin: str) -> None:
    """Check both full packages and patches before accepting a manifest."""
    if not isinstance(platforms, dict):
        raise ValueError("更新平台信息无效")
    for item in platforms.values():
        if item is None:
            continue
        if not isinstance(item, dict) or not isinstance(item.get("deltas", []), list):
            raise ValueError("更新平台信息无效")
        for artifact in (item, *item.get("deltas", [])):
            if not isinstance(artifact, dict) or not str(artifact.get("url", "")).startswith(origin + "/releases/"):
                raise ValueError("安装包或增量补丁地址与当前更新服务器不一致")
