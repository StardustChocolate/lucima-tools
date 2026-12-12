"""Validate the independent bond resource and finished-card publication."""
from __future__ import annotations

from pathlib import Path
import re

from encyclopedia_release import File, Release, file_hash, local_file, read, HASH, OBJECT
from stage_encyclopedia_cdn import VERSION

BOND = re.compile(r"(?:A[0-9]{4}|Carnival[0-9]+)\Z")


def collect_bond_release(pool):
    pool = pool.resolve()
    files, entries = {}, []

    def checked(path, ref=None):
        source = local_file(pool, path)
        item = File(path, source.stat().st_size, file_hash(source))
        if ref and (type(ref.get("size")) is not int or ref["size"] != item.size
                    or ref.get("sha256") != item.sha256 or not HASH.fullmatch(item.sha256)):
            raise ValueError("Bond file checksum failed: " + path)
        return item

    def obj(ref, prefix, json_only=False):
        match = OBJECT.fullmatch(ref.get("path", ""))
        if not match or match[1] != ref.get("sha256") or match[2] not in ("json", "png") or (json_only and match[2] != "json"):
            raise ValueError("Invalid bond object reference")
        item = checked(prefix + ref["path"], ref)
        files[item.path] = item
        return read(pool / item.path) if json_only else item

    def entry(path, kind):
        item = checked(path)
        value = read(pool / path)
        if value.get("schema") != 1 or value.get("kind") != kind or not VERSION.fullmatch(str(value.get("version", ""))):
            raise ValueError("Invalid bond entry: " + path)
        entries.append(item)
        return value, item

    def ids(rows):
        if not isinstance(rows, list) or not rows:
            raise ValueError("Empty bond catalog")
        values = [row.get("id", "") for row in rows]
        if any(not BOND.fullmatch(v) or v == "A9999" for v in values) or len(set(values)) != len(values):
            raise ValueError("Invalid or duplicate bond IDs")
        return set(values)

    data, data_entry = entry("bonds/latest.json", "lucima-encyclopedia-bonds")
    if data.get("renderer") != 1:
        raise ValueError("Unsupported bond renderer")
    index = obj(data["index"], "bonds/", True)
    ui = obj(data["ui"], "bonds/", True)
    if index.get("schema") != 1 or ui.get("schema") != 1 or not isinstance(ui.get("translations"), dict):
        raise ValueError("Invalid bond data schema")
    collection = ids(index["bonds"])
    for ref in ui["files"]:
        obj(ref, "bonds/")
    for row in index["bonds"]:
        detail = obj(row["detail"], "bonds/", True)
        if detail.get("schema") != 1 or detail["bond"]["ID"] != row["id"]:
            raise ValueError("Bond identity mismatch")
        if row.get("avatar"):
            obj(row["avatar"], "bonds/")
        for ref in detail["media"].values():
            obj(ref, "bonds/")
        # Every image used by the local renderer must belong to this detail.
        bond = detail["bond"]
        paths = [bond["Portrait"], bond["JobIcon"], *(s["icon"] for s in bond["Stats"]),
                 *(s["Icon"] for s in bond["Statuses"])]
        if any(path and path not in detail["media"] for path in paths):
            raise ValueError("Unregistered bond image")
    history = "bonds/versions/" + data["version"] + ".json"
    files[history] = checked(history, data_entry.descriptor())
    cards, _ = entry("cards/bonds/manifest.json", "lucima-encyclopedia-bond-cards")
    if cards.get("baseUrl") != "./" or cards["version"] != data["version"] or cards["index"]["path"] != "indexes/" + cards["version"] + ".json":
        raise ValueError("Invalid bond card index")
    path = "cards/bonds/" + cards["index"]["path"]
    files[path] = checked(path, cards["index"])
    catalog = read(pool / path)
    if catalog.get("schema") != 1 or catalog.get("kind") != cards["kind"] or catalog.get("version") != cards["version"] or ids(catalog["bonds"]) != collection or cards.get("count") != len(collection) or catalog.get("count") != len(collection):
        raise ValueError("Bond card catalog mismatch")
    for row in catalog["bonds"]:
        if not row["image"]["path"].endswith(".png"):
            raise ValueError("Expected a finished PNG")
        obj(row["image"], "cards/bonds/")
    entries.sort(key=lambda item: item.path == "bonds/latest.json")
    return Release(pool, data["version"], [files[p] for p in sorted(files)], entries,
                   {"bonds": data["version"], "bondCards": cards["version"]},
                   {"bonds": len(collection), "cards": len(collection)})
