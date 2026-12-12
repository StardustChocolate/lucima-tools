"""Package verified Ark2 bond cards as lazy app data and independent finished PNGs."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import re

from bs4 import BeautifulSoup, NavigableString
from PIL import Image

from encyclopedia_search import build_search
from encyclopedia_release import save_plan
from bond_encyclopedia_release import collect_bond_release
from stage_encyclopedia_cdn import atomic_write, VERSION

ROOT = Path(__file__).resolve().parents[1]
BOND = re.compile(r"(?:A[0-9]{4}|Carnival[0-9]+)\Z")
BOND_THEMES = {5: ("#ffc861", "#ff9a3d"), 4: ("#c39bff", "#8a63ff"), 3: ("#7cc8ff", "#3f8dff")}


def compatible_bond_css(css):
    """Compile authored sRGB mixes to legacy colors for Android WebViews."""
    mixes = {}

    def replace(match):
        channel, percentage, other = match.groups()
        weight = int(percentage) / 100
        if other == "transparent":
            return f"rgba(var(--{channel}-rgb),{weight:g})"
        key = f"--{channel}-mix-{other[1:]}-{percentage}"
        mixes[key] = (channel, weight, other)
        return f"var({key})"

    css = re.sub(r"color-mix\(in srgb,\s*var\(--(c2?)\)\s+(\d+)%,\s*(transparent|#[0-9a-f]{3,6})\)", replace, css)
    for start, step in ((28, 7), (4, 1.6)):
        css = css.replace(f"color-mix(in srgb,var(--c) calc({start}% + var(--k) * {step}%),transparent)",
                          f"rgba(var(--c-rgb),calc({start / 100:g} + var(--k) * {step / 100:g}))")
    if "color-mix(" in css:
        raise ValueError("Unsupported bond color formula; extend the WebView color adapter")

    def rgb(hex_color):
        value = hex_color.lstrip("#")
        if len(value) == 3:
            value = "".join(c * 2 for c in value)
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))

    palettes = []
    for star, colors in BOND_THEMES.items():
        channels = dict(zip(("c", "c2"), map(rgb, colors)))
        values = [f"--{name}-rgb:{','.join(map(str, value))}" for name, value in channels.items()]
        for key, (name, weight, other) in mixes.items():
            value = ",".join(f"{a * weight + b * (1 - weight):g}" for a, b in zip(channels[name], rgb(other)))
            values.append(f"{key}:rgb({value})")
        selector = ".encyclopedia-bond" if star == 5 else f'.encyclopedia-bond[data-star="{star}"]'
        palettes.append(selector + "{" + ";".join(values) + "}")
    return "/* Legacy sRGB palette: keep Android rendering independent of color-mix(). */\n" + "\n".join(palettes) + "\n" + css


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def rich_nodes(node):
    """Content only: no remote HTML, CSS, URLs, attributes or executable code."""
    result = []
    for child in node.children:
        if isinstance(child, NavigableString):
            result.append(str(child))
            continue
        if child.name not in {"span", "b", "strong", "em", "br", "div", "h3", "h4", "h5"}:
            raise ValueError("Unexpected rich content element: " + child.name)
        classes = child.get("class", [])
        if any(not re.fullmatch(r"(?:scaling-[a-z-]+|status-highlight(?:--(?:buff|debuff|neutral))?|v|num)", c) for c in classes):
            raise ValueError("Unexpected rich content class: " + str(classes))
        result.append({"tag": child.name, "classes": classes, "children": rich_nodes(child)})
    return result


def sync_template(ark2):
    """Explicitly copy the approved, code-owned skin; never ship cloud templates."""
    template = ark2 / "tools/bond_cards/card.html"
    fingerprint = digest(template.read_bytes())
    soup = BeautifulSoup(template.read_text(encoding="utf-8"), "html.parser")
    rules = []
    for block in soup.style.string.split("}"):
        if "{" not in block:
            continue
        selectors, body = block.split("{", 1)
        scoped = []
        for selector in selectors.strip().split(","):
            selector = selector.strip()
            if selector in {"html", "body"}:
                continue
            scoped.append(selector.replace(".card", ".encyclopedia-bond", 1) if selector.startswith(".card")
                          else ".encyclopedia-bond " + selector)
        if scoped:
            rules.append(",".join(scoped) + "{" + body + "}")
    rules.append("""
