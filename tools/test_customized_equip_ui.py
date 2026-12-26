"""Offline checks for the equipment crafting event and its account snapshot."""
import unittest
from urllib.parse import urlsplit

from backend import appcore, tasks
from backend.game_client import GameClient
from tools.test_shop_buy_targets import ShopUIFixture


END = 1798005600000
SETS = ("Attack Defense Health Speed Critical Destruction Hit Resist Lifesteal Counter "
        "Pinch Immunity Rage Penetration Revenge Injury Torrent").split()


def snapshot(points=2050):
    return {
        "ItemContainer": {"Items": [{"StaticID": "CEAP", "Count": points}]},
        "ActivityDBSettingContainer": {"SettingList": [
            {"ActivityID": "Other", "EndTime": {"$date": END + 3600000}},
            {"ActivityID": "CustomizedCraft", "EndTime": {"$date": END}},
        ]},
    }


def craft(stage, points=2050, *, rolled=False):
    data = {"Stage": stage, "MainProp": "None"}
    if stage != "ChooseSet":
        equip = data["CustomizedEquip"] = {"Set": "Torrent", "ClassLV": 4}
        if stage != "ChoosePart":
            equip.update(StaticID="E0344", MainProp={"PropertyType": "HPValue", "Value": 540})
        if stage in ("RefreshSubProp", "ChooseSubProp", "Rewarded"):
            data["MainProp"] = "CriticalDamageRate"
            equip["MainProp"] = {"PropertyType": data["MainProp"], "Value": .13}
        if rolled:
            equip["SubProps"] = {"SourceValues": [
                {"PropertyType": "SpeedValue", "Value": 3},
                {"PropertyType": "AttackRate", "Value": .06},
                {"PropertyType": "HPRate", "Value": .05},
                {"PropertyType": "CriticalRate", "Value": .04},
            ]}
        if stage == "ChooseSubProp":
            data["SubPropsCopy"] = equip["SubProps"]
    return {**tasks._customized_equip_state(data), "status": appcore.summarize(snapshot(points))}


class CraftSnapshotTests(unittest.TestCase):
    def test_activity_balance_and_both_settlement_envelopes(self):
        client = GameClient.__new__(GameClient)
        client.account_state = snapshot()
        for i, balance in enumerate((1550, 1150)):
            result = {"CustomizedEquipData": {"Stage": "ChoosePart"},
                      "CostItems": [{"Item": {"StaticID": "CEAP", "Count": 500},
                                     "NowItem": {"StaticID": "CEAP", "Count": balance}}]}
            client._apply_now_items({"Data": result} if i else result)
            self.assertEqual(appcore.summarize(client.account_state)["customizedEquip"],
                             {"endTime": END, "points": balance})

    def test_missing_or_untimed_schedule_does_not_borrow_another_event(self):
        self.assertEqual(appcore.summarize({})["customizedEquip"], {"points": 0, "endTime": None})
        for patch in ({"IsIgnoreTime": True}, {"EndTime": None}, {"EndTime": "unknown"},
                      {"ActivityID": "Other"}):
            state = snapshot()
            state["ActivityDBSettingContainer"]["SettingList"][-1].update(patch)
            self.assertIsNone(appcore.summarize(state)["customizedEquip"]["endTime"])


