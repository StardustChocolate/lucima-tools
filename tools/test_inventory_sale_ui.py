"""Offline browser coverage for the inventory sale confirmation and account boundaries."""
import mimetypes
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://sale-test.invalid"
SPECIALS = ["A0022", "A0019"]
PREVIEW = {"count": 2, "confirmation": "preview-1",
           "groups": [{"name": "示例", "owned": 4, "kept": 2, "count": 2}],
           "rewards": [{"staticID": "1", "name": "金币", "count": 4200}]}


class InventorySaleUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.errors, self.sales = [], []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.context.route("**/*", self.serve)
        self.page.goto(ORIGIN, wait_until="domcontentloaded", timeout=30000)
        self.page.wait_for_function("typeof enterApp === 'function' && updateStartupReady")
        self.page.evaluate("""async () => {
            for (const account of ['first', 'second']) rememberAccount({account, status:{name:account}});
            activeAccount='first'; enterApp(); await loadTasks(); showSection('toolbox'); showToolboxPage('sale');
        }""")
        self.submit = self.page.locator("#inventorySaleSubmit")
        self.star = self.page.locator('#inventorySaleStars button[data-value="3"]')
        self.five = self.page.locator('#inventorySaleStars button[data-value="5"]')
        self.smart = self.page.get_by_role("switch", name="智能保留 SSS")
        self.chosen = self.page.locator("#inventorySaleSpecials")
        self.choose = self.page.get_by_role("button", name="选择特殊保留羁绊")
        self.picker = self.page.get_by_role("dialog", name="特殊保留")

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def serve(self, route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(ORIGIN).netloc:
            return route.abort()
        path = url.path
        if path.startswith("/api/"):
            if path == "/api/inventory-sale/sell":
                self.sales.append(route.request.post_data_json)
            responses = {
                "/api/accounts": {"accounts": []}, "/api/preferences": {"settings": {}},
                "/api/config": {"platform": "windows"}, "/api/tasks": {"toggle": [], "manual": []},
                "/api/update/status": {"testServer": True}, "/api/resources/status": {"phase": "ready"},
                "/api/logs/auto": {"entries": [], "logSeq": 0}, "/api/status": {"status": {}},
                "/api/equipment-sale/preview": {"items": []}, "/api/inventory-sale/preview": PREVIEW,
                "/api/inventory-sale/sell": {"detail": "已完成"},
            }
            return route.fulfill(json=responses.get(path, {}))
        file = (ROOT / "frontend/index.html" if path == "/" else
                ROOT / "frontend" / path.removeprefix("/static/") if path.startswith("/static/") else
                ROOT / path.lstrip("/"))
        if not file.resolve().is_relative_to(ROOT) or not file.is_file():
            return route.abort()
        route.fulfill(path=file, content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream")

    def select_kind(self, kind):
        self.page.locator(f'[data-sale-kind="{kind}"]').click()

    def test_confirmed_batch_matches_visible_kind_rule_and_token(self):
        with self.page.expect_request("**/api/inventory-sale/preview") as req:
            self.select_kind("role")
        self.assertEqual(req.value.post_data_json["rule"], {"stars": [3, 4], "smartKeepSSS": True})
        expect(self.page.locator("#inventorySaleStarLabel")).to_have_text("初始星级")
        expect(self.page.locator("#inventorySaleStars button.active")).to_have_count(2)
        expect(self.page.locator("#inventorySaleElementRow")).to_have_count(0)
        expect(self.five).to_be_disabled()
        expect(self.smart).to_be_checked()
        expect(self.page.locator("#inventorySaleKeep")).to_have_count(0)
        expect(self.page.locator("#inventorySaleSpecialRow")).to_be_hidden()
        self.star.click()
        self.page.locator("#inventorySaleSmartLabel").click()
        expect(self.smart).not_to_be_checked()
        expect(self.page.locator("#inventorySaleSmartHint")).to_have_text("同名团员至少保留一名。")
        self.submit.click()
        expect(self.page.locator("#confirmDetails")).to_contain_text("持有 4 · 保留 2 · 传送 2")
        self.page.locator(".confirm-cancel").click()
        with self.page.expect_request("**/api/inventory-sale/preview") as req:
            self.select_kind("artifact")
        self.assertEqual(req.value.post_data_json["rule"],
                         {"stars": [3, 4], "smartKeepMax": True, "protectedArtifacts": ["A0022"]})
        expect(self.five).to_be_disabled()
        expect(self.page.get_by_role("switch", name="智能保留满破")).to_be_checked()
        expect(self.chosen).to_have_text("初次的悸动")
        self.star.click()
        self.page.locator("#inventorySaleSmartLabel").click()
        expect(self.page.locator("#inventorySaleSmartHint")).to_have_text("同名羁绊至少保留一张。")
        self.choose.click()
        self.picker.get_by_role("checkbox", name="初次的悸动").click()
        self.picker.get_by_role("button", name="确认").click()
        expect(self.chosen).to_have_text("未选择")
        self.submit.click()
        self.page.locator("#confirmAction").click()
        expect(self.submit).to_be_enabled()
        self.assertEqual(self.sales, [{"account": "first", "kind": "artifact", "confirmation": "preview-1",
                                      "rule": {"stars": [4], "smartKeepMax": False, "protectedArtifacts": []}}])
        self.select_kind("role")
        expect(self.smart).not_to_be_checked()
        self.select_kind("artifact")
        expect(self.chosen).to_have_text("未选择")
        self.page.evaluate("activeAccount='second'; window.dispatchEvent(new CustomEvent('lucima:account-change'))")
        expect(self.chosen).to_have_text("初次的悸动")
        expect(self.page.get_by_role("switch", name="智能保留满破")).to_be_checked()

    def test_special_picker_shows_portraits_and_persists_both_selected(self):
        self.select_kind("artifact")
        self.page.set_viewport_size({"width": 320, "height": 700})
        self.choose.click()
        expect(self.picker.get_by_role("checkbox", name="初次的悸动")).to_be_checked()
        expect(self.picker.get_by_role("checkbox", name="催促的回眸")).not_to_be_checked()
        for sid in SPECIALS:
            portrait = self.picker.locator(f'img[src$="/{sid}.webp"]')
            expect(portrait).to_be_visible()
            self.assertTrue(portrait.evaluate("async img => { await img.decode(); return img.naturalWidth > 0; }"))
        self.assertTrue(self.picker.evaluate("el => el.scrollWidth <= el.clientWidth"))
        self.picker.get_by_role("checkbox", name="催促的回眸").click()
        with self.page.expect_request("**/api/inventory-sale/preview") as req:
            self.picker.get_by_role("button", name="确认").click()
        self.assertEqual(req.value.post_data_json["rule"]["protectedArtifacts"], SPECIALS)
        expect(self.picker).to_be_hidden()
        for width in [320, 390, 1100]:
            self.page.set_viewport_size({"width": width, "height": 800})
            self.assertTrue(self.page.locator("#saleInventoryPanel").evaluate(
                "el => el.scrollWidth <= el.clientWidth"), f"Overflow at {width}px")
            cards = self.chosen.locator(".sale-special-chip")
            button, geometry = cards.evaluate_all("""cards => {
                const rect = node => node.getBoundingClientRect().toJSON();
                return [rect(document.getElementById('inventorySaleSpecialButton')), cards.map(card => [
                    rect(card), rect(card.querySelector('img')), rect(card.querySelector('span'))
                ])];
            }""")
            previous_right = 0
            for sid, name, (bounds, icon, caption) in zip(SPECIALS, ["初次的悸动", "催促的回眸"], geometry, strict=True):
                with self.subTest(width=width, bond=name):
                    card = cards.filter(has_text=name)
                    expect(card.locator(f'img[src$="/{sid}.webp"]')).to_be_visible()
                    expect(card.get_by_text(name, exact=True)).to_be_visible()
                    self.assertGreaterEqual(icon["top"], bounds["top"] - 1)
                    self.assertLessEqual(icon["bottom"], caption["top"] + 1)
                    self.assertLessEqual(caption["bottom"], bounds["bottom"] + 1)
                    self.assertAlmostEqual(bounds["top"], button["top"], delta=1)
                    self.assertAlmostEqual(bounds["bottom"], button["bottom"], delta=1)
                    self.assertGreaterEqual(bounds["left"], previous_right)
                    previous_right = bounds["right"]
                    self.assertLessEqual(previous_right, button["left"])
        self.select_kind("role")
        self.select_kind("artifact")
        self.choose.click()
        expect(self.picker.get_by_role("checkbox", checked=True)).to_have_count(2)
        self.picker.get_by_role("checkbox", name="催促的回眸").click()
        self.page.keyboard.press("Escape")
        expect(self.picker).to_be_hidden()
        expect(self.chosen.get_by_text("催促的回眸", exact=True)).to_be_visible()
        self.choose.click()
        self.picker.get_by_role("checkbox", name="初次的悸动").click()
        self.page.mouse.click(1, 1)
        expect(self.picker).to_be_hidden()
        expect(self.chosen).to_have_text("催促的回眸")

    def test_open_picker_discards_draft_when_switching_account_or_page(self):
        self.select_kind("artifact")
        self.choose.click()
        self.picker.get_by_role("checkbox", name="催促的回眸").click()
        self.page.evaluate("activeAccount='second'; window.dispatchEvent(new CustomEvent('lucima:account-change'))")
        expect(self.picker).to_be_hidden()
        expect(self.chosen).to_have_text("初次的悸动")
        self.page.evaluate("activeAccount='first'; window.dispatchEvent(new CustomEvent('lucima:account-change'))")
        expect(self.chosen).to_have_text("初次的悸动")
        self.choose.click()
        self.picker.get_by_role("checkbox", name="催促的回眸").click()
        self.page.evaluate("showSection('logs')")
        expect(self.picker).to_be_hidden()
        self.page.evaluate("showSection('toolbox'); showToolboxPage('sale')")
        self.select_kind("artifact")
        expect(self.chosen).to_have_text("初次的悸动")

    def test_saved_special_choices_survive_default_change(self):
        for version, previous, expected in [(None, ["A0022", "Carnival006", "Carnival012"], ["A0022"]),
                                            (None, ["Carnival012"], []), (None, [], []),
                                            (2, SPECIALS, SPECIALS), (2, ["A0019"], ["A0019"]), (2, [], [])]:
            with self.subTest(version=version, previous=previous):
                self.select_kind("role")
                settings = {"stars": [4], "smartKeepMax": False, "protectedArtifacts": previous}
                if version:
                    settings["protectedArtifactsVersion"] = version
                self.page.evaluate("""settings => frontendStorageSet('ark_inventory_sale::artifact::first',
                    JSON.stringify(settings))""", settings)
                with self.page.expect_request("**/api/inventory-sale/preview") as req:
                    self.select_kind("artifact")
                self.assertEqual(req.value.post_data_json["rule"],
                                 {"stars": [4], "smartKeepMax": False, "protectedArtifacts": expected})
                expect(self.chosen.locator("img")).to_have_count(len(expected))

    def test_legacy_elements_five_stars_and_keep_count_are_removed(self):
        self.page.evaluate("""() => {
            for (const kind of ['role', 'artifact']) {
                frontendStorageSet('ark_inventory_sale::' + kind + '::first',
                                   JSON.stringify({stars:[4,5],keep:7,elements:['Fire']}));
            }
        }""")
        for kind in ["role", "artifact"]:
            with self.subTest(kind=kind):
                with self.page.expect_request("**/api/inventory-sale/preview") as req:
                    self.select_kind(kind)
                rule = req.value.post_data_json["rule"]
                self.assertEqual(rule["stars"], [4])
                expect(self.five).to_be_disabled()
                expect(self.five).to_have_attribute("aria-pressed", "false")
                if kind == "role":
                    self.assertEqual(rule, {"stars": [4], "smartKeepSSS": True})
                    self.page.locator("#inventorySaleSmartLabel").click()
                else:
                    self.assertEqual(rule, {"stars": [4], "smartKeepMax": True, "protectedArtifacts": ["A0022"]})
        self.page.evaluate("activeAccount='second'; window.dispatchEvent(new CustomEvent('lucima:account-change'))")
        self.select_kind("role")
        expect(self.smart).to_be_checked()
        self.page.evaluate("activeAccount='first'; window.dispatchEvent(new CustomEvent('lucima:account-change'))")
        expect(self.smart).not_to_be_checked()

    def test_account_change_cancels_confirmation_and_old_preview(self):
        self.page.evaluate("""() => {
            for (const kind of ['role', 'artifact']) {
                frontendStorageSet('ark_inventory_sale::' + kind + '::second', JSON.stringify({stars:[]}));
            }
        }""")
        self.select_kind("role")
        self.star.click()
        self.submit.click()
        self.page.evaluate("activeAccount='second'; window.dispatchEvent(new CustomEvent('lucima:account-change'))")
        expect(self.page.locator("#confirmModal")).to_be_hidden()
        expect(self.submit).to_be_disabled()
        held = []
        self.page.route("**/api/inventory-sale/preview", lambda route: held.append(route))
        with self.page.expect_request("**/api/inventory-sale/preview"):
            self.star.click()
        self.select_kind("artifact")
        with self.page.expect_response("**/api/inventory-sale/preview"):
            held[0].fulfill(json=PREVIEW)
        expect(self.submit).to_be_disabled()
        self.assertEqual(self.sales, [])


if __name__ == "__main__":
    unittest.main()
