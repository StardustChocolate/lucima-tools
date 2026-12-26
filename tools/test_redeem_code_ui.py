"""Offline UI coverage for the shared redeem-code refresh button."""
from urllib.parse import urlsplit

from backend import tasks
from tools.test_shop_buy_targets import ShopUIFixture


def table(version, code="ArkTEST1234", **fields):
    return {"syncRevision": version, "lastUpdated": "2026-12-14T10:00:00Z",
            "codes": [{"code": code, "status": "pending"}], **fields}


class RedeemCodeUITests(ShopUIFixture):
    def setUp(self):
        self.refreshes = []
        super().setUp()
        self.page.evaluate("""data => {
            applyRedeemCodes("first", data);
            for (const account of Object.values(ACCOUNTS)) account.activationStarted = true;
        }""", table(1))
        self.root = self.page.locator("#auto-redeem_code")
        self.root.locator(".redeem-code-toggle").click()
        self.button = self.root.get_by_role("button", name="刷新兑换码")
        self.codes = self.root.locator(".redeem-code-row code")

    def serve(self, route):
        path = urlsplit(route.request.url).path
        if path == "/api/tasks":
            enabled = [t for t in tasks.toggle_tasks() if t["id"] == "redeem_code"]
            return route.fulfill(json={"toggle": enabled, "manual": [], "buyTargets": tasks.BUY_TARGETS})
        if path == "/api/redeem-codes/refresh":
            self.refreshes.append(route)
            return
        return super().serve(route)

    def begin(self):
        with self.page.expect_request("**/api/redeem-codes/refresh"):
            self.button.click()
        self.assertTrue(self.button.is_disabled())
        self.assertEqual(self.button.get_attribute("aria-busy"), "true")
        self.assertTrue(self.button.evaluate("el => el.classList.contains('loading')"))
        request = self.refreshes[-1].request
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.post_data_json, {"account": "first"})
        return self.refreshes[-1]

    def test_open_is_local_refresh_is_single_and_keeps_table_visible(self):
        for width in (320, 390, 1100):
            self.page.set_viewport_size({"width": width, "height": 800})
            self.assertTrue(self.root.locator(".act-option-head").evaluate("""el => {
                const box = el.getBoundingClientRect(), label = el.firstElementChild.getBoundingClientRect();
                const button = el.lastElementChild.getBoundingClientRect();
                return label.right < button.left && Math.abs(box.right - button.right) < 1
                    && Math.abs(label.top - button.top) < button.height && box.right <= innerWidth;
            }"""))
        self.page.set_viewport_size({"width": 390, "height": 800})
        self.assertEqual(self.refreshes, [])
        grid = self.root.locator(".redeem-code-table")
        grid.evaluate("el => el.scrollLeft = 90")
        route = self.begin()
        self.assertEqual(self.codes.all_text_contents(), ["ArkTEST1234"])
        self.page.evaluate("data => applyRedeemCodes('first', data)", table(2))
        self.assertTrue(self.button.is_disabled())
        self.button.evaluate("el => el.click()")
        self.root.locator(".redeem-code-toggle").click()
        self.root.locator(".redeem-code-toggle").click()
        self.assertTrue(self.button.is_disabled())
        route.fulfill(json={"redeemCodes": table(3, "ArkNEW1234")})
        self.page.get_by_text("兑换码列表已刷新", exact=True).wait_for()
        self.assertEqual(self.codes.all_text_contents(), ["ArkNEW1234"])
        self.assertAlmostEqual(grid.evaluate("el => el.scrollLeft"), 90, delta=1)
        self.assertEqual(self.button.get_attribute("aria-busy"), "false")
        self.assertTrue(self.button.is_enabled())
        self.assertEqual(len(self.refreshes), 1)
        self.assertFalse(self.root.locator(".switch-in").is_checked())
        self.assertFalse(any(path in ("/api/toggles", "/api/tasks/auto", "/api/status/refresh")
                             for path, _ in self.requests))

    def test_failed_refresh_preserves_table_and_can_retry(self):
        self.begin().fulfill(json={"redeemCodes": table(2, refreshError="连接兑换码服务超时")})
        self.root.get_by_text("连接兑换码服务超时", exact=True).wait_for()
        self.assertEqual(self.codes.all_text_contents(), ["ArkTEST1234"])
        self.assertFalse(self.page.locator(".message-toast.ok").count())
        self.begin().fulfill(status=503, json={"detail": "服务暂不可用"})
        self.page.get_by_text("刷新兑换码失败：服务暂不可用", exact=True).wait_for()
        self.assertEqual(self.codes.all_text_contents(), ["ArkTEST1234"])
        self.begin().fulfill(json={"redeemCodes": table(3, codes=[])})
        self.root.get_by_text("当前没有可用兑换码", exact=True).wait_for()
        self.assertEqual(self.root.locator(".notice.err").count(), 0)
        self.assertTrue(self.button.is_enabled())

    def test_late_manual_result_cannot_replace_a_newer_sync(self):
        route = self.begin()
        self.page.evaluate("data => applyRedeemCodes('first', data)", table(3, "ArkNEW1234"))
        route.fulfill(json={"redeemCodes": table(2)})
        self.page.wait_for_function("!redeemCodeRefreshing")
        self.assertEqual(self.codes.all_text_contents(), ["ArkNEW1234"])
        self.assertEqual(self.page.locator(".message-toast").count(), 0)
        self.assertTrue(self.button.is_enabled())

    def test_switching_accounts_keeps_refresh_shared_but_rewards_separate(self):
        route = self.begin()
        self.page.evaluate("""data => {
            activeAccount = "second";
            applyRedeemCodes("second", data);
            renderAutoPanel(TOGGLE_TASKS);
        }""", table(2, "ArkOTHER1234"))
        self.root.locator(".redeem-code-toggle").click()
        self.assertTrue(self.button.is_disabled())
        route.fulfill(json={"redeemCodes": table(2, codes=[
            {"code": "ArkNEW1234", "status": "redeemed", "detail": "专属奖励"}])})
        self.page.wait_for_function("!redeemCodeRefreshing")
        self.assertTrue(self.button.is_enabled())
        self.assertEqual(self.codes.all_text_contents(), ["ArkOTHER1234"])
        self.assertEqual(self.page.locator(".message-toast").count(), 0)
        self.page.evaluate("activeAccount = 'first'; renderAutoPanel(TOGGLE_TASKS)")
        self.root.get_by_text("专属奖励", exact=True).wait_for()
        self.assertEqual(len(self.refreshes), 1)