class CraftPageTests(ShopUIFixture):
    manual_tasks = [{"id": "customized_equip", **tasks.TASKS["customized_equip"]}]

    def setUp(self):
        self.replies, self.actions = [], []
        self.deferred = []
        self.hold_refresh = False
        super().setUp()
        self.page.evaluate("showSection('manual')")
        self.widget = self.page.locator("#customizedequip-customized_equip")

    def serve(self, route):
        if urlsplit(route.request.url).path == "/api/roster":
            return route.fulfill(json={"heroes": [], "items": []})
        if urlsplit(route.request.url).path == "/api/status" and hasattr(self, "last_status"):
            self.requests.append(("/api/status", None))
            return route.fulfill(json={"status": self.last_status})
        if urlsplit(route.request.url).path != "/api/customized-equip/action":
            return super().serve(route)
        self.actions.append(route.request.post_data_json)
        if self.hold_refresh and self.actions[-1]["action"] in {"refresh", "chooseSub"}:
            self.deferred.append(route)
            return
        if not self.replies:
            self.unexpected.append(self.actions[-1]["action"])
            return route.abort()
        response = self.replies.pop(0)
        if "status" in response:
            self.last_status = response["status"]
        route.fulfill(status=500 if response.get("networkError") else 200, json=response)

    def begin_refresh(self, count=3):
        self.hold_refresh = True
        self.page.evaluate("requestDelayRuntime.enabled = false")
        field = self.widget.locator(".customized-equip-count")
        field.fill(str(count))
        field.blur()
        self.widget.locator(".customized-equip-start").click()

    def respond(self, action, result, account="first"):
        # 逐次放行真实页面发出的请求，让测试可以在刷新和放弃候选之间切号或停止。
        for _ in range(300):
            if self.deferred:
                break
            self.page.wait_for_timeout(10)
        self.assertTrue(self.deferred, self.actions)
        route = self.deferred.pop(0)
        request = route.request.post_data_json
        self.assertEqual((request["account"], request["action"]), (account, action))
        route.fulfill(json=result)

    def switch_to(self, email):
        self.assertTrue(self.page.evaluate("""email => {
          const old = document.querySelector('.customized-equip-widget');
          switchAccount(email);
          const current = document.querySelector('.customized-equip-widget');
          return !old.isConnected && current?._customizedAccount === email;
        }""", email))

    def click(self, selector, response):
        self.replies.append(response)
        with self.page.expect_response("**/api/customized-equip/action"):
            self.page.locator(selector).click()
        self.page.wait_for_function("!document.querySelector('.customized-equip-widget').classList.contains('busy')")

    def select_scheme(self, scheme_id):
        self.widget.locator(".customized-scheme .dd-btn").click()
        self.widget.locator(f'.customized-scheme [data-val="{scheme_id}"]').click()

    def test_new_scheme_and_edited_rules_use_the_loaded_target_until_refresh(self):
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 850, rolled=True))
        self.assertEqual(self.actions, [{"account": "first", "action": "query"}])
        self.page.evaluate("showSection('toolbox'); showToolboxPage('equipment-filter')")
        self.page.locator("#schemeAdd").click()
        self.page.locator("#schemeRenameInput").fill("飞流项链")
        self.page.locator("#schemeRenameConfirm").click()
        self.page.locator('#equipSlotTabs [data-slot="necklace"]').click()
        self.page.locator("#detailRuleEmptyAdd").click()
        self.page.locator("#mainStatSelect .dd-btn").click()
        self.page.locator('#mainStatSelect [data-val="CriticalDamageRate"]').click()
        self.page.locator("#applySetButton").click()
        self.page.locator('[data-apply-set="Torrent"]').click()
        scheme_id = self.page.evaluate("activeFilterSchemeId")
        self.page.evaluate("showSection('manual')")
        self.select_scheme(scheme_id)
        start = self.widget.locator(".customized-equip-start")
        hint = self.widget.locator(".customized-rule-hint")
        self.assertTrue(start.is_enabled())
        self.assertEqual(hint.inner_text(), "")
        self.assertEqual(self.page.evaluate("getCustomizedEquipCfg().schemeId"), scheme_id)
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "850")
        self.assertTrue(self.widget.locator(".customized-equip-reward").is_enabled())

        # 修改套装适用范围不会改变方案 ID、名称或下拉列表。
        self.page.evaluate("showSection('toolbox'); showToolboxPage('equipment-filter')")
        self.page.locator("#applySetButton").click()
        torrent = self.page.locator('[data-apply-set="Torrent"]')
        torrent.click()
        self.assertTrue(start.is_disabled())
        self.assertIn("没有适用细则", hint.text_content())
        torrent.click()
        self.assertTrue(start.is_enabled())
        self.assertEqual(hint.text_content(), "")
        self.page.evaluate("showSection('manual')")
        self.widget.locator(".customized-equip-toggle").click()
        self.widget.locator(".customized-equip-toggle").click()
        self.assertEqual(len(self.actions), 1)
        baseline = sum(path == "/api/status" for path, _ in self.requests)
        self.click(".customized-equip-start", {**craft("RefreshSubProp", 800, rolled=True), "matches": True})
        self.assertEqual([a["action"] for a in self.actions], ["query", "refresh"])
        self.assertEqual(self.actions[-1]["scheme"]["id"], scheme_id)
        self.assertEqual(self.actions[-1]["scheme"]["slots"]["necklace"][0]["sets"], ["Torrent"])
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "800")
        self.assertIn("已命中", hint.inner_text())
        self.select_scheme("plan-secret-shop")
        self.assertNotIn("已命中", hint.inner_text())
        self.assertEqual(sum(path == "/api/status" for path, _ in self.requests), baseline)

    def test_network_error_keeps_original_text_and_retry(self):
        self.click(".customized-equip-toggle", {
            "networkError": True, "detail": "网络连接异常：[WinError 10060] 连接尝试失败。"})
        self.assertIn("制作进度查询失败，网络连接异常：[WinError 10060] 连接尝试失败。",
                      self.widget.locator(".customized-rule-hint").inner_text())
        self.assertTrue(self.widget.locator(".act-options-retry").is_visible())
        self.assertEqual(len(self.actions), 1)

    def test_first_binding_preserves_failed_load_retry_and_candidate_selection(self):
        self.click(".customized-equip-toggle", {"ok": False, "error": "加载失败"})
        self.select_scheme("plan-star-source-shop")
        self.assertTrue(self.widget.locator(".act-options-retry").is_visible())
        self.assertTrue(self.widget.locator(".customized-equip-start").is_disabled())
        self.click(".customized-rule-hint .act-options-retry", craft("ChooseSubProp", 800, rolled=True))
        self.select_scheme("plan-secret-shop")
        self.assertEqual(self.widget.locator(".eq-card").count(), 2)
        self.assertEqual(self.widget.locator(".customized-choice-btn:enabled").count(), 2)
        self.assertTrue(self.widget.locator(".customized-equip-start").is_disabled())
        self.assertEqual(self.actions, [{"account": "first", "action": "query"}] * 2)

    def test_refresh_failure_falls_back_to_cached_status_without_another_game_query(self):
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 850))
        self.last_status = appcore.summarize(snapshot(800))
        with self.page.expect_response("**/api/status?account=first"):
            self.click(".customized-equip-start", {"ok": False, "error": "刷新失败"})
        self.page.wait_for_function("document.querySelector('.customized-points').textContent === '800'")
        self.assertEqual(self.widget.locator(".customized-rule-hint").inner_text(), "刷新失败")
        self.assertEqual([item["action"] for item in self.actions], ["query", "refresh"])

    def test_local_scheme_is_revalidated_after_deletion_and_offline_selection(self):
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 850))
        self.page.evaluate("""() => {
          EQUIP_FILTER_SCHEMES_DATA.push({id:'empty', name:'无适用细则', slots:{}});
          saveEquipmentFilterSchemes();
          activeAcc().connection.connected = false;
        }""")
        self.select_scheme("empty")
        self.assertTrue(self.widget.locator(".customized-equip-start").is_disabled())
        self.assertIn("没有适用细则", self.widget.locator(".customized-rule-hint").inner_text())
        self.page.evaluate("EQUIP_FILTER_SCHEMES_DATA.pop(); saveEquipmentFilterSchemes()")
        self.assertEqual(self.widget.locator(".customized-scheme").get_attribute("data-val"), "plan-secret-shop")
        self.assertTrue(self.widget.locator(".customized-equip-start").is_enabled())
        self.assertEqual(self.widget.locator(".customized-rule-hint").inner_text(), "")
        self.assertEqual(len(self.actions), 1)

    def test_targets_are_always_visible_in_order_and_torrent_is_selectable(self):
        self.click(".customized-equip-toggle", craft("ChooseSet"))
        rows = self.widget.locator(".customized-field")
        self.assertEqual(rows.locator("b").all_text_contents(), ["套装", "部位", "主属性"])
        costs = self.widget.locator(".settings-row-copy > b + .customized-cost")
        self.assertEqual(costs.all_text_contents(), ["×500", "×400", "×300", "×50"])
        self.assertEqual(costs.locator('img[src="/assets/items/CEAP.png"]').count(), 4)
        self.assertEqual(costs.last.get_attribute("aria-label"), "每次刷新消耗 50 制作点")
        self.assertTrue(rows.nth(1).locator(".dd-btn").is_disabled())
        self.assertTrue(rows.nth(2).locator(".dd-btn").is_disabled())
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "2,050")
        self.assertEqual(self.widget.locator(".customized-end").inner_text(),
                         self.page.evaluate("ms => fmtClock(ms)", END) + " 结束")
        for width in (320, 390, 820, 1240):
            self.page.set_viewport_size({"width": width, "height": 850})
            self.assertTrue(costs.evaluate_all("""els => els.every(el => {
              const label = el.previousElementSibling.getBoundingClientRect();
              const cost = el.getBoundingClientRect();
              const input = el.parentElement.nextElementSibling.getBoundingClientRect();
              return cost.left > label.right && cost.right < input.left &&
                Math.abs((cost.top + cost.bottom) - (label.top + label.bottom)) < 2;
            })"""), width)
            self.widget.locator(".customized-set .dd-btn").click()
            menu = self.widget.locator(".customized-set .dd-menu")
            self.assertTrue(menu.is_visible())
            self.assertEqual(menu.locator(".dd-opt").evaluate_all("els => els.map(e => e.dataset.val)"), SETS)
            self.assertFalse(menu.inner_text().strip())
            self.assertEqual(menu.locator('img[alt="飞流套装"]').get_attribute("src"), "/assets/sets/Riptide.png")
            self.assertTrue(menu.evaluate("""m => {
              const bounds = m.closest('.shop-body').getBoundingClientRect(), box = m.getBoundingClientRect();
              return box.left >= bounds.left && box.right <= bounds.right && m.scrollWidth === m.clientWidth;
            }"""))
            self.widget.locator(".customized-info").click()
            self.assertFalse(menu.is_visible())
        self.page.set_viewport_size({"width": 320, "height": 720})
        self.widget.locator(".customized-set .dd-btn").click()
        self.click('.customized-set [data-val="Torrent"]', craft("ChoosePart", 1550))
        self.assertEqual(self.actions[-1], {"account": "first", "action": "chooseSet", "set": "Torrent"})
        self.assertEqual(self.widget.locator(".customized-set .dd-cur img").get_attribute("alt"), "飞流套装")
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "1,550")
        self.widget.locator(".customized-part .dd-btn").click()
        parts = self.widget.locator(".customized-part .dd-opt")
        self.assertEqual(parts.all_text_contents(), ["武器", "头盔", "铠甲", "项链", "戒指", "鞋子"])
        self.assertEqual(parts.evaluate_all("""options => options.map(option => [
            option.dataset.val, option.querySelector('img').getAttribute('src')
        ])"""), [[part, f"/assets/slots/{slot}.png"] for part, slot in tasks.CUSTOMIZED_EQUIP_PART_TO_SLOT.items()])
        self.click('.customized-part [data-val="Necklace"]', craft("ChooseProp", 1150))
        self.assertEqual(self.actions[-1]["part"], "Necklace")
        self.assertEqual(self.widget.locator(".customized-part .dd-cur").inner_text(), "项链")
        self.assertEqual(self.widget.locator(".customized-part .dd-cur img").get_attribute("src"),
                         "/assets/slots/necklace.png")
        self.assertEqual(self.widget.locator(".customized-main .dd-cur").inner_text(), "选择主属性")
        self.assertEqual(self.widget.locator(".customized-reset:visible").count(), 2)
        self.widget.locator('[data-customized-reset="set"]').click()
        self.assertIn("900 制作点", self.page.locator("#confirmMessage").inner_text())
        self.page.locator("#confirmModal .confirm-cancel").click()
        self.assertEqual(len(self.actions), 3)
        self.widget.locator(".customized-main .dd-btn").click()
        self.click('.customized-main [data-val="CriticalDamageRate"]', craft("RefreshSubProp", 850))
        self.assertEqual(self.actions[-1]["part"], "Necklace")
        self.assertEqual(self.actions[-1]["main"], "CriticalDamageRate")
        self.assertTrue(self.widget.locator(".customized-equip-reward").is_disabled())
        self.assertTrue(self.widget.evaluate("root => root.scrollWidth === root.clientWidth"))
        for width, theme in ((320, "dark"), (820, "light")):
            self.page.set_viewport_size({"width": width, "height": 850})
            self.page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
            icons = self.widget.locator(".customized-part .dd-cur img, .customized-main .dd-cur img")
            self.page.wait_for_function("""() => [...document.querySelectorAll('.customized-control .dd-cur img')]
                .every(img => img.complete && img.naturalWidth > 0)""")
            self.assertEqual(icons.count(), 2)
            self.assertTrue(icons.evaluate_all("""([part, main]) => {
                const a = part.getBoundingClientRect(), b = main.getBoundingClientRect();
                return a.width > 0 && a.width === b.width && a.height === b.height && a.left === b.left &&
                  getComputedStyle(part).filter === getComputedStyle(main).filter &&
                  [part, main].every(icon => {
                    const text = icon.nextElementSibling.getBoundingClientRect();
                    const image = icon.getBoundingClientRect();
                    return text.left > image.right && text.right <= icon.closest('button').getBoundingClientRect().right &&
                      Math.abs(text.top + text.bottom - image.top - image.bottom) < 2;
                  });
            }"""), (width, theme))
        self.widget.locator(".count-btn[data-d='1']").click()
        self.assertEqual(self.widget.locator(".customized-equip-count").input_value(), "21")
        self.widget.locator('[data-customized-reset="part"]').click()
        self.assertIn("700 制作点", self.page.locator("#confirmMessage").inner_text())
        self.click("#confirmAction", craft("ChoosePart", 850))
        self.assertEqual(self.actions[-1]["level"], "part")
        self.assertEqual(costs.all_text_contents(), ["×500", "×400", "×300", "×50"])

    def test_candidate_and_claimed_item_restrict_controls(self):
        self.click(".customized-equip-toggle", craft("ChooseSubProp", 800, rolled=True))
        self.assertEqual(self.widget.locator(".customized-reset:enabled").count(), 0)
        self.assertTrue(self.widget.locator(".customized-equip-reward").is_disabled())
        self.assertEqual(self.widget.locator(".eq-card").count(), 2)
        self.click('[data-customized-choice="candidate"]', craft("RefreshSubProp", 800, rolled=True))
        self.assertTrue(self.actions[-1]["accept"])
        self.assertTrue(self.widget.locator(".customized-equip-reward").is_enabled())
        self.widget.locator('[data-customized-reset="set"]').click()
        message = self.page.locator("#confirmMessage").inner_text()
        self.assertIn("1,200 制作点", message)
        self.assertIn("每次 50 点", message)
        self.page.locator("#confirmModal .confirm-cancel").click()
        self.click(".customized-equip-reward", craft("Rewarded", 800, rolled=True))
        self.assertEqual(self.widget.locator(".shop-body button:enabled").count(), 0)
        self.assertEqual(self.widget.locator(".customized-equip-reward").inner_text(), "已领取")

    def test_refresh_updates_points_and_keeps_last_candidate(self):
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 850))
        count = self.widget.locator(".customized-equip-count")
        count.fill("3")
        count.blur()
        self.replies.extend([
            craft("RefreshSubProp", 800, rolled=True), craft("ChooseSubProp", 750, rolled=True),
            craft("RefreshSubProp", 750, rolled=True), craft("ChooseSubProp", 700, rolled=True),
        ])
        self.widget.locator(".customized-equip-start").click()
        self.page.wait_for_function("""() =>
            document.querySelector('.customized-choice-btn:enabled') &&
            document.querySelector('.customized-points').textContent === '700'""")
        self.assertEqual([item["action"] for item in self.actions],
                         ["query", "refresh", "refresh", "chooseSub", "refresh"])
        self.assertFalse(self.actions[3]["accept"])
        self.assertTrue(self.widget.locator(".customized-equip-reward").is_disabled())
        self.assertTrue(count.is_enabled())

    def test_switch_during_refresh_detaches_old_buttons_and_keeps_results_on_the_owner(self):
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 850, rolled=True))
        self.begin_refresh(2)
        self.page.evaluate("window.oldStart = document.querySelector('.customized-equip-start'); void 0")
        self.switch_to("second")
        self.click(".customized-equip-toggle", craft("ChooseSet", 13))
        self.page.evaluate("oldStart.click()")
        self.respond("refresh", craft("ChooseSubProp", 800, rolled=True))
        self.respond("chooseSub", craft("RefreshSubProp", 800, rolled=True))
        self.respond("refresh", craft("ChooseSubProp", 750, rolled=True))
        self.page.wait_for_function("!ACCOUNTS.first.customizedEquipRun")
        self.page.evaluate("oldStart.click()")
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "13")
        self.assertEqual(self.widget.locator(".eq-card").count(), 0)
        self.assertTrue(self.widget.locator(".customized-set .dd-btn").is_enabled())
        self.assertEqual(self.page.evaluate("accountOptionCache('customizedEquip').stage"), "ChooseSet")
        self.switch_to("first")
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "750")
        self.assertEqual(self.widget.locator(".customized-choice-btn:enabled").count(), 2)
        self.assertEqual([r["action"] for r in self.actions if r["account"] == "second"], ["query"])
        self.assertEqual(sum(path == "/api/tasks" for path, _ in self.requests), 1)

    def test_first_load_is_shared_and_failure_can_retry_on_latest_account(self):
        self.page.reload()
        self.page.wait_for_function("typeof enterApp === 'function' && updateStartupReady")
        self.requests.clear()
        self.page.route("**/api/tasks", lambda route: route.fulfill(status=500, json={"detail": "暂不可用"}), times=1)
        self.page.evaluate("""() => {
          for (const account of ['first','second']) rememberAccount({account, status:{name:account}});
          enterApp();
          switchAccount('first');
          switchAccount('second');
          showSection('manual');
        }""")
        retry = self.page.locator("#taskList .act-options-retry")
        retry.wait_for()
        self.assertIn("任务列表加载失败", self.page.locator("#taskList").inner_text())
        self.assertEqual(self.widget.count(), 0)
        retry.click()
        self.widget.wait_for()
        self.assertEqual(self.widget.evaluate("e => e._customizedAccount"), "second")
        self.switch_to("first")
        self.assertEqual(sum(path == "/api/tasks" for path, _ in self.requests), 1)
        self.assertEqual(self.actions, [])

    def test_parallel_runs_and_replacement_login_ignore_late_responses(self):
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 850, rolled=True))
        self.begin_refresh()
        self.switch_to("second")
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 500, rolled=True))
        self.begin_refresh()
        self.widget.locator(".customized-equip-start").click()
        self.switch_to("first")
        self.assertEqual(self.widget.locator(".customized-equip-start").inner_text(), "停止")
        self.page.evaluate("rememberAccount({account:'first', status:{name:'new'}})")
        self.switch_to("first")
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 350, rolled=True))
        self.begin_refresh(1)
        self.respond("refresh", craft("ChooseSubProp", 800, rolled=True))
        self.respond("refresh", craft("ChooseSubProp", 450, rolled=True), "second")
        self.page.wait_for_function("!ACCOUNTS.second.customizedEquipRun")
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "350")
        self.assertEqual(self.widget.locator(".customized-equip-start").inner_text(), "停止")
        self.respond("refresh", craft("ChooseSubProp", 300, rolled=True))
        self.page.wait_for_function("!ACCOUNTS.first.customizedEquipRun")
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "300")
        self.switch_to("second")
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "450")
        self.assertEqual(self.widget.locator(".customized-choice-btn:enabled").count(), 2)
        self.assertNotIn("chooseSub", [r["action"] for r in self.actions])

    def test_refresh_reuses_both_cards_and_only_patches_candidate_stats(self):
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 850, rolled=True))
        self.page.evaluate("""() => {
          const root = document.querySelector('.customized-equip-widget');
          const nodes = () => [...root.querySelectorAll('.eq-card,.eq-img,.eq-main,.eq-score,.customized-choice-btn')];
          const originals = nodes();
          const currentSub = root.querySelector('.eq-sub');
          const geometry = () => nodes().map(n => [n.offsetTop, n.offsetLeft, n.offsetWidth, n.offsetHeight]);
          const initial = JSON.stringify(geometry());
          window.stableCards = () => currentSub.isConnected && originals.every((n,i) => nodes()[i] === n)
            && JSON.stringify(geometry()) === initial;
        }""")
        choices = self.widget.locator(".customized-choice-btn:enabled")
        candidate = self.widget.locator(".customized-equip-choice").last
        self.assertIn("等待刷新", candidate.inner_text())
        self.begin_refresh(2)
        first = craft("ChooseSubProp", 800, rolled=True)
        first["candidateCard"]["subProps"][0]["text"] = "4"
        first["candidateCard"]["auxScore"] = 41
        self.respond("refresh", first)
        self.page.wait_for_function("document.querySelector('.customized-equip-choice:last-child .eq-score').innerText === '41'")
        self.assertTrue(self.page.evaluate("stableCards()"))
        self.respond("chooseSub", craft("RefreshSubProp", 800, rolled=True))
        self.page.wait_for_function("!accountOptionCache('customizedEquip').hasCandidate")
        self.assertEqual(choices.count(), 0)
        self.assertTrue(self.page.evaluate("stableCards()"))
        self.assertEqual(candidate.locator(".eq-score").inner_text(), "41")
        self.assertEqual(candidate.locator(".eq-sub").first.inner_text(), "4")
        last = craft("ChooseSubProp", 750, rolled=True)
        last["candidateCard"]["subProps"][0]["text"] = "5"
        last["candidateCard"]["auxScore"] = 45
        self.respond("refresh", last)
        self.page.wait_for_function("!activeAcc().customizedEquipRun")
        self.assertTrue(self.page.evaluate("stableCards()"))
        self.assertEqual(candidate.locator(".eq-score").get_attribute("aria-label"), "副属性评分 45")
        self.assertEqual(candidate.locator(".eq-sub").first.inner_text(), "5")
        self.assertEqual(choices.count(), 2)
        self.hold_refresh = False
        self.click('[data-customized-choice="current"]', craft("RefreshSubProp", 750, rolled=True))
        self.assertIn("等待刷新", candidate.inner_text())
        self.assertEqual(choices.count(), 0)

    def test_switch_back_and_stop_between_rounds_clears_only_the_preview(self):
        self.click(".customized-equip-toggle", craft("RefreshSubProp", 850, rolled=True))
        self.begin_refresh()
        self.page.evaluate("requestDelayRuntime = {enabled:true, ms:60000, jitter:0}")
        self.respond("refresh", craft("ChooseSubProp", 800, rolled=True))
        self.respond("chooseSub", craft("RefreshSubProp", 800, rolled=True))
        self.page.wait_for_function("!accountOptionCache('customizedEquip').hasCandidate")
        self.switch_to("second")
        self.switch_to("first")
        self.assertIn("1 / 3", self.widget.locator(".customized-rule-hint").inner_text())
        self.assertEqual(self.widget.locator(".eq-sub").count(), 8)
        self.assertEqual(self.widget.locator(".customized-choice-btn:enabled").count(), 0)
        self.widget.locator(".customized-equip-start").click()
        self.page.wait_for_function("!activeAcc().customizedEquipRun")
        self.assertEqual(self.widget.locator(".eq-sub").count(), 4)
        self.assertEqual(self.widget.locator(".customized-choice-btn:enabled").count(), 0)
        self.assertTrue(self.widget.locator(".customized-equip-reward").is_enabled())
        self.assertEqual([r["action"] for r in self.actions], ["query", "refresh", "chooseSub"])

    def test_retries_account_switch_and_inventory_changes_do_not_mix_progress(self):
        self.click(".customized-equip-toggle", {"ok": False, "error": "加载失败"})
        self.click(".customized-rule-hint .act-options-retry", craft("ChoosePart"))
        self.page.evaluate("""() => {
          ACCOUNTS.first.roster = {items:[]};
          applyInventorySnapshot('first', {full:true,epoch:'offline',revision:1,items:[{id:'CEAP',count:3090}]});
          refreshFilterSchemeDropdowns();
        }""")
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "3,090")
        self.page.evaluate("activeAccount = 'second'; renderManualPanel(TASKS)")
        self.click(".customized-equip-toggle", craft("ChooseSet", 13))
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "13")
        self.assertEqual(self.widget.locator(".customized-reset:visible").count(), 0)
        self.page.evaluate("activeAccount = 'first'; renderManualPanel(TASKS)")
        self.assertEqual(self.widget.locator(".customized-points").inner_text(), "3,090")
        self.assertTrue(self.widget.locator(".customized-part .dd-btn").is_enabled())
        self.assertEqual([r["account"] for r in self.actions], ["first", "first", "second"])
