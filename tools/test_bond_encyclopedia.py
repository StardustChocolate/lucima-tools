"""Bond regressions: lazy/offline data, collection isolation and mobile rendering."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.encyclopedia import Encyclopedia, EncyclopediaError, encoded
from build_bond_encyclopedia import compatible_bond_css, rich_nodes, sync_template
from bond_encyclopedia_release import collect_bond_release
from encyclopedia_release import load_plan, save_plan


class Fixture:
    def __init__(self, root):
        self.root, self.remote, self.requests = root, {}, []
        self.now, self.offline = 10000, False
        self.publish("v1")
        self.service = self.instance()

    def instance(self):
        return Encyclopedia(self.root, "https://example.test/bonds/latest.json", self.get,
                            lambda: self.now, collection="bonds")

    def put(self, data, suffix=".json"):
        import hashlib
        sha = hashlib.sha256(data).hexdigest()
        path = "objects/" + sha + suffix
        self.remote[path] = data
        return {"path": path, "sha256": sha, "size": len(data)}

    def publish(self, version, identifier="A0001", kind="lucima-encyclopedia-bonds"):
        icon = self.put(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="), ".png")
        self.icon = icon
        path = icon["path"]
        self.bond = {"ID": identifier, "NAME": "驰骋的快感", "NAME_EN": "", "Star": 5, "Job": "Defender", "JobName": "重装",
                     "Aliases": ["复活甲"], "Name_e7": "神圣牺牲", "RelatedRole": ["H007"], "Portrait": path, "JobIcon": path,
                     "Stats": [{"label": "攻击", "base": "13", "max": "169", "icon": path},
                               {"label": "生命", "base": "102", "max": "1326", "icon": path}],
                     "Skill": ["死亡时，有 ", {"tag": "b", "classes": ["v"], "children": ["[50%-100%]"]}, " 机率使自身复活。"],
                     "Scaling": [], "Statuses": [], "Story": "", "SourceGaps": ["story"], "CardVersion": version}
        detail = self.put(encoded({"schema": 1, "bond": self.bond, "media": {path: icon}}))
        rows = [{"id": identifier, "name": "驰骋的快感", "nameE7": "神圣牺牲", "aliases": ["复活甲"], "star": 5,
                 "job": "Defender", "avatar": icon, "detail": detail, "statuses": []}]
        from encyclopedia_search import build_search
        index = self.put(encoded({"schema": 1, "bonds": rows, "search": build_search(rows)}))
        ui = self.put(encoded({"schema": 1, "translations": {"status_filters": {"buff": [], "debuff": []}}, "files": []}))
        self.remote["latest.json"] = encoded({"schema": 1, "kind": kind, "renderer": 1, "version": version, "index": index, "ui": ui})

    def get(self, url, headers, limit):
        path = url.split("/bonds/", 1)[1]
        self.requests.append(path)
        if self.offline:
            raise httpx.ConnectError("offline")
        return 200, {}, self.remote[path]


class BondCloudTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixture = Fixture(Path(self.temp.name))

    def test_list_detail_and_image_download_independently_then_survive_offline_restart(self):
        f = self.fixture
        catalog = f.service.check()
        self.assertEqual(len(f.requests), 3)
        self.assertIn("/bonds/objects/", catalog["bonds"][0]["avatar"])
        self.assertEqual(catalog["search"]["aliases"]["神圣牺牲"], ["A0001"])
        detail = f.service.detail("v1", "A0001")
        self.assertEqual(len(f.requests), 4)
        self.assertTrue(detail["bond"]["Portrait"].startswith("/api/encyclopedia/bonds/objects/"))
        f.service.object(Path(f.icon["path"]).name)
        f.offline = True
        restored = f.instance()
        before = len(f.requests)
        self.assertTrue(restored.catalog()["available"])
        restored.detail("v1", "A0001")
        restored.object(Path(f.icon["path"]).name)
        self.assertEqual(len(f.requests), before)

    def test_bad_collection_or_excluded_id_cannot_replace_cached_version(self):
        f = self.fixture
        f.service.check()
        for identifier, kind in [("H007", "lucima-encyclopedia-bonds"), ("A9999", "lucima-encyclopedia-bonds"), ("A0001", "lucima-encyclopedia")]:
            f.now += 4000
            f.publish("v2", identifier, kind)
            self.assertEqual(f.service.check()["version"], "v1")
        with self.assertRaises(EncyclopediaError):
            f.service.detail("v1", "H007")

    def test_new_version_preserves_historical_detail_and_uses_separate_cache(self):
        f = self.fixture
        f.service.check()
        f.service.detail("v1", "A0001")
        f.now += 4000
        f.publish("v2", "Carnival006")
        self.assertEqual(f.service.check()["version"], "v2")
        self.assertEqual(f.service.detail("v1", "A0001")["bond"]["ID"], "A0001")
        self.assertEqual(f.service.detail("v2", "Carnival006")["bond"]["ID"], "Carnival006")
        with patch("backend.encyclopedia.config.data_dir", return_value=f.root):
            characters, bonds = Encyclopedia(), Encyclopedia(collection="bonds")
            self.assertNotEqual(characters.root, bonds.root)
        with patch("backend.encyclopedia.resource_config", return_value={"manifestUrl": "https://example.test/encyclopedia/manifest.json"}):
            self.assertEqual(bonds._location(), "https://example.test/encyclopedia/bonds/latest.json")

    def test_publication_plan_is_confined_to_bonds_and_rejects_changed_objects(self):
        f, pool = self.fixture, self.fixture.root / "publication"
        for path, raw in f.remote.items():
            target = pool / "bonds" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        (pool / "bonds/versions").mkdir()
        (pool / "bonds/versions/v1.json").write_bytes(f.remote["latest.json"])
        image = f.icon
        target = pool / "cards/bonds" / image["path"]
        target.parent.mkdir(parents=True)
        target.write_bytes(f.remote[image["path"]])
        card_index = encoded({"schema": 1, "kind": "lucima-encyclopedia-bond-cards", "version": "v1", "count": 1,
                              "bonds": [{"id": "A0001", "image": image}]})
        import hashlib
        target = pool / "cards/bonds/indexes/v1.json"
        target.parent.mkdir()
        target.write_bytes(card_index)
        (pool / "cards/bonds/manifest.json").write_bytes(encoded({"schema": 1, "kind": "lucima-encyclopedia-bond-cards", "version": "v1", "count": 1,
            "baseUrl": "./", "index": {"path": "indexes/v1.json", "size": len(card_index), "sha256": hashlib.sha256(card_index).hexdigest()}}))
        release = collect_bond_release(pool)
        plan = pool / ".bond-release-plan.json"
        save_plan(release, plan)
        self.assertEqual(load_plan(pool, plan).document(), release.document())
        self.assertEqual([f.path for f in release.entries], ["cards/bonds/manifest.json", "bonds/latest.json"])
        self.assertTrue(all(f.path.startswith(("bonds/", "cards/bonds/")) for f in release.files))
        (pool / "cards/bonds" / image["path"]).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            load_plan(pool, plan)


class BondStyleTests(unittest.TestCase):
    def test_template_resync_preserves_webview_compatible_colors(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "ark2/tools/bond_cards/card.html"
            source.parent.mkdir(parents=True)
            (root / "frontend").mkdir()
            source.write_text('''<style>.card{background:color-mix(in srgb,var(--c) 8%,#070a0c)}
                .frame{border:2px solid color-mix(in srgb,var(--c) 78%,#fff)}
                .box{background:color-mix(in srgb,var(--c) 6%,transparent)}</style>
                <div class="card"><div class="frame"></div><div class="box"></div></div>''', encoding="utf-8")
            with patch("build_bond_encyclopedia.ROOT", root):
                sync_template(root / "ark2")
            css = (root / "frontend/encyclopedia-bond.css").read_text(encoding="utf-8")
            self.assertIn("--c-mix-070a0c-8:rgb(26.84,25.2,18.8)", css)
            self.assertIn('data-star="4"', css)
            self.assertIn('data-star="3"', css)
            self.assertIn("rgba(var(--c-rgb),0.06)", css)
            self.assertNotIn("color-mix(", css.split("*/", 2)[-1])

    def test_new_unsupported_color_formula_requires_explicit_adaptation(self):
        with self.assertRaises(ValueError):
            compatible_bond_css(".box{background:color-mix(in oklch,red,blue)}")


class BondUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True, ignore_default_args=["--hide-scrollbars"])

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixture = Fixture(Path(self.temp.name))
        self.page = self.browser.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=1)
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        source = BeautifulSoup((ROOT / "frontend/index.html").read_text(encoding="utf-8"), "html.parser")
        self.document = '<!doctype html><html data-theme="dark"><head><meta charset="utf-8"><link rel="stylesheet" href="/static/style.css"><link rel="stylesheet" href="/static/encyclopedia-bond.css"></head><body><main id="content"><section id="section-toolbox" class="active">' + str(source.select_one("#encyclopediaPage")) + str(source.select_one("#encyclopediaDetailPage")) + '</section></main>' + str(source.select_one("#encyclopediaStatusModal")) + '</body></html>'
        self.page.route("http://test.local/**", self.route)
        self.page.goto("http://test.local/")
        for name in ("encyclopedia-data.js", "encyclopedia-bond-template.js", "encyclopedia-bond.js", "encyclopedia-export.js"):
            self.page.add_script_tag(path=str(ROOT / "frontend" / name))
        app = (ROOT / "frontend/app.js").read_text(encoding="utf-8")
        snippet = app[app.index("const ENCYCLOPEDIA_ALL_ICON ="):app.index("function showToolboxPage(")]
        self.page.add_script_tag(content='''const $ = id => document.getElementById(id);
          const frontendStorageGet = () => null, frontendStorageSet = () => {}, runtimePlatform = 'web';
          function showToolboxHome() {} function showMessageToast() {}
        ''' + snippet)
        self.page.evaluate("""async () => {
          const real = LucimaEncyclopediaData;
          window.LucimaEncyclopediaData = {...real, forCollection: kind => kind === 'bonds' ? real.forCollection(kind) : {
            catalog: async () => ({available:true, version:'char-v1', characters:[{id:'H001',name:'角色',job:'Defender',star:5}],ui:{}}),
            check: async () => ({available:true, version:'char-v1', characters:[{id:'H001',name:'角色',job:'Defender',star:5}],ui:{}})
          }};
          document.getElementById('encyclopediaPage').classList.remove('hidden'); await initEncyclopedia();
          await switchEncyclopediaCollection('bonds');
        }""")

    def route(self, route):
        url = urlsplit(route.request.url)
        path = unquote(url.path)
        if path == "/":
            route.fulfill(body=self.document, content_type="text/html")
        elif path.startswith("/api/encyclopedia/bonds/"):
            action = path.removeprefix("/api/encyclopedia/bonds/")
            service = self.fixture.service
            if action == "catalog":
                route.fulfill(json=service.catalog())
            elif action == "check":
                route.fulfill(json=service.check(force=True))
            elif action == "detail":
                query = parse_qs(url.query)
                route.fulfill(json=service.detail(query["version"][0], query["id"][0]))
            elif action.startswith("objects/"):
                raw, mime = service.object(action.removeprefix("objects/"))
                route.fulfill(body=raw, content_type=mime)
            else:
                route.fulfill(status=404)
        else:
            import mimetypes
            file = ROOT / ("frontend/" + path.removeprefix("/static/") if path.startswith("/static/") else path.lstrip("/"))
            if file.is_file():
                route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file)[0] or "application/octet-stream")
            else:
                route.fulfill(status=404)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_search_pinyin_e7_filters_and_collection_selections_are_independent(self):
        page = self.page
        for term in ("fuhuojia", "神圣牺牲", "A0001"):
            page.locator("#encyclopediaSearchInput").fill(term)
            page.wait_for_timeout(140)
            self.assertEqual(page.locator("#encyclopediaResultCount").inner_text(), "1")
        page.locator('[data-encyclopedia-filter="job"][data-value="Other"]').click()
        self.assertEqual(page.locator("#encyclopediaResultCount").inner_text(), "0")
        page.locator('[data-encyclopedia-collection="characters"]').click()
        page.wait_for_function("ENCYCLOPEDIA_STATE.collection === 'characters' && ENCYCLOPEDIA_STATE.index?.[0].id === 'H001'")
        self.assertEqual(page.locator("#encyclopediaSearchInput").input_value(), "")
        page.locator('[data-encyclopedia-collection="bonds"]').click()
        page.wait_for_function("ENCYCLOPEDIA_STATE.collection === 'bonds' && ENCYCLOPEDIA_STATE.index?.[0].id === 'A0001'")
        self.assertEqual(page.locator("#encyclopediaSearchInput").input_value(), "A0001")
        self.assertEqual(page.locator("#encyclopediaResultCount").inner_text(), "0")
        result = page.evaluate("""async () => ({ids:(await loadEncyclopediaIndex({collection:'characters'})).map(row=>row.id), current:ENCYCLOPEDIA_STATE.index[0].id})""")
        self.assertEqual(result, {"ids": ["H001"], "current": "A0001"})

    def test_mobile_detail_and_png_export_keep_local_template_and_omit_dynamic_controls(self):
        page = self.page
        page.locator('[data-encyclopedia-character="A0001"]').click()
        page.wait_for_function("!!encyclopediaArchiveViewState().renderer")
        page.evaluate("encyclopediaArchiveViewState().renderer.ready")
        self.assertFalse(page.locator(".encyclopedia-mode").is_visible())
        self.assertTrue(page.locator("#encyclopediaSaveImage").is_enabled())
        self.assertEqual(page.locator(".encyclopedia-bond .bond-aliases").inner_text(), "别名：复活甲")
        self.assertEqual(page.locator(".encyclopedia-bond .story").inner_text(), "暂无资料")
        self.assertEqual(page.locator(".encyclopedia-bond").evaluate("node => node.offsetWidth"), 1000)
        samples = page.evaluate("""async () => {
          const a=[]; for(let i=0;i<8;i++){await new Promise(requestAnimationFrame);const v=encyclopediaArchiveViewState();a.push([v.scale,v.viewport.scrollWidth,v.viewport.clientWidth]);}return a;
        }""")
        self.assertEqual(len({tuple(row) for row in samples}), 1)
        exported = page.evaluate("""async () => {
          const entry=ENCYCLOPEDIA_STATE.index[0], data=await loadEncyclopediaDetail(entry);
          const result=await LucimaEncyclopediaExport.render({entry,data,version:'v1',collection:'bonds',fetchResource:encyclopediaFetch});
          return {width:result.width,height:result.height,signature:atob(result.pngBase64).slice(1,4)};
        }""")
        self.assertEqual(exported["width"], 1000)
        self.assertGreater(exported["height"], 600)
        self.assertEqual(exported["signature"], "PNG")

    def test_rich_text_rejects_executable_nodes(self):
        with self.assertRaises(ValueError):
            rich_nodes(BeautifulSoup('<div><img src="x" onerror="alert(1)"></div>', "html.parser").div)
        message = self.page.evaluate("""() => {
          const host=document.createElement('div');try{LucimaBondCard.mount({host,data:{Star:5,NAME:'x',ID:'A0001',Stats:[{},{}],Skill:[{tag:'script',classes:[],children:['alert(1)']}]}})}catch(e){return e.message}
        }""")
        self.assertEqual(message, "羁绊正文格式无效")

    def test_stat_values_share_row_center_across_fonts_zoom_and_orientation(self):
        page = self.page
        page.locator('[data-encyclopedia-character="A0001"]').click()
        page.wait_for_function("!!encyclopediaArchiveViewState().renderer")
        page.evaluate("encyclopediaArchiveViewState().renderer.ready")
        for width, height in ((390, 844), (844, 390)):
            page.set_viewport_size({"width": width, "height": height})
            for font in ('"Bahnschrift", "Segoe UI", sans-serif', "Arial, sans-serif", "serif"):
                for zoom in ("reset", "in"):
                    with self.subTest(viewport=(width, height), font=font, zoom=zoom):
                        rows = page.evaluate("""async ({font, zoom}) => {
                            const card=encyclopediaArchiveViewState().renderer.card;
                            for(const node of card.querySelectorAll('.stat b')) node.style.fontFamily=font;
                            setEncyclopediaZoom('reset');
                            if(zoom === 'in') setEncyclopediaZoom('in');
                            await new Promise(requestAnimationFrame);
                            await new Promise(requestAnimationFrame);
                            return [...card.querySelectorAll('.stat')].map(row => {
                                const rect=row.getBoundingClientRect();
                                return {center:rect.top+rect.height/2,
                                    parts:[...row.children].map(node => {
                                        const box=node.getBoundingClientRect();
                                        return {kind:node.tagName, center:box.top+box.height/2};
                                    })};
                            });
                        }""", {"font": font, "zoom": zoom})
                        for row in rows:
                            for part in row["parts"]:
                                self.assertAlmostEqual(part["center"], row["center"], delta=0.05,
                                                       msg=f'{part["kind"]} is offset from its stat row')

    def test_legacy_webview_retains_background_frame_and_png_for_all_rarities(self):
        page = self.page
        # Make every modern color-mix expression invalid, as on old WebViews.
        css = (ROOT / "frontend/encyclopedia-bond.css").read_text(encoding="utf-8")
        page.route("http://test.local/static/encyclopedia-bond.css?legacy-colors",
                   lambda route: route.fulfill(body=css.replace("color-mix(", "unsupported-color-mix("), content_type="text/css"))
        page.evaluate("""() => new Promise((resolve, reject) => {
            const link = document.querySelector('link[href*="encyclopedia-bond.css"]');
            link.onload = resolve; link.onerror = reject;
            link.href = '/static/encyclopedia-bond.css?legacy-colors';
        })""")
        page.locator('[data-encyclopedia-character="A0001"]').click()
        page.wait_for_function("!!encyclopediaArchiveViewState().renderer")
        page.evaluate("encyclopediaArchiveViewState().renderer.ready")
        results = page.evaluate("""async () => {
            const entry = ENCYCLOPEDIA_STATE.index[0], data = await loadEncyclopediaDetail(entry);
            const results = [], host = document.createElement('div');
            host.style.cssText = 'position:absolute;left:-20000px;top:0;width:1000px';
            document.body.append(host);
            try {
                for (const star of [5, 4, 3]) {
                    const themed = {...data, Star:star};
                    const renderer = LucimaBondCard.mount({host, data:themed, version:'v1', fetchResource:encyclopediaFetch});
                    await renderer.ready;
                    const card = renderer.card, frame = getComputedStyle(card.querySelector('.frame'));
                    const row = {star, background:getComputedStyle(card).backgroundImage,
                        border:frame.borderTopWidth, shadow:frame.boxShadow,
                        notch:getComputedStyle(card.querySelector('.notch')).backgroundColor,
                        mark:getComputedStyle(card.querySelector('.mark')).webkitTextStrokeWidth};
                    renderer.dispose();
                    const exported = await LucimaEncyclopediaExport.render({entry, data:themed, version:'v1',
                        collection:'bonds', fetchResource:encyclopediaFetch});
                    const image = new Image(); image.src = 'data:image/png;base64,' + exported.pngBase64;
                    await image.decode();
                    const canvas = document.createElement('canvas'); canvas.width=image.width; canvas.height=image.height;
                    const ctx=canvas.getContext('2d');ctx.drawImage(image,0,0);
                    row.pngAlpha=ctx.getImageData(500,300,1,1).data[3];
                    row.width=exported.width;
                    results.push(row);
                }
                return results;
            } finally { host.remove(); }
        }""")
        for result in results:
            with self.subTest(star=result["star"]):
                self.assertIn("radial-gradient", result["background"])
                self.assertEqual(result["border"], "2px")
                self.assertNotEqual(result["shadow"], "none")
                self.assertNotEqual(result["notch"], "rgba(0, 0, 0, 0)")
                self.assertEqual(result["mark"], "1.5px")
                self.assertEqual(result["pngAlpha"], 255)
                self.assertEqual(result["width"], 1000)

    def test_delayed_character_check_cannot_replace_selected_bond_catalog(self):
        result = self.page.evaluate("""async () => {
          const original = LucimaEncyclopediaData;
          let finish;
          const client = {catalog:async()=>({available:true,version:'char-v1',characters:[{id:'H001',name:'角色'}],ui:{}}),
            check:()=>new Promise(resolve=>{finish=resolve})};
          window.LucimaEncyclopediaData={...original,forCollection:kind=>kind==='characters'?client:original.forCollection(kind)};
          await switchEncyclopediaCollection('characters');
          const old=encyclopediaCheckPending;
          await switchEncyclopediaCollection('bonds');
          finish({available:true,version:'late-char-v2',characters:[{id:'H002',name:'迟到'}],ui:{}});
          await old;
          return {collection:ENCYCLOPEDIA_STATE.collection,version:ENCYCLOPEDIA_STATE.version,id:ENCYCLOPEDIA_STATE.index[0].id};
        }""")
        self.assertEqual(result, {"collection": "bonds", "version": "v1", "id": "A0001"})


if __name__ == "__main__":
    unittest.main()
