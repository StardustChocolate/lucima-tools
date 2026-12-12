"""Abyss effect presentation with production frontend and offline game data."""
import json
import mimetypes
from copy import deepcopy
from pathlib import Path
import unittest
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

from backend.tasks import abyss_scenes, abyss_scene_effects

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://abyss-effects.invalid"
TASK = {"id": "abyss_auto", "name": "虚构深渊", "desc": "配置队伍，自动进行战斗", "ui": "abyss"}


def options(activity):
    state = {"SceneDataContainer": {"Scenes": [
        {"StaticID": f"MysteriousRealm_{index}", "Stars": [1, 1, 0, 0]} for index in range(1, 11)]},
        "ActivityDBSettingContainer": {"SettingList": [
            {"ActivityID": sid, "IsIgnoreTime": True}
            for sid in ("Version_Fantasy", "Version_Fantasy01_1-6", activity)]}}
    return {"scenes": [{**scene, "effects": abyss_scene_effects(state, scene["id"])}
                       for scene in abyss_scenes(state)], "roles": []}


class AbyssEffectsUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)
        cls.payloads = {"first": options("Fantasy_H189"), "second": options("Fantasy_H610")}

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.errors, self.unexpected, self.requests = [], [], []
        self.responses = deepcopy(self.payloads)
        self.hold_account, self.pending = None, None
        self.fail_options = False
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.context.route("**/*", self.serve)
        self.page.goto(ORIGIN)
        self.page.wait_for_function("typeof enterApp === 'function' && updateStartupReady")
        self.page.evaluate("""task => {
            for (const account of ['first', 'second']) rememberAccount({account, status:{name:account}});
            activeAccount='first'; enterApp(); showSection('manual');
            renderManualPanel([task]); window.effectTask=task;
        }""", TASK)

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertEqual(self.unexpected, [])

    def serve(self, route):
        url = urlsplit(route.request.url)
        path = unquote(url.path)
        self.requests.append(path)
        if url.netloc != urlsplit(ORIGIN).netloc:
            self.unexpected.append(route.request.url)
            route.abort()
            return
        if path == "/api/abyss/options":
            account = parse_qs(url.query)["account"][0]
            if account == self.hold_account:
                self.pending = route
                return
            route.fulfill(status=500 if self.fail_options else 200, content_type="application/json",
                          body=json.dumps({"detail": "读取失败"} if self.fail_options else self.responses[account]))
            return
        if path.startswith("/api/"):
            responses = {
                "/api/accounts": {"accounts": []}, "/api/preferences": {"settings": {}},
                "/api/config": {"platform": "windows", "version": "test"},
                "/api/tasks": {"toggle": [], "manual": [TASK], "buyTargets": {}},
                "/api/update/status": {"testServer": True, "available": False},
                "/api/update/check": {"testServer": True, "available": False},
                "/api/resources/status": {"phase": "ready"},
                "/api/logs/auto": {"entries": [], "logSeq": 0},
            }
            if path not in responses:
                self.unexpected.append(path)
            route.fulfill(content_type="application/json", body=json.dumps(responses.get(path, {})))
            return
        file = ROOT / "frontend/index.html" if path == "/" else (
            ROOT / "frontend" / path.removeprefix("/static/") if path.startswith("/static/")
            else ROOT / path.lstrip("/"))
        if not file.resolve().is_relative_to(ROOT) or not file.is_file():
            self.unexpected.append(path)
            route.abort()
            return
        route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream")

    def open_options(self):
        if self.page.locator(".abyss-widget .shop-body").is_hidden():
            self.page.locator(".abyss-toggle").click()
        self.page.wait_for_function("document.querySelector('.abyss-widget').dataset.loaded === '1'")

    def select_scene(self, floor):
        self.page.locator(".abyss-scene .dd-btn").click()
        self.page.locator(f'.abyss-scene .dd-opt[data-val="MysteriousRealm_{floor}"]').click()

    def test_selection_refresh_and_account_isolation(self):
        self.open_options()
        panel = self.page.locator(".abyss-effects")
        self.assertTrue(panel.evaluate("e => e.open"))
        self.assertIn("狙击", panel.locator(".bonuses").first.inner_text())
        self.assertEqual(panel.locator(".abyss-effect-wave h4").all_inner_texts(), ["上半", "下半"])
        count = self.requests.count("/api/abyss/options")
        self.select_scene(7)
        self.assertEqual(panel.locator(".abyss-effects-scene").inner_text(), "第 7 关")
        self.assertIn("不屈", panel.locator(".bonuses").first.inner_text())
        self.assertIn("术师", panel.locator(".restrictions").first.inner_text())
        self.assertEqual(self.requests.count("/api/abyss/options"), count)
        panel.locator("summary").click()
        self.page.locator(".abyss-options-refresh").click()
        self.page.wait_for_function("document.querySelector('.abyss-widget').dataset.loading === '0'")
        self.assertFalse(panel.evaluate("e => e.open"), "Refreshing must preserve the user's collapse choice")
        self.hold_account = "first"
        self.page.locator(".abyss-options-refresh").click()
        self.page.wait_for_timeout(40)
        self.assertIsNotNone(self.pending)
        self.page.evaluate("activeAccount='second'; renderManualPanel([effectTask]); setAbyssCfg({sceneId:'MysteriousRealm_7'})")
        self.open_options()
        self.assertIn("护盾", self.page.locator(".abyss-effects .bonuses").first.inner_text())
        self.pending.fulfill(content_type="application/json", body=json.dumps(self.responses["first"]))
        self.assertIn("护盾", self.page.locator(".abyss-effects .bonuses").first.inner_text())
        self.assertNotIn("不屈", self.page.locator(".abyss-effects").inner_text())

    def test_repeat_teams_picker_and_run_are_separate_from_challenge(self):
        p = self.page
        p.set_viewport_size({"width": 390, "height": 844})
        p.evaluate("setDrawer(false)")
        roles = [{"roleId": f"role{i}", "staticId": f"H{i:03}", "name": f"团员{i}",
                  "avatar": f"/assets/avatars/H{i:03}.png", "level": 60 if i in (1, 5) else 10,
                  "initialStar": 3, "intimacy": {"level": 2, "points": 18, "next": 45}}
                 for i in range(1, 9)]
        self.responses["first"]["roles"] = roles
        self.responses["first"]["config"] = {"sceneId": "MysteriousRealm_7", "waves": {
            "upper": ["role2"], "lower": ["role8"]}}
        p.evaluate("""roles => {
            ENCYCLOPEDIA_STATE.index = roles.map(r => ({id:r.staticId, name:r.name, star:r.initialStar}));
            ENCYCLOPEDIA_STATE.ui = {};
            loadEncyclopediaIndex = async () => ENCYCLOPEDIA_STATE.index;
        }""", roles)
        self.open_options()
        p.get_by_role("tab", name="重复战斗").click()
        count = p.get_by_role("spinbutton", name="重复次数")
        stop = p.get_by_role("switch", name="亲密满后自动停止")
        self.assertEqual(count.input_value(), "1500")
        self.assertTrue(stop.is_checked())
        self.assertEqual(p.locator(".abyss-repeat-intro").inner_text(), "重复挑战第一关，提升团员亲密度。")
        count.fill("17")
        count.press("Tab")
        stop.press("Space")
        self.assertFalse(stop.is_checked())
        self.assertFalse(p.locator(".abyss-scene-slot").is_visible())
        self.assertEqual(p.locator(".abyss-training-slot .filled").count(), 0)
        start_log = p.locator("#log").get_by_text("[深渊重复战斗] 开始挑战第一关，最多 17 场，亲密满后自动停止已关闭", exact=True)
        p.get_by_role("button", name="开始重复战斗").click()
        p.get_by_text("请为上半和下半各选择 1 位主力和 3 位培养团员").wait_for()
        expect(start_log).to_have_count(0)
        p.locator(".abyss-training-slot .abyss-slot").first.click()
        modal = p.locator("#abyssRolePicker")
        self.assertEqual(modal.locator(".abyss-role-name").count(), 8)
        self.assertEqual(modal.get_by_role("meter").first.get_attribute("aria-valuenow"), "40")
        for role in roles:
            modal.locator(f'[data-role-id="{role["roleId"]}"]').click()
        modal.get_by_role("button", name="完成", exact=True).click()
        preview = p.locator(".abyss-team-grid")
        self.assertEqual(preview.get_by_role("meter").count(), 8)
        self.assertEqual(preview.get_by_role("meter").first.get_attribute("aria-valuenow"), "40")
        p.get_by_role("tab", name="关卡挑战").click()
        self.assertEqual(p.locator(".abyss-scene").get_attribute("data-val"), "MysteriousRealm_7")
        self.assertEqual(p.locator(".abyss-slot.filled").count(), 2)
        self.assertEqual(preview.get_by_role("meter").count(), 0)
        self.assertFalse(count.is_visible())
        self.assertFalse(stop.is_visible())
        p.get_by_role("tab", name="重复战斗").click()
        p.evaluate("renderManualPanel([effectTask])")
        self.open_options()
        self.assertEqual(p.locator(".abyss-slot.filled").count(), 8)
        self.assertEqual(count.input_value(), "17")
        self.assertFalse(stop.is_checked())

        runs, cancels = [], []
        p.route("**/api/abyss/run", lambda route: runs.append(route))
        def cancel(route):
            cancels.append(route.request.post_data_json)
            route.fulfill(json={"running": True})
        p.route("**/api/abyss/cancel", cancel)
        with p.expect_request("**/api/abyss/run"):
            p.get_by_role("button", name="开始重复战斗").click()
        expect(start_log).to_have_count(1)
        self.assertEqual(runs[0].request.post_data_json["sceneId"], "MysteriousRealm_1")
        self.assertEqual(runs[0].request.post_data_json["mode"], "repeat")
        self.assertEqual(runs[0].request.post_data_json["repeatCount"], 17)
        self.assertIs(runs[0].request.post_data_json["stopWhenAffinityMaxed"], False)
        self.assertEqual(runs[0].request.post_data_json["waves"],
                         {"upper": [r["roleId"] for r in roles[:4]], "lower": [r["roleId"] for r in roles[4:]]})
        status = p.locator(".abyss-repeat-status")
        p.evaluate("""applyAbyssBattle('first',{running:true,mode:'repeat',completed:0,avgBattleSeconds:null})""")
        self.assertEqual(status.inner_text(), "已完成 0/17 场")
        p.evaluate("""applyAbyssBattle('first',{running:true,mode:'repeat',completed:1,maxedTargets:1,avgBattleSeconds:45,
            members:[{roleId:'role2',level:60,intimacy:{level:10,points:0,next:0}}]})""")
        self.assertIn("已完成 1/17 场", status.inner_text())
        self.assertIn("亲密已满 1/6 人", status.inner_text())
        self.assertIn("场均耗时 45秒", status.inner_text())
        self.assertTrue(count.is_disabled())
        self.assertTrue(stop.is_disabled())
        changed = preview.locator(".abyss-training-slot").nth(1)
        self.assertEqual(changed.get_by_role("meter").get_attribute("aria-valuenow"), "100")
        self.assertEqual(changed.locator(".hero-lv").inner_text(), "60")
        p.evaluate("""applyAbyssBattle('first',{running:true,mode:'repeat',completed:2,maxedTargets:1,avgBattleSeconds:65})""")
        self.assertIn("场均耗时 1分05秒", status.inner_text())
        self.assertTrue(p.get_by_role("tab", name="关卡挑战").is_disabled())
        p.get_by_role("button", name="中止挑战").click()
        self.assertEqual(cancels, [{"account": "first"}])
        runs[0].fulfill(json={"ok": False, "detail": "重复战斗已中止", "result": {"completed": 2, "avgBattleSeconds": 65}})
        summary = p.locator(".abyss-summary")
        expect(summary).to_contain_text("重复战斗已中止")
        expect(summary).to_contain_text("场均耗时 1分05秒")
        expect(p.locator("#log")).to_contain_text("场均耗时 1分05秒")
        expect(start_log).to_have_count(1)
        self.assertTrue(p.get_by_role("button", name="开始重复战斗").is_enabled())

    def test_repeat_options_restore_saved_settings(self):
        self.responses["first"]["repeatConfig"] = {"repeatCount": 2048, "stopWhenAffinityMaxed": False}
        self.open_options()
        self.page.get_by_role("tab", name="重复战斗").click()
        self.assertEqual(self.page.get_by_role("spinbutton", name="重复次数").input_value(), "2048")
        self.assertFalse(self.page.get_by_role("switch", name="亲密满后自动停止").is_checked())

    def test_repeat_autofill_ranks_owned_roles_and_only_replaces_training_slots(self):
        p = self.page
        roles = []
        for instance, hero, level, points in [
            ("leader-a", "A", 9, 399), ("leader-b", "B", 9, 398), ("leader-copy", "A", 9, 399),
            ("fresh", "C", 1, 0), ("done", "D", 10, 0), ("fourth", "E", 5, 30),
            ("second", "F", 8, 200), ("second-copy", "F", 8, 200), ("third", "G", 8, 100),
            ("first", "H", 9, 20), ("sixth", "I", 2, 3), ("fifth", "J", 4, 40),
        ]:
            next_level = {1: 5, 2: 45, 4: 100, 5: 150, 8: 300, 9: 400, 10: 0}[level]
            roles.append({"roleId": instance, "staticId": hero, "name": hero,
                          "intimacy": {"level": level, "points": points, "next": next_level}})
        roles.append({"roleId": "unknown", "staticId": "K", "name": "K"})
        data = self.responses["first"]
        data["roles"] = roles
        data["config"] = {"sceneId": "MysteriousRealm_7", "waves": {"upper": ["fresh"], "lower": ["done"]}}
        data["repeatConfig"] = {"waves": {"upper": ["leader-a", "done"], "lower": ["leader-b", "fresh"]}}
        self.open_options()
        fill = p.get_by_role("button", name="自动填入", exact=True)
        self.assertFalse(fill.is_visible())
        p.get_by_role("tab", name="重复战斗").click()
        fill.click()
        slots = p.locator(".abyss-team-grid .abyss-slot")
        expect(slots.nth(1)).to_have_attribute("data-role-id", "first")
        read_slots = "slots => slots.map(s => s.dataset.roleId)"
        filled = slots.evaluate_all(read_slots)
        hero_by_instance = {role["roleId"]: role["staticId"] for role in roles}
        self.assertEqual([filled[0], filled[4]], ["leader-a", "leader-b"])
        self.assertEqual([hero_by_instance[role] for role in filled], ["A", "H", "F", "G", "B", "E", "J", "I"])
        p.evaluate("renderManualPanel([effectTask])")
        self.open_options()
        self.assertEqual(slots.evaluate_all(read_slots), filled)

        self.fail_options = True
        with p.expect_response(lambda res: "/api/abyss/options" in res.url and res.status == 500):
            fill.click()
        self.assertEqual(slots.evaluate_all(read_slots), filled)
        self.fail_options = False
        for role in roles:
            if role["staticId"] not in ("C", "I", "K"):
                role["intimacy"] = {"level": 10, "points": 0, "next": 0}
        fill.click()
        expect(slots.nth(1)).to_have_attribute("data-role-id", "sixth")
        self.assertEqual(slots.evaluate_all(read_slots), ["leader-a", "sixth", "fresh", "", "leader-b", "", "", ""])
        p.get_by_role("tab", name="关卡挑战").click()
        self.assertEqual(slots.evaluate_all(read_slots), ["fresh", "", "", "", "done", "", "", ""])
        self.assertEqual(p.locator(".abyss-scene").get_attribute("data-val"), "MysteriousRealm_7")

    def test_missing_empty_and_failed_effects_never_leave_stale_text(self):
        first = self.responses["first"]["scenes"][0]
        first["effects"]["upper"]["bonuses"] = [
            {"id": "FG_Special_021", "description": "效果说明暂缺", "descriptionMissing": True},
            {"id": "literal", "description": "<img src=x onerror=alert(1)>", "descriptionMissing": False}]
        first["effects"]["lower"] = {"bonuses": [], "restrictions": []}
        self.open_options()
        panel = self.page.locator(".abyss-effects")
        self.assertEqual(panel.locator(".abyss-effect-missing").inner_text(), "效果说明暂缺")
        self.assertIn("FG_Special_021", panel.locator(".abyss-effect-missing").get_attribute("title"))
        self.assertIn("<img src=x onerror=alert(1)>", panel.inner_text())
        self.assertEqual(panel.locator("img").count(), 0)
        self.assertEqual(panel.locator(".abyss-effect-empty").all_inner_texts(), ["无", "无"])
        self.fail_options = True
        self.page.locator(".abyss-options-refresh").click()
        self.page.wait_for_function("document.querySelector('.abyss-widget').dataset.loading === '0'")
        self.assertTrue(panel.is_hidden())
        self.assertEqual(panel.locator(".abyss-effects-content").inner_html(), "")
        self.fail_options = False
        self.responses["first"]["scenes"] = []
        self.page.locator(".abyss-options-refresh").click()
        self.page.wait_for_function("document.querySelector('.abyss-widget').dataset.loading === '0'")
        self.assertTrue(panel.is_hidden())
        self.assertTrue(self.page.locator(".abyss-scene .dd-btn").is_disabled())

    def test_mobile_desktop_and_themes(self):
        for width in (320, 390, 1280):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.page.evaluate("setDrawer(false); renderManualPanel([effectTask]); setAbyssCfg({sceneId:'MysteriousRealm_10'})")
            self.open_options()
            panel = self.page.locator(".abyss-effects")
            self.assertEqual(panel.evaluate("e => e.open"), width > 680)
            if width <= 680:
                panel.locator("summary").click()
            for theme in ("dark", "light"):
                self.page.evaluate("theme => document.documentElement.dataset.theme=theme", theme)
                metrics = panel.evaluate("""e => ({
                    fits:[e,...e.querySelectorAll('summary,li,.abyss-effect-wave')].every(item => {
                        const r=item.getBoundingClientRect(); return r.left>=0 && r.right<=innerWidth && item.scrollWidth<=item.clientWidth;
                    }), waves:[...e.querySelectorAll('.abyss-effect-wave')].map(wave => {
                        const r=wave.getBoundingClientRect();return {x:r.x,y:r.y,bottom:r.bottom};
                    })})""")
                self.assertTrue(metrics["fits"])
                upper, lower = metrics["waves"]
                if width <= 680:
                    self.assertGreaterEqual(lower["y"], upper["bottom"])
                else:
                    self.assertEqual(upper["y"], lower["y"])
                    self.assertGreater(lower["x"], upper["x"])
                self.page.locator(".abyss-widget").screenshot(path=str(ROOT / "previews" / f"abyss-effects-{width}-{theme}.png"))


if __name__ == "__main__":
    unittest.main()