.encyclopedia-bond{margin:0;box-sizing:border-box;text-align:left;line-height:normal;isolation:isolate}
.encyclopedia-bond *{box-sizing:border-box}
.encyclopedia-bond .head>div:last-child{min-width:0;flex:1}
.encyclopedia-bond .name{white-space:nowrap}
.encyclopedia-bond .box,.encyclopedia-bond .story,.encyclopedia-bond .character-status__description{white-space:pre-line}
.encyclopedia-bond .source-gap{font-style:italic;opacity:.7}
/* Keep the row center when Android falls back to its system number font. */
.encyclopedia-bond .stat b{transform:none}
""")
    atomic_write(ROOT / "frontend/encyclopedia-bond.css", ("/* Approved bond card skin; source SHA256: " + fingerprint + " */\n" + compatible_bond_css("\n".join(rules))).encode("utf-8"))
    card = soup.select_one(".card")
    card["class"] = ["encyclopedia-bond", "archive-card"]
    atomic_write(ROOT / "frontend/encyclopedia-bond-template.js",
                 ("// Local approved bond card geometry; source SHA256: " + fingerprint + "\n"
                  "window.LucimaBondTemplate = " + json.dumps(str(card), ensure_ascii=False) + ";\n").encode("utf-8"))


def build(ark2, output, version):
    if not VERSION.fullmatch(version):
        raise ValueError("Invalid version")
    assets = ark2 / "out/assets"
    report = read(ark2 / "out/羁绊图鉴/build-report.json")
    for skin in ("encyclopedia-bond.css", "encyclopedia-bond-template.js"):
        if report["templateSha256"] not in (ROOT / "frontend" / skin).read_text(encoding="utf-8").splitlines()[0]:
            raise ValueError("Approved skin changed; sync and review the local template with --sync-template")
    # Prevent mixing old PNGs with newer aliases, text, tables or renderer rules.
    for relative, expected in report["sourceHashes"].items():
        path = (assets / relative.replace("\\", "/")).resolve()
        if not path.is_relative_to(assets.resolve()) or digest(path.read_bytes()) != expected:
            raise ValueError("Source changed; rebuild Ark2 bond cards first: " + relative)
    for key, relative in (("templateSha256", "tools/bond_cards/card.html"),
                          ("builderSha256", "tools/build_bond_cards.py"),
                          ("scalingAdapterSha256", "tools/bond_scaling.py"),
                          ("scalingRendererSha256", "out/角色图鉴样板/skill-scaling.js")):
        if digest((ark2 / relative).read_bytes()) != report[key]:
            raise ValueError("Card renderer changed; rebuild Ark2 bond cards first: " + relative)
    expected_ids = {p.stem for p in (assets / "羁绊/资料").glob("*.json") if BOND.fullmatch(p.stem) and p.stem != "A9999"}
    if {r["id"] for r in report["cards"]} != expected_ids or len(report["cards"]) != len(expected_ids):
        raise ValueError("Card report does not cover the bond collection")

    def put(raw, suffix=".json", prefix="bonds/"):
        sha = digest(raw)
        path = "objects/" + sha + suffix
        target = output / (prefix + path)
        if target.exists() and target.read_bytes() != raw:
            raise ValueError("Corrupt existing object: " + path)
        atomic_write(target, raw)
        return {"path": path, "sha256": sha, "size": len(raw)}

    def image(value):
        if not value.startswith("data:image/png;base64,"):
            raise ValueError("Expected an embedded source PNG")
        raw = base64.b64decode(value.split(",", 1)[1], validate=True)
        if digest(raw) not in report["sourceHashes"].values():
            raise ValueError("Image not covered by source provenance")
        return put(raw, ".png")

    rows, cards, shared_files = [], [], {}
    ui = {"status_filters": {"buff": [], "debuff": []}, "status_icons": {}}
    states = {}
    for record in report["cards"]:
        identifier = record["id"]
        data = read(assets / "羁绊/资料" / (identifier + ".json"))
        page = BeautifulSoup((ark2 / "out/羁绊图鉴/网页" / (Path(record["filename"]).stem + ".html")).read_text(encoding="utf-8"), "html.parser")
        if page.select_one(".name").get_text() != data["Name"] or page.select_one(".box").get_text() != record["skillText"]:
            raise ValueError("Rendered card text mismatch: " + identifier)
        scaling = page.select_one(".character-skill__scaling")
        if (scaling.get_text() if scaling else "") != record["scalingText"]:
            raise ValueError("Rendered scaling mismatch: " + identifier)
        media = {}

        def resource(value):
            ref = image(value)
            media[ref["path"]] = ref
            return ref["path"]

        art = page.select_one(".shards image[href]")
        portrait = resource(art["href"]) if art else ""
        avatar = None
        if art:
            raw = base64.b64decode(art["href"].split(",", 1)[1])
            with Image.open(io.BytesIO(raw)) as source:
                source.thumbnail((96, 96), Image.Resampling.LANCZOS)
                buffer = io.BytesIO()
                source.save(buffer, "PNG", optimize=True)
                avatar = put(buffer.getvalue(), ".png")
        job = page.select_one(".meta > span:last-child")
        job_icon = resource(job.img["src"]) if job.img else ""
        stats = []
        for stat in page.select(".stat"):
            stats.append({"label": stat.span.get_text(), "base": stat.select_one("b:not(.max)").get_text(),
                          "max": stat.select_one("b.max").get_text(), "icon": resource(stat.img["src"])})
        statuses = []
        for state, node in zip(record["statuses"], page.select(".character-status"), strict=True):
            icon = resource(node.img["src"]) if node.img.get("src") else ""
            statuses.append({**state, "Icon": icon})
            states[state["ID"]] = {"id": state["ID"], "name": state["Name"], "tone": state["Tone"]}
            if icon:
                ui["status_icons"][state["ID"]] = icon
                shared_files[icon] = media[icon]
        detail_data = {"ID": identifier, "NAME": data["Name"], "NAME_EN": data.get("Name_en", ""),
                       "Star": data["Star"], "Job": data["Job"], "JobName": job.get_text(),
                       "Aliases": record["aliases"], "Name_e7": record["e7Name"],
                       "RelatedRole": data["RelatedRole"], "Portrait": portrait, "JobIcon": job_icon,
                       "Stats": stats, "Skill": rich_nodes(page.select_one(".box")),
                       "Scaling": rich_nodes(scaling) if scaling else [], "Statuses": statuses,
                       "Story": record["storyText"], "SourceGaps": record["sourceGaps"],
                       "CardVersion": report["version"]}
        detail = put(encoded({"schema": 1, "bond": detail_data, "media": media}))
        row = {"id": identifier, "name": data["Name"], "nameEn": data.get("Name_en", ""),
               "nameE7": record["e7Name"], "aliases": record["aliases"], "job": data["Job"],
               "star": data["Star"], "statuses": [s["ID"] for s in statuses],
               "relatedRoles": data["RelatedRole"], "sourceGaps": record["sourceGaps"]}
        rows.append({**row, "avatar": avatar, "detail": detail})
        png = (assets / "羁绊/图鉴" / record["filename"]).read_bytes()
        if len(png) != record["size"] or digest(png) != record["sha256"]:
            raise ValueError("Finished PNG changed: " + identifier)
        with Image.open(io.BytesIO(png)) as finished:
            if finished.format != "PNG" or finished.size != (record["width"], record["height"]):
                raise ValueError("PNG dimensions mismatch: " + identifier)
        cards.append({**row, "image": {**put(png, ".png", "cards/bonds/"),
                                       "width": record["width"], "height": record["height"]}})
    for state in sorted(states.values(), key=lambda s: s["id"]):
        if state["tone"] in ui["status_filters"]:
            ui["status_filters"][state["tone"]].append({"id": state["id"], "name": state["name"]})
    index = put(encoded({"schema": 1, "bonds": rows, "search": build_search(rows)}))
    shared = put(encoded({"schema": 1, "translations": ui, "files": list(shared_files.values())}))
    latest = {"schema": 1, "kind": "lucima-encyclopedia-bonds", "renderer": 1,
              "version": version, "index": index, "ui": shared}
    raw = encoded(latest)
    history = output / "bonds/versions" / (version + ".json")
    if history.exists() and history.read_bytes() != raw:
        raise ValueError("Bond data version is immutable; choose a new version")
    atomic_write(history, raw)
    atomic_write(output / "bonds/latest.json", raw)
    card_index = {"schema": 1, "kind": "lucima-encyclopedia-bond-cards", "version": version,
                  "count": len(cards), "bonds": cards, "search": build_search(cards)}
    index_path = "indexes/" + version + ".json"
    raw = encoded(card_index)
    card_history = output / "cards/bonds" / index_path
    if card_history.exists() and card_history.read_bytes() != raw:
        raise ValueError("Finished bond card version is immutable; choose a new version")
    atomic_write(card_history, raw)
    atomic_write(output / "cards/bonds/manifest.json", encoded({
        "schema": 1, "kind": card_index["kind"], "version": version, "baseUrl": "./", "count": len(cards),
        "index": {"path": index_path, "sha256": digest(raw), "size": len(raw)}}))
    release = collect_bond_release(output)
    save_plan(release, output / ".bond-release-plan.json")
    return {"version": version, "bonds": len(rows), "cards": len(cards),
            "indexBytes": index["size"], "uiBytes": shared["size"],
            "files": len(release.files), "bytes": sum(f.size for f in release.files)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ark2", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "releases/encyclopedia")
    parser.add_argument("--version", required=True)
    parser.add_argument("--sync-template", action="store_true", help="Update the local approved skin explicitly")
    args = parser.parse_args()
    if args.sync_template:
        sync_template(args.ark2)
    print(json.dumps(build(args.ark2.resolve(), args.output.resolve(), args.version), ensure_ascii=False))


if __name__ == "__main__":
    main()
