"""Manual mailbox controls using the real frontend and local responses."""
from urllib.parse import parse_qs, urlsplit

from backend import tasks
from tools.test_shop_buy_targets import ShopUIFixture


def letter(mid, sent, message, expiry=None):
    return {"id": mid, "sentMs": sent, "expiryMs": expiry, "message": message,
            "items": [{"id": "3", "name": "能源", "count": 50}]}


class MailboxUITests(ShopUIFixture):
    manual_tasks = [t for t in tasks.manual_tasks() if t["id"] == "claim_mail"]

    def setUp(self):
        self.boxes = {
            "first": {"revision": 1, "mails": [
                letter("middle", 200, "第7天的月签到回馈", 2140000000000),
                letter("old", 100, "佣兵团已发送能源。", 2150000000000),
                letter("new", 300, "团长能源补给到了。", 2160000000000),
                letter("expired", 400, "过期", 1),
            ]},
            "second": {"revision": 1, "mails": [letter("second-id", 100, "另一账号邮件")]},
        }
        self.claims, self.reads = [], []
        super().setUp()
        self.page.evaluate("showSection('manual')")
        self.root = self.page.locator("#mailbox-claim_mail")
        self.options = self.root.locator(".shop-toggle")
        self.sort = self.root.locator(".mailbox-sort")
        self.single = self.root.locator(".mailbox-state")
        self.batch = self.root.locator(".mailbox-claim")
        self.options.click()
        self.ready()

    def serve(self, route):
        url = urlsplit(route.request.url)
        if url.path == "/api/mail/options":
            query = parse_qs(url.query)
            email = query["account"][0]
            self.reads.append((email, query.get("refresh") == ["1"]))
            return route.fulfill(json=self.boxes[email])
        if url.path == "/api/tasks/run":
            self.claims.append(route)
            return
        return super().serve(route)

    def ready(self):
        self.page.wait_for_function("""() => {
            const cache = accountOptionCache("mailbox");
            return cache?.data && !cache.claiming && !cache.pending;
        }""")

    def order(self):
        return self.single.evaluate_all("els => els.map(btn => btn.dataset.mailId)")

    def submit(self, button, params):
        with self.page.expect_request("**/api/tasks/run"):
            button.click()
        self.assertEqual(self.claims[-1].request.post_data_json, {
            "account": "first", "taskIds": ["claim_mail"], "params": params,
        })
        self.assertTrue(self.batch.is_disabled())
        self.assertTrue(self.single.evaluate_all("els => els.every(el => el.disabled)"))

    def confirm(self, *ids):
        box = self.boxes["first"]
        box["revision"] += 1
        box["mails"] = [m for m in box["mails"] if m["id"] not in ids]
        self.claims[-1].fulfill(json={"results": [{
            "id": "claim_mail", "name": "邮件领取", "ok": True, "detail": f"共领取 {len(ids)} 封邮件",
        }]})

    def test_sort_is_local_and_single_then_batch_claim_exact_targets(self):
        self.assertEqual(self.root.locator(".tname").inner_text(), "邮件领取")
        self.assertEqual(self.order(), ["new", "middle", "old"])
        self.assertIn("最新在前", self.sort.inner_text())
        self.sort.click()
        self.assertEqual(self.order(), ["old", "middle", "new"])
        self.assertIn("最早在前", self.sort.inner_text())
        self.assertEqual(self.reads, [("first", False), ("first", True)])
        self.assertEqual(self.claims, [])
        self.submit(self.single.first, {"claim_mail": {"mailId": "old"}})
        self.assertEqual(self.single.all_text_contents(), ["领取中", "待领取", "待领取"])
        self.assertEqual(self.batch.inner_text(), "一键领取")
        self.single.last.evaluate("el => el.click()")
        self.batch.evaluate("el => el.click()")
        self.assertEqual(len(self.claims), 1)
        self.confirm("old")
        self.ready()
        self.assertEqual(self.order(), ["middle", "new"])
        self.assertTrue(self.single.first.is_enabled())
        self.page.locator("#log").get_by_text("[邮件领取] 共领取 1 封邮件", exact=True).wait_for(state="attached")
        self.sort.click()
        self.assertEqual(self.order(), ["new", "middle"])
        self.submit(self.batch, {})
        self.assertEqual(self.batch.inner_text(), "领取中…")
        self.confirm("new", "middle")
        self.ready()
        self.assertEqual(self.order(), [])
        self.assertTrue(self.batch.is_disabled())
        self.assertTrue(self.sort.is_disabled())
        self.root.get_by_text("暂无待领取邮件", exact=True).wait_for()
        self.assertEqual(sum(refresh for _, refresh in self.reads), 1)

    def test_single_failure_keeps_selection_available_and_rechecks_revision(self):
        self.submit(self.single.first, {"claim_mail": {"mailId": "new"}})
        self.claims[-1].fulfill(status=503, json={"detail": "领取超时"})
        self.ready()
        self.assertTrue(self.batch.is_enabled())
        self.assertTrue(self.single.first.is_enabled())
        self.assertEqual(self.order(), ["new", "middle", "old"])
        self.page.locator("#log .l-err").filter(has_text="领取邮件失败：领取超时").wait_for(state="attached")
        self.sort.click()
        self.boxes["first"]["mails"] = [letter("second", 200, "第二封"), letter("first", 100, "第一封")]
        self.boxes["first"]["revision"] += 1
        self.page.evaluate("document.getElementById('mailbox-claim_mail')._updateMailbox(2)")
        self.ready()
        self.assertEqual(self.order(), ["first", "second"])
        self.assertEqual(len(self.claims), 1)

    def test_switch_during_single_claim_keeps_order_and_rewards_per_account(self):
        self.sort.click()
        self.submit(self.single.first, {"claim_mail": {"mailId": "old"}})
        self.page.evaluate("activeAccount='second'; renderManualPanel(TASKS)")
        self.options.click()
        self.ready()
        self.assertEqual(self.order(), ["second-id"])
        self.assertTrue(self.single.is_enabled())
        self.assertIn("最新在前", self.sort.inner_text())
        self.confirm("old")
        self.page.wait_for_function("!accountOptionCache('mailbox', 'first').claiming")
        self.assertEqual(self.order(), ["second-id"])
        self.page.evaluate("activeAccount='first'; renderManualPanel(TASKS)")
        self.assertEqual(self.order(), ["middle", "new"])
        self.assertIn("最早在前", self.sort.inner_text())
        self.assertTrue(self.batch.is_enabled())

    def test_toolbar_and_claim_buttons_fit_narrow_and_wide_layouts(self):
        for width in (320, 390, 1060):
            with self.subTest(width=width):
                self.page.set_viewport_size({"width": width, "height": 850})
                self.assertTrue(self.root.evaluate("""root => {
                    const rect = (el, selector) => el.querySelector(selector).getBoundingClientRect();
                    const bar = rect(root, '.mailbox-toolbar'), sort = rect(root, '.mailbox-sort');
                    return root.scrollWidth <= root.clientWidth + 1 && Math.abs(bar.right - sort.right) < 1
                        && rect(root, '.mailbox-feedback').right <= sort.left
                        && [...root.querySelectorAll('.mailbox-row')].every(row => {
                            const btn = rect(row, '.mailbox-state');
                            return rect(row, 'strong').right <= rect(row, '.mailbox-expiry').left
                                && rect(row, '.mailbox-rewards').right <= btn.left
                                && btn.right <= row.getBoundingClientRect().right
                                && btn.height >= 26;
                        });
                }"""))

    def test_long_mailbox_keeps_position_and_multireward_button_reachable(self):
        self.page.set_viewport_size({"width": 320, "height": 800})
        rows = [letter(f"id-{i}", i, "多件附件的邮件，标题很长") for i in range(30)]
        for row in rows:
            row["items"] *= 4
        self.boxes["first"].update(revision=2, mails=rows)
        self.page.evaluate("document.getElementById('mailbox-claim_mail')._updateMailbox(2)")
        self.ready()
        listing = self.root.locator(".mailbox-list")
        listing.evaluate("el => el.scrollTop = 800")
        before = listing.evaluate("el => el.scrollTop")
        self.assertEqual(before, 800)
        row = self.root.locator(".mailbox-row").nth(12)
        self.assertTrue(row.evaluate("""el => {
            const rewards = el.querySelector('.mailbox-rewards');
            const btn = el.querySelector('.mailbox-state').getBoundingClientRect();
            return rewards.scrollWidth > rewards.clientWidth && rewards.getBoundingClientRect().right <= btn.left
                && btn.right <= el.getBoundingClientRect().right && el.scrollWidth <= el.clientWidth + 1;
        }"""))
        self.submit(self.single.nth(12), {"claim_mail": {"mailId": "id-17"}})
        self.confirm("id-17")
        self.ready()
        self.assertAlmostEqual(listing.evaluate("el => el.scrollTop"), before, delta=1)
        self.assertEqual(self.order()[12], "id-16")
        self.sort.click()
        self.assertEqual(listing.evaluate("el => el.scrollTop"), 0)
        self.assertEqual(self.order()[0], "id-0")
