"""Offline checks for the standalone equipment card and its application hosts."""
import mimetypes
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://equipment.invalid"
CARD = {
    "name": "寒冰晶石手环(异变)", "img": "/assets/equip/E0235.png",
    "classLV": 4, "level": 90, "enhance": 15, "tierName": "传说", "slotCN": "戒指",
    "setCN": "贯穿", "setIcon": "/assets/sets/Penetration.png", "auxScore": 109,
    "mainProp": {"label": "攻击力", "type": "AttackRate", "text": "65%"},
    "subProps": [{"label": "速度", "text": "16"}, {"label": "生命值", "text": "10%"},
                 {"label": "暴击率", "text": "8%"}, {"label": "暴击伤害", "text": "12%"}],
}


def bag_card(key, speed=12, attack=8, **overrides):
    return {
        **CARD, "id": key, "slot": "boots", "slotCN": "鞋子", "set": "Attack", "setCN": "攻击",
        "setIcon": "/assets/sets/Attack.png", "locked": False,
        "mainProp": {"label": "生命值", "type": "HPRate", "text": "65%"},
        "subProps": [
            {"label": "速度", "type": "SpeedValue", "text": str(speed)},
            {"label": "攻击力", "type": "AttackRate", "text": f"{attack}%"},
            {"label": "暴击率", "type": "CriticalRate", "text": "6%"},
            {"label": "暴击伤害", "type": "CriticalDamageRate", "text": "7%"},
        ],
        **overrides,
    }


