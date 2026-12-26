"""由魔方四角光纹生成 Windows、Android 和 Web 图标。

运行 python tools/gen_icons.py。仅重绘图标需要 Pillow、Playwright 和 Edge。
矢量与小尺寸加粗版来自 ark_auto_intro，正常打包直接使用仓库内的图标。
"""

from base64 import b64decode
from io import BytesIO
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "android/app/src/main/res"
SIZES = (16, 24, 32, 48, 64, 128, 256)
DENSITIES = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
# Centred, 1000-unit artboard. One ray, repeated four times. Keep the dark central gap.
RAY = (
    "M-319 -283 C-337 -321 -321 -337 -283 -319 "
    "C-226 -293 -161 -226 -111 -163 "
    "Q-93 -140 -113 -120 L-120 -113 Q-140 -93 -163 -111 "
    "C-226 -161 -293 -226 -319 -283 Z"
)
FINE = (
    "M-335 -279 C-351 -334 -334 -351 -279 -335 "
    "C-213 -307 -153 -233 -105 -173 Q-81 -143 -109 -115 "
    "L-115 -109 Q-143 -81 -173 -105 C-233 -153 -307 -213 -335 -279 Z"
)
TILE = (
    "M0 -497 C238 -497 345 -497 422 -421 C497 -345 497 -238 497 0 "
    "C497 238 497 345 422 421 C345 497 238 497 0 497 "
    "C-238 497 -345 497 -422 421 C-497 345 -497 238 -497 0 "
    "C-497 -238 -497 -345 -422 -421 C-345 -497 -238 -497 0 -497Z"
)
DEFS = """
 <linearGradient id="gunmetal" x1=".18" y1="0" x2=".59" y2="1">
   <stop stop-color="#514c60"/><stop offset=".16" stop-color="#2b283e"/>
   <stop offset=".53" stop-color="#191627"/><stop offset=".84" stop-color="#171626"/>
   <stop offset="1" stop-color="#2d2b44"/>
 </linearGradient>
 <linearGradient id="chamfer" x1=".21" y1="0" x2=".62" y2="1">
   <stop stop-color="#ffecdd"/><stop offset=".12" stop-color="#8f8496"/>
   <stop offset=".33" stop-color="#393344"/><stop offset=".68" stop-color="#100d1e"/>
   <stop offset=".9" stop-color="#514267"/><stop offset="1" stop-color="#a39bcf"/>
 </linearGradient>
 <radialGradient id="bounce" r=".76" cx=".48" cy=".43">
   <stop stop-color="#e33d89" stop-opacity=".065"/><stop offset=".55" stop-color="#ed297b" stop-opacity=".09"/>
   <stop offset="1" stop-color="#552349" stop-opacity="0"/>
 </radialGradient>
 <linearGradient id="light" x1=".14" y1=".08" x2="1" y2=".95">
   <stop stop-color="#ff72ad"/><stop offset=".24" stop-color="#ff4091"/>
   <stop offset=".6" stop-color="#ff529e"/><stop offset="1" stop-color="#ff94c4"/>
 </linearGradient>
 <linearGradient id="glaze" x1=".6" x2=".23" y1="0" y2=".89">
   <stop stop-color="#fffcfa" stop-opacity=".48"/><stop offset=".36" stop-color="#ffeeff" stop-opacity="0"/>
   <stop offset=".65" stop-color="#ffc1ec" stop-opacity="0"/><stop offset="1" stop-color="#ffd6fa" stop-opacity=".38"/>
 </linearGradient>
 <filter id="broad" x="-.55" y="-.55" width="2.1" height="2.1" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="56"/></filter>
 <filter id="bloom" x="-.25" y="-.25" width="1.5" height="1.5" color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="12"/></filter>
"""


def strokes(shape, props=""):
    return "".join(f'<path d="{shape}" transform="rotate({i * 90})" {props}/>' for i in range(4))


def vector(variant="app", fine=False):
    ray = FINE if fine else RAY
    circle = variant == "round"
    full = variant == "background"
    body = ""
    if variant != "foreground":
        tile = (
            '<rect x="-501" y="-501" width="1002" height="1002"'
            if full
            else '<circle r="497"'
            if circle
            else f'<path d="{TILE}"'
        )
        skin = tile + ' fill="url(#gunmetal)"/>'
        if not full:
            body += tile + ' fill="url(#chamfer)"/>'
            body += f'<g transform="scale({0.956 if fine else 0.976})">' + skin + "</g>"
        else:
            body += skin
        body += tile + ' fill="url(#bounce)"/>'
    if not full:
        # Android adaptive launcher masks: keep even the tips inside a 66dp disc.
        ratio = 0.656 if variant == "foreground" else 0.948 if circle else 1.0
        body += f'<g transform="scale({ratio})">'
        if variant != "foreground":
            body += (
                '<g transform="translate(0 8)" stroke="#100a1a" stroke-width="20">' + strokes(ray) + "</g>"
            )
        body += '<g fill="#fd176d" opacity=".46" filter="url(#broad)">' + strokes(ray) + "</g>"
        body += '<g fill="#ff2167" opacity=".72" filter="url(#bloom)">' + strokes(ray) + "</g>"
        body += strokes(ray, 'fill="url(#light)" stroke="url(#glaze)" stroke-width="6"')
        body += "</g>"
    defs = "<defs>" + DEFS + "</defs>"
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-500 -500 1000 1000" width="1024" height="1024">'
        "<title>LucimaTools</title>" + defs + body + "</svg>\n"
    )


def render(page, markup, size):
    data = page.evaluate(
        """async ([svg,n])=>{
        const image=new Image();
        image.src="data:image/svg+xml;charset=utf-8,"+encodeURIComponent(svg);
        await image.decode();
        const canvas=document.createElement("canvas");
        canvas.width=canvas.height=n;
        canvas.getContext("2d").drawImage(image,0,0,n,n);
        return canvas.toDataURL().split(",")[1];
    }""",
        [markup, size],
    )
    return Image.open(BytesIO(b64decode(data))).convert("RGBA")


def save(img, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, compress_level=9)


def resized(im, side):
    return im.resize((side, side), Image.Resampling.LANCZOS)


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        tile = render(page, vector(), 2048)
        tiny = render(page, vector(fine=True), 512)
        rounded = render(page, vector("round"), 1024)
        fg = render(page, vector("foreground"), 1296)
        bg = render(page, vector("background"), 1296)
        browser.close()

    save(resized(tile, 512), ROOT / "assets/app-icon.png")
    save(resized(tile, 256), ROOT / "frontend/intro/brand/lucima.png")
    # The two smallest Windows sizes have thicker rays to preserve the central gap.
    frames = [resized(tiny if side <= 24 else tile, side) for side in SIZES]
    frames[-1].save(ROOT / "desktop/app.ico", append_images=frames[:-1], sizes=[(s, s) for s in SIZES])
    for density, size in DENSITIES.items():
        path = RES / ("mipmap-" + density)
        save(resized(tile, size), path / "ic_launcher.png")
        save(resized(rounded, size), path / "ic_launcher_round.png")
        save(resized(fg, size * 9 // 4), path / "ic_launcher_foreground.png")
        save(resized(bg, size * 9 // 4), path / "ic_launcher_background.png")


if __name__ == "__main__":
    main()