def serve(route):
    url = urlsplit(route.request.url)
    if url.hostname != "equipment.invalid":
        return route.abort()
    if url.path.startswith("/api/"):
        return route.fulfill(json={
            "/api/accounts": {"accounts": []}, "/api/preferences": {"settings": {}},
            "/api/config": {"platform": "android"}, "/api/update/status": {"testServer": True},
            "/api/resources/status": {"phase": "ready"},
        }.get(url.path, {}))
    file = ROOT / "frontend/index.html"
    if url.path.startswith("/static/"):
        file = ROOT / "frontend" / url.path.removeprefix("/static/")
    elif url.path.startswith("/assets/"):
        file = ROOT / url.path.lstrip("/")
    elif url.path != "/":
        return route.abort()
    if not file.resolve().is_relative_to(ROOT) or not file.is_file():
        return route.abort()
    return route.fulfill(path=file, content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream")


class EquipmentCardUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(5000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.route("**/*", serve)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def standalone(self):
        self.page.set_content(f'<base href="{ORIGIN}/"><main id="host"></main>')
        self.page.add_style_tag(path=ROOT / "frontend/equipment-card.css")
        self.page.add_script_tag(path=ROOT / "frontend/equipment-card.js")

    def test_parent_only_resize_preserves_geometry_and_long_names(self):
        self.standalone()
        page = self.page
        page.evaluate("""card => {
            const host = document.getElementById('host');
            host.hidden = true;
            host.innerHTML = equipCardHTML(card, 'candidate');
            host.hidden = false;
        }""", CARD)
        shell = page.locator(".eq-card-shell")
        for width in (150, 180, 200, 263, 320, 480):
            with self.subTest(width=width):
                metrics = shell.evaluate("""(shell, w) => {
                    shell.parentElement.style.width = w + 'px';
                    const get = sel => shell.querySelector(sel);
                    const rect = sel => get(sel).getBoundingClientRect();
                    const frame = rect('.eq-icon-frame');
                    const corners = ['.eq-level', '.eq-enhance', '.eq-flag', '.eq-set-mark'].map(rect);
                    return {
                        box: [rect('.eq-card').width, rect('.eq-card').height],
                        art: frame.width / w,
                        label: parseFloat(getComputedStyle(get('.eq-level')).fontSize) / w,
                        overflow: [...shell.querySelectorAll('.eq-kind,.eq-sub,.eq-main,.eq-score')]
                            .filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.className),
                        corners: corners.every(c => c.left >= frame.left - .1 && c.right <= frame.right + .1
                            && c.top >= frame.top - .1 && c.bottom <= frame.bottom + .1)
                            && corners[0].right <= corners[1].left + .1 && corners[2].right <= corners[3].left,
                        sameRow: Math.abs(rect('.eq-kind').top - rect('.eq-main').top) < w * .01,
                        pairs: [...shell.querySelectorAll('.eq-sub')].map(el => el.getBoundingClientRect().top),
                        scoreClear: rect('.eq-main strong').right <= rect('.eq-score').left,
                    };
                }""", width)
                self.assertEqual(metrics["box"][0], width)
                self.assertAlmostEqual(metrics["box"][1], width * .3, delta=.02)
                self.assertAlmostEqual(metrics["art"], .27, places=3)
                self.assertAlmostEqual(metrics["label"], .27 * .216, places=3)
                self.assertEqual(metrics["overflow"], [])
                self.assertTrue(metrics["corners"])
                self.assertTrue(metrics["sameRow"] and metrics["scoreClear"])
                top, second, bottom, last = metrics["pairs"]
                self.assertLess(top, bottom)
                self.assertEqual((top, bottom), (second, last))

    def test_optional_data_and_text_are_local_to_each_card(self):
        self.standalone()
        self.page.evaluate("""card => {
            document.getElementById('host').innerHTML = equipCardHTML(card, "buy")
                + equipCardHTML({name: 'A <b>B</b>', level: 1, enhance: 0, auxScore: 0}, 'skip');
        }""", CARD)
        first, second = self.page.locator(".eq-card").all()
        self.assertEqual(first.locator(".eq-main strong").inner_text(), "65%")
        self.assertEqual(first.locator(".eq-sub strong").all_text_contents(), ["16", "10%", "8%", "12%"])
        self.assertEqual(first.locator(".eq-sub[data-stat]").count(), 4)
        self.assertEqual(first.locator(".eq-flag").inner_text(), "已购买")
        self.assertEqual(second.get_attribute("title"), "A <b>B</b>")
        self.assertEqual(second.locator("b,.eq-lock,.eq-wearer").count(), 0)
        self.assertEqual(second.locator(".eq-flag").inner_text(), "已跳过")
        self.assertEqual(second.locator(".eq-score strong").inner_text(), "0")
        self.assertEqual(second.locator(".eq-img-placeholder").count(), 1)
        self.assertEqual(second.locator(".eq-enhance, .eq-set-mark, .eq-sub").count(), 0)

    def test_tier_colors_numerals_and_owned_equipment_markers(self):
        self.standalone()
        self.page.evaluate("""card => {
            const host = document.getElementById('host');
            host.style.width = '200px';
            host.innerHTML = [0,1,2,3,4].map(tier => equipCardHTML({...card, classLV:tier,
                locked:tier % 2 === 0, enhance:tier === 4 ? 15 : 9,
                wearer:tier ? {avatar:card.img, name:'团员'} : null})).join('');
        }""", CARD)
        for theme in ("dark", "light"):
            colors = self.page.evaluate("""theme => {
                document.documentElement.dataset.theme = theme;
                return [...document.querySelectorAll('.eq-card')].map(card => {
                    const find = sel => card.querySelector(sel);
                    const ink = sel => getComputedStyle(find(sel)).color;
                    return [ink('.eq-kind'), ink('.eq-main strong'), ink('.eq-score'),
                        getComputedStyle(find('.eq-main'), '::before').backgroundColor, ink('.eq-enhance'),
                        find('.eq-lock').title, getComputedStyle(find('.eq-enhance span'),'::before').backgroundImage];
                });
            }""", theme)
            self.assertEqual(len({row[0] for row in colors}), 5)
            for i, row in enumerate(colors):
                self.assertEqual(len(set(row[:4])), 1)
                self.assertEqual(row[4], "rgb(255, 226, 122)" if i == 4 else "rgb(255, 255, 255)")
                self.assertEqual(row[5], "未锁定" if i % 2 else "已锁定")
                self.assertIn("radial-gradient", row[6])
        self.assertEqual(self.page.locator(".eq-wearer").count(), 4)
        self.assertTrue(self.page.locator(".eq-wearer").first.evaluate("""el => {
            const r = el.getBoundingClientRect(), set = el.parentElement.querySelector('.eq-set-mark');
            return Math.abs(r.width - 54 * .37) < .1 && Math.abs(r.height - r.width) < .1
                && getComputedStyle(el).borderRadius === '50%' && r.right < set.getBoundingClientRect().left;
        }"""))

    def test_grid_insertion_requires_no_per_card_layout_reads(self):
        self.standalone()
        counts = self.page.evaluate("""async card => {
            const host = document.getElementById('host');
            host.style.display = 'grid';
            host.style.gridTemplateColumns = 'repeat(2,minmax(0,1fr))';
            let reads = 0;
            const rect = Element.prototype.getBoundingClientRect;
            Element.prototype.getBoundingClientRect = function() {
                if (this.matches('.eq-card-shell, .eq-card')) reads++;
                return rect.call(this);
            };
            host.innerHTML = Array.from({length: 100}, () => equipCardHTML(card)).join('');
            await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            return [reads, host.querySelectorAll('.eq-card').length, host.querySelectorAll('img:not([loading=lazy])').length];
        }""", CARD)
        self.assertEqual(counts, [0, 100, 0])

    def test_application_hosts_and_narrow_comparison(self):
        page = self.page
        page.set_viewport_size({"width": 320, "height": 720})
        page.goto(ORIGIN, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_function("typeof equipCardHTML === 'function' && updateStartupReady")
        page.evaluate("""card => {
            const host = document.createElement('main');
            host.id = 'fixtures';
            host.style.cssText = 'position:fixed;inset:0;padding:15px;background:var(--bg);z-index:180;overflow:auto';
            const state = {cards:[card], legendaryMatches:[card], cardStates:{0:'bought'}, round:1};
            host.innerHTML = customizedEquipCardHTML({currentCard:card, candidateCard:card})
                + freeShopResultHTML(state) + secretShopStateHTML(state) + starSourceStateHTML(state);
            document.body.append(host);
            EQUIP_DROPS.test = card;
        }""", CARD)
        host = page.locator("#fixtures")
        self.assertEqual(host.locator(".eq-flag").all_text_contents(), ["当前", "候选", "已购买", "已购买", "已购买"])
        self.assertEqual(host.locator(".eq-card").first.bounding_box()["width"], 290)
        self.assertEqual(host.locator(".shop-free-buy:disabled,.secret-shop-buy:disabled,.star-source-buy:disabled").count(), 3)
        self.assertTrue(host.evaluate("el => el.scrollWidth === el.clientWidth"))
        page.set_viewport_size({"width": 900, "height": 820})
        page.evaluate("""() => {
            const link = document.createElement('a');
            link.style.cssText = 'position:fixed;right:10px;bottom:10px';
            document.body.append(link);
            showEquipPopup('test', link);
        }""")
        popup = page.locator("#equipPopup")
        self.assertEqual(popup.locator(".eq-img").get_attribute("alt"), CARD["name"])
        for width, height in [(320, 680), (680, 320)]:
            page.set_viewport_size({"width": width, "height": height})
            for element in (popup, popup.locator(".ep-close")):
                box = element.bounding_box()
                self.assertGreaterEqual(min(box["x"], box["y"]), 0)
                self.assertLessEqual(box["x"] + box["width"], width)
                self.assertLessEqual(box["y"] + box["height"], height)
        page.get_by_role("button", name="关闭装备详情").click()
        self.assertFalse(popup.is_visible())

    def open_backpack(self, count):
        page = self.page
        self.pending = []
        page.route("**/api/roster/equipment?*", lambda route: self.pending.append(route))
        page.goto(ORIGIN, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_function("typeof equipCardHTML === 'function' && updateStartupReady")
        page.evaluate("""count => {
            enterApp();
            showSection("info");
            window.chooseAccount = (account, size) => {
                if (!ACCOUNTS[account]) {
                    rememberAccount({account, inventoryEpoch:account, inventoryRevision:1,
                        equipmentRevision:1, equipmentCount:size});
                    const a = ACCOUNTS[account];
                    a.inventoryEpoch = account;
                    a.inventoryRevision = 1;
                    a.roster = {heroes:[], items:[]};
                }
                activeAccount = account;
                renderRoster(ACCOUNTS[account].roster);
            };
            chooseAccount("first", count);
        }""", count)
        self.assertEqual(page.locator("#equipmentCount").inner_text(), str(count))
        self.assertEqual(len(self.pending), 0)
        with page.expect_request("**/api/roster/equipment?*"):
            page.locator('[data-rtab="equipment"]').click()
        page.wait_for_function("ACCOUNTS.first.equipmentPending")

    def next_equipment_request(self):
        # Playwright can emit the request event before dispatching its route.
        for _ in range(100):
            if self.pending:
                return self.pending.pop(0)
            self.page.wait_for_timeout(10)
        self.fail("No pending equipment request")

    def reply_equipment(self, cards, revision=1, removed=(), account="first", full=True):
        route = self.next_equipment_request()
        query = parse_qs(urlsplit(route.request.url).query)
        self.assertEqual(query["account"], [account])
        route.fulfill(json={"equipment": {"items": cards, "epoch": account, "revision": revision,
                                           "full": full, "removed": list(removed)}})
        return query

    def open_filter(self, cards):
        self.open_backpack(len(cards))
        self.reply_equipment(cards)
        self.filters = self.page.locator("#rosterEquipmentFilters")
        self.filters.wait_for()
        self.page.wait_for_selector("#rosterEquipmentGrid .eq-card")

    def control(self, action):
        return self.filters.locator(f'[data-action="{action}"]').first

    def visible_ids(self):
        return self.page.locator(".roster-equipment-slot").evaluate_all("els => els.map(e => e.equipmentCard.id)")

    def sort_by(self, key):
        self.filters.locator(".dd-btn").click()
        self.filters.locator(f'.dd-opt[data-val="{key}"]').click()

    def test_equipment_groups_and_main_stat_precedence(self):
        speed_main = bag_card("main", mainProp={"label": "速度", "type": "SpeedValue", "text": "45"})
        speed_main["subProps"][0] = {"type": "HPRate", "label": "生命值", "text": "16%"}
        flat = bag_card("flat")
        flat["subProps"][1] = {"type": "AttackValue", "label": "攻击力", "text": "98"}
        self.open_filter([bag_card("a"), bag_card("b", attack=7, set="Lifesteal"), flat, speed_main,
                          bag_card("other", set="Defense"), bag_card("ring", slot="ring")])
        self.assertEqual(len(self.visible_ids()), 6)
        self.assertEqual(self.filters.locator(".eqf-slot").all_text_contents(), [""] * 7)
        self.control("pick:slot:boots").click()
        self.control("panel:set").click()
        self.assertEqual(self.filters.locator(".eqf-set").count(), 18)
        self.assertEqual(self.control("pick:set:Attack").inner_text(), "攻击")
        self.control("pick:set:Attack").click()
        self.control("pick:set:Lifesteal").click()
        self.assertEqual(self.visible_ids(), ["a", "b", "flat", "main"])
        self.control("panel:sub").click()
        self.assertEqual(self.filters.locator(".eqf-set-tag").all_text_contents(), ["", ""])
        self.assertEqual(self.filters.locator(".eqf-set-tag img").count(), 2)
        self.assertEqual(self.control("drop:set:Lifesteal").get_attribute("title"), "吸血套装")
        for key, value in [("SpeedValue", "12"), ("AttackRate", "8"), ("CriticalRate", "6"), ("CriticalDamageRate", "7")]:
            self.control("pick:sub:" + key).click()
            field = self.filters.locator(f'[data-number="{key}"]')
            self.assertEqual(field.get_attribute("inputmode"), "numeric")
            field.fill(value)
        self.assertTrue(self.control("pick:sub:HPValue").is_disabled())
        self.assertEqual(self.visible_ids(), ["a"])
        self.assertEqual(self.page.locator("#rosterEquipmentGrid .eq-sub.is-match").count(), 4)
        self.control("step:AttackRate:-1").click()
        self.assertEqual(self.visible_ids(), ["a", "b"])
        self.control("step:AttackRate:1").click()
        self.sort_by("SpeedValue")
        self.control("panel:main").click()
        self.assertTrue(self.control("pick:main:SpeedValue").is_enabled())
        self.control("pick:main:SpeedValue").click()
        self.assertEqual(self.visible_ids(), ["main"])
        self.assertEqual(self.filters.locator(".eqf-order").get_attribute("data-val"), "score")
        self.control("panel:sub").click()
        self.assertTrue(self.control("pick:sub:SpeedValue").is_disabled())
        self.assertEqual(self.filters.locator("[data-number]").evaluate_all("els=>els.map(e=>e.value)"), ["8", "6", "7"])
        self.control("pick:slot:weapon").click()
        self.assertIn("速度", self.filters.locator(".eqf-note").inner_text())
        self.control("pick:sub:SpeedValue").click()
        self.assertEqual(self.filters.locator('[data-number="SpeedValue"]').input_value(), "")
        self.assertTrue(self.control("pick:sub:DefenceRate").is_disabled())
        self.control("pick:slot:weapon").click()
        self.assertEqual(self.visible_ids(), ["a", "ring"])
        self.control("drop:set:Attack").click()
        self.assertEqual(self.visible_ids(), [])
        self.filters.get_by_role("button", name="清空条件").click()
        self.assertEqual(len(self.visible_ids()), 6)
        self.assertEqual(self.page.locator(".eq-sub.is-match").count(), 0)
        self.assertEqual(self.pending, [])

    def test_equipment_sort_advanced_conditions_and_unknown_lock(self):
        a, b, c = [f"{index:024x}" for index in (1, 2, 3)]
        self.open_filter([bag_card(b, speed=17, level=85, auxScore=85, locked=True),
                          bag_card(a, speed=9, level=90, auxScore=75, locked=None, wearer={"name": "夏妮"}),
                          bag_card(c, speed=11, level=70, auxScore=95, classLV=3, enhance=5)])
        self.assertEqual(self.visible_ids(), [a, b, c])
        self.sort_by("recent")
        self.assertEqual(self.visible_ids(), [c, b, a])
        self.control("dir").click()
        self.assertEqual(self.visible_ids(), [a, b, c])
        self.control("panel:sub").click()
        self.control("pick:sub:SpeedValue").click()
        self.sort_by("SpeedValue")
        self.assertEqual(self.visible_ids(), [a, c, b])
        self.control("dir").click()
        self.assertEqual(self.visible_ids(), [b, c, a])
        self.control("idle").click()
        self.assertEqual(self.visible_ids(), [b, c])
        self.control("idle").click()
        self.control("panel:more").click()
        self.assertEqual(self.filters.locator('[data-group="level"] button').all_text_contents(), ["全部", "90", "85", "70"])
        self.control("pick:lock:未锁定").click()
        self.assertEqual(self.visible_ids(), [c])
        self.control("pick:lock:已锁定").click()
        self.assertEqual(self.visible_ids(), [b])
        self.control("pick:lock:").click()
        for group, value in [("grade", "史诗"), ("boost", "+1~5"), ("level", "70")]:
            self.control(f"pick:{group}:{value}").click()
            self.assertEqual(self.visible_ids(), [c])
            self.control(f"pick:{group}:").click()
        label = self.filters.locator('.eqf-row:has([data-group="score"]) > span')
        self.assertEqual(label.inner_text(), "副属分")
        self.assertTrue(label.evaluate("el => el.offsetHeight <= parseFloat(getComputedStyle(el).lineHeight) + 1"))
        field = self.filters.get_by_role("textbox", name="副属分下限")
        field.fill("95")
        self.assertEqual(self.control("drop:score:").inner_text(), "副属分 ≥ 95")
        self.assertEqual(self.visible_ids(), [c])
        self.control("step:score:1").click()
        self.assertEqual(self.visible_ids(), [])
        self.control("drop:score:").click()
        self.assertEqual(self.visible_ids(), [b, c, a])
        self.assertEqual(self.pending, [])

    def test_equipment_filters_follow_deltas_and_are_scoped_to_each_account(self):
        self.open_filter([bag_card("a", speed=8), bag_card("b", speed=12, level=85)])
        page = self.page
        self.control("panel:sub").click()
        self.control("pick:sub:SpeedValue").click()
        speed = self.filters.locator('[data-number="SpeedValue"]')
        speed.fill("10")
        self.assertEqual(self.visible_ids(), ["b"])
        with page.expect_request("**/api/roster/equipment?*"):
            page.evaluate("""() => {
                window.speedField = document.activeElement;
                window.oldCard = document.querySelector('.roster-equipment-slot');
                window.notifyBag = (revision, count) => observeInventoryVersion('first', {
                    inventoryEpoch:'first', inventoryRevision:1, equipmentRevision:revision, equipmentCount:count});
                notifyBag(2, 3);
            }""")
        self.reply_equipment([bag_card("a", speed=10, level=95), bag_card("c", speed=9)], 2, full=False)
        page.wait_for_function("ACCOUNTS.first.equipment.revision === 2")
        self.assertEqual(self.visible_ids(), ["a", "b"])
        self.assertTrue(page.evaluate("document.activeElement === speedField && speedField.isConnected"))
        self.assertTrue(page.evaluate("document.querySelectorAll('.roster-equipment-slot')[1] === oldCard"))
        page.wait_for_selector('.roster-equipment-slot:first-child .eq-sub.is-match[data-prop="SpeedValue"]')
        self.control("panel:more").click()
        self.control("pick:level:95").click()
        self.filters.locator('[data-number="score"]').fill("65")
        with page.expect_request("**/api/roster/equipment?*"):
            page.evaluate("window.scoreField = document.activeElement; notifyBag(3, 2)")
        self.reply_equipment([], 3, removed=["a"], full=False)
        self.filters.locator(".eqf-none").wait_for()
        self.assertTrue(page.evaluate("document.activeElement === scoreField && scoreField.isConnected"))
        self.assertEqual(self.control("pick:level:95").get_attribute("aria-pressed"), "true")
        self.control("pick:level:95").click()
        self.assertEqual(self.control("pick:level:95").count(), 0)
        self.assertEqual(self.visible_ids(), ["b"])
        page.locator('[data-rtab="items"]').click()
        page.locator('[data-rtab="equipment"]').click()
        self.assertEqual(self.visible_ids(), ["b"])
        with page.expect_request("**/api/roster/equipment?account=second"):
            page.evaluate("chooseAccount('second', 1)")
        self.assertFalse(self.filters.is_visible())
        self.reply_equipment([bag_card("second", speed=1)], account="second")
        self.filters.wait_for()
        self.assertEqual(self.visible_ids(), ["second"])
        self.assertEqual(self.filters.locator(".eqf-tag").count(), 0)
        self.control("pick:slot:ring").click()
        self.assertEqual(self.visible_ids(), [])
        page.evaluate("chooseAccount('first')")
        self.assertEqual(self.visible_ids(), ["b"])
        self.assertEqual(self.filters.locator('[data-number="score"]').input_value(), "65")
        self.control("panel:sub").click()
        self.assertEqual(speed.input_value(), "10")
        self.assertEqual(self.pending, [])

    def test_equipment_filter_widths_and_highlighting_during_lazy_scroll(self):
        self.open_filter([bag_card(str(i), speed=12 if i else 1) for i in range(1200)])
        page = self.page
        self.control("panel:sub").click()
        for prop in ("SpeedValue", "AttackRate", "CriticalRate", "CriticalDamageRate"):
            self.control("pick:sub:" + prop).click()
        self.filters.locator('[data-number="SpeedValue"]').fill("12")
        self.assertEqual(self.filters.locator("output").inner_text(), "1199/1200")
        self.control("panel:set").click()
        self.control("pick:set:Attack").click()
        self.control("pick:set:Lifesteal").click()
        for width, cols in [(320, 6), (360, 6), (390, 6), (1300, 9)]:
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 850})
                page.evaluate("() => setDrawer(innerWidth > 820)")
                self.assertEqual(self.filters.locator(".eqf-sets").evaluate(
                    "el=>getComputedStyle(el).gridTemplateColumns.split(' ').length"), cols)
                self.assertTrue(self.filters.locator(".eqf-top").evaluate(
                    "el=>el.clientHeight <= el.querySelector('button').offsetHeight + 1"))
                for group in ("more", "main", "sub", "set"):
                    self.control("panel:" + group).evaluate("el => el.click()")
                    self.assertTrue(self.filters.evaluate("""root => [root, ...root.querySelectorAll('*')]
                        .every(el => !el.clientWidth || el.scrollWidth <= el.clientWidth + 1)"""))
        page.evaluate("() => { $('content').scrollTop = $('content').scrollHeight; }")
        last = page.locator(".roster-equipment-slot:last-child .eq-sub.is-match")
        last.first.wait_for()
        self.assertEqual(last.count(), 4)
        self.assertLess(page.locator("#rosterEquipmentGrid .eq-card").count(), 120)
        self.assertEqual(self.pending, [])

    def test_lazy_equipment_large_bag_and_responsive_grid(self):
        self.open_backpack(1200)
        page = self.page
        page.locator('[data-rtab="heroes"]').click()
        page.locator('[data-rtab="equipment"]').click()
        self.assertEqual(len(self.pending), 1)
        query = self.reply_equipment([{**CARD, "id": str(i), "name": f"戒指{i}"} for i in range(1200)])
        self.assertNotIn("since", query)
        page.wait_for_selector("#rosterEquipmentGrid .eq-card")
        self.assertEqual(page.locator(".roster-equipment-slot").count(), 1200)
        self.assertLess(page.locator("#rosterEquipmentGrid .eq-card").count(), 120)
        for width, columns in [(320, 1), (360, 2), (390, 2), (430, 2), (1300, 4)]:
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 850})
                page.evaluate("() => setDrawer(innerWidth > 820)")
                page.wait_for_function("""cols => getComputedStyle($('rosterEquipmentGrid'))
                    .gridTemplateColumns.split(' ').length === cols""", arg=columns)
                self.assertTrue(page.evaluate("""() => [...document.querySelectorAll(
                    '.roster-tabs,.roster-equipment-grid,.roster-equipment-slot,.eq-main,.eq-sub,.eq-score'
                )].every(el => el.scrollWidth <= el.clientWidth + 1)"""))
        page.evaluate("() => { $('content').scrollTop = $('content').scrollHeight; }")
        page.wait_for_selector('.roster-equipment-slot:last-child .eq-img[alt="戒指1199"]')
        page.wait_for_function("!document.querySelector('.roster-equipment-slot:first-child .eq-card')")
        self.assertLess(page.locator("#rosterEquipmentGrid .eq-card").count(), 120)
        self.assertEqual(self.pending, [])

    def test_equipment_delta_deferred_when_hidden_and_handles_queued_changes(self):
        self.open_backpack(2)
        page = self.page
        self.reply_equipment([{**CARD, "id": "a"}, {**CARD, "id": "b"}])
        page.wait_for_selector("#rosterEquipmentGrid .eq-card")
        page.locator('[data-rtab="items"]').click()
        page.evaluate("""() => {
            window.notifyEquipment = (revision, count) => observeInventoryVersion('first', {
                inventoryEpoch:'first', inventoryRevision:1, equipmentRevision:revision, equipmentCount:count});
            notifyEquipment(2, 1);
        }""")
        self.assertEqual(page.locator("#equipmentCount").inner_text(), "1")
        self.assertEqual(self.pending, [])
        with page.expect_request("**/api/roster/equipment?*"):
            page.locator('[data-rtab="equipment"]').click()
        page.evaluate("notifyEquipment(3, 2)")
        with page.expect_request("**/api/roster/equipment?*"):
            query = self.reply_equipment([], 2, removed=["a"], full=False)
        self.assertEqual((query["since"], query["epoch"]), (["1"], ["first"]))
        page.wait_for_function("ACCOUNTS.first.equipment.revision === 2")
        query = self.reply_equipment([{**CARD, "id": "c", "locked": True}], 3, full=False)
        self.assertEqual(query["since"], ["2"])
        page.wait_for_selector("#rosterEquipmentGrid .eq-lock.is-locked")
        self.assertEqual(page.evaluate("[...ACCOUNTS.first.equipment.byId.keys()]"), ["b", "c"])
        page.evaluate("notifyEquipment(1, 10); notifyEquipment(3, 2)")
        self.assertEqual(page.locator("#equipmentCount").inner_text(), "2")
        self.assertEqual(self.pending, [])
        page.evaluate("window.unchanged = document.querySelector('.eq-card')")
        with page.expect_request("**/api/roster/equipment?*"):
            page.evaluate("notifyEquipment(4, 3)")
        self.reply_equipment([{**CARD, "id": "c", "level": 95, "name": "升阶"},
                              {**CARD, "id": "d", "level": 30, "name": "掉落"}], 4, full=False)
        page.wait_for_selector('.roster-equipment-slot:last-child .eq-img[alt="掉落"]')
        self.assertEqual(page.locator("#rosterEquipmentGrid .eq-img").evaluate_all("els => els.map(el => el.alt)"),
                         ["升阶", CARD["name"], "掉落"])
        self.assertTrue(page.evaluate("document.querySelectorAll('.eq-card')[1] === unchanged"))

    def test_equipment_errors_retry_empty_state_and_switch_during_load(self):
        self.open_backpack(1)
        page = self.page
        self.next_equipment_request().fulfill(status=503, json={"detail": "稍后再试"})
        with page.expect_request("**/api/roster/equipment?*"):
            page.get_by_role("button", name="重试", exact=True).click()
        with page.expect_request("**/api/roster/equipment?account=second"):
            page.evaluate("chooseAccount('second', 0)")
        self.reply_equipment([{**CARD, "id": "a"}])
        page.wait_for_function("!!ACCOUNTS.first.equipment")
        self.assertEqual(page.locator("#rosterEquipmentGrid .eq-card").count(), 0)
        self.reply_equipment([], account="second")
        page.get_by_text("暂无装备", exact=True).wait_for()
        self.assertEqual(page.locator("#equipmentCount").inner_text(), "0")
        page.evaluate("chooseAccount('first')")
        page.wait_for_selector("#rosterEquipmentGrid .eq-card")
        self.assertEqual(page.locator("#equipmentCount").inner_text(), "1")
        self.assertEqual(self.pending, [])


if __name__ == "__main__":
    unittest.main()
