"""Saved-account selection, parallel login and account management in the real UI."""
from contextlib import ExitStack
import json
import mimetypes
from pathlib import Path
import unittest
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://account-delete.invalid'


class AccountDeleteUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.saved = [{'account': email, 'name': name, 'hasToken': True}
                      for email, name in [('first@example.com', '甲'), ('second@example.com', '乙')]]
        self.saved[0]['avatar'] = '/assets/avatars/H001.png'
        self.login_requests, self.pending_logins = [], {}
        self.deletions, self.errors, self.unexpected = [], [], []
        self.delete_error = False
        self.context = self.browser.new_context(viewport={'width': 390, 'height': 844}, has_touch=True)
        self.addCleanup(self.context.close)
        self.context.add_init_script("window.confirm = () => { throw new Error('Native confirm unavailable'); };")
        self.context.route('**/*', self.serve)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.goto(ORIGIN)
        self.page.wait_for_function("updateStartupReady && SAVED_ACCTS.length === 2 && $('toolboxHome').dataset.bound")

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertEqual(self.unexpected, [])

    def serve(self, route):
        url = urlsplit(route.request.url)
        path = unquote(url.path)
        if url.netloc != urlsplit(ORIGIN).netloc:
            self.unexpected.append(route.request.url)
            route.abort()
            return
        if path in ('/api/login/saved', '/api/login'):
            body = route.request.post_data_json
            self.login_requests.append((path, body))
            self.pending_logins[body['account']] = route
            return
        if path == '/api/accounts/delete':
            self.deletions.append(route.request.post_data_json)
            if self.delete_error:
                route.fulfill(status=500, content_type='application/json', body=json.dumps({'detail': '测试删除失败'}))
                return
            email = self.deletions[-1]['account']
            self.saved = [a for a in self.saved if a['account'] != email]
            route.fulfill(content_type='application/json', body='{"ok":true}')
            return
        if path.startswith('/api/'):
            responses = {
                '/api/accounts': {'accounts': self.saved}, '/api/preferences': {'settings': {}},
                '/api/config': {'platform': 'android', 'version': 'test'},
                '/api/update/status': {'testServer': True, 'available': False},
                '/api/update/check': {'testServer': True, 'available': False},
                '/api/resources/status': {'phase': 'ready'},
                '/api/tasks': {'toggle': [], 'manual': []}, '/api/accounts/start': {'ok': True},
                '/api/accounts/logout': {'ok': True},
                '/api/roster': {'heroes': [], 'items': []}, '/api/status': {'status': {}},
                '/api/logs/auto': {'entries': [], 'logSeq': 0},
            }
            if path not in responses:
                self.unexpected.append(path)
            route.fulfill(content_type='application/json', body=json.dumps(responses.get(path, {})))
            return
        file = ROOT / 'frontend/index.html' if path == '/' else (
            ROOT / 'frontend' / path.removeprefix('/static/') if path.startswith('/static/')
            else ROOT / path.lstrip('/'))
        if not file.resolve().is_relative_to(ROOT) or not file.is_file():
            self.unexpected.append(path)
            route.abort()
            return
        route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or 'application/octet-stream')

    def open_saved_delete(self):
        if not self.page.locator('#loginCredentials').is_visible():
            self.page.get_by_role('button', name='账号密码登录').click()
        if not self.page.locator('#savedAccts').is_visible():
            self.page.locator('#acctCaret').click()
        self.page.locator('.sa-del[data-del="first@example.com"]').tap()
        expect(self.page.locator('#confirmModal')).to_be_visible()
        expect(self.page.locator('#confirmMessage')).to_contain_text('first@example.com')
        self.assertEqual(self.deletions, [])

    def show_online_account(self):
        self.page.evaluate("""() => {
            rememberAccount({account:'first@example.com', status:{name:'甲'}});
            activeAccount='first@example.com'; enterApp(); renderAccountSwitcher(); setDrawer(true);
        }""")
        self.page.locator('#accCurrentBtn').click()

    def finish_login(self, email, *, error=None):
        route = self.pending_logins.pop(email)
        if error:
            route.fulfill(status=401, json={'detail': error})
            return
        record = next((row for row in self.saved if row['account'] == email), {})
        route.fulfill(json={'account': email, 'status': {'name': record.get('name') or email,
                                                        'avatar': record.get('avatar')},
                            'connection': {'connected': True}})

    def chosen(self, email):
        return self.page.locator('.saved-login-option').filter(
            has=self.page.locator(f'input[data-account="{email}"]'))

    def start_selected(self, emails):
        for email in emails:
            tile = self.chosen(email)
            if not tile.get_by_role('checkbox').is_checked():
                tile.click()
        with ExitStack() as requests:
            for email in emails:
                requests.enter_context(self.page.expect_request(
                    lambda req, account=email: urlsplit(req.url).path == '/api/login/saved'
                    and req.post_data_json['account'] == account, timeout=5000))
            self.page.locator('#loginBtn').click()
        self.assertCountEqual(list(self.pending_logins), emails)

    def open_switcher(self):
        if self.page.locator('#menuBtn').is_visible() and 'collapsed' in self.page.locator('#sidebar').get_attribute('class'):
            self.page.locator('#menuBtn').click()
        if self.page.locator('#accPop').is_hidden():
            self.page.locator('#accCurrentBtn').click()

    def test_parallel_login_enters_on_first_success_and_keeps_pending_detail_and_return(self):
        self.saved.extend([{'account': 'unused@example.com', 'hasToken': True},
                           {'account': 'password@example.com', 'hasToken': False},
                           {'account': 'broken@example.com', 'hasToken': True, 'tokenError': True}])
        self.page.evaluate("initAccounts()")
        first, second = [row['account'] for row in self.saved[:2]]
        self.assertTrue(self.page.locator('#loginCredentials').is_hidden())
        self.assertTrue(self.page.locator('#loginBtn').is_disabled())
        expect(self.page.locator('.saved-login-option')).to_have_count(3)
        expect(self.chosen('unused@example.com')).to_be_visible()
        expect(self.chosen(first).locator('img')).to_have_attribute('src', self.saved[0]['avatar'])
        self.start_selected([first, second])
        self.finish_login(second)
        expect(self.page.locator('#loginView')).to_be_hidden()
        self.assertEqual(self.page.evaluate('activeAccount'), second)
        self.open_switcher()
        pending = self.page.locator(f'.acc-item[data-email="{first}"]')
        expect(pending.locator('.acc-connection.is-disconnected')).to_be_visible()
        expect(self.page.locator('.acc-item')).to_have_count(2)
        expect(self.page.locator(f'.acc-item[data-email="{second}"] .acc-connection.is-connected')).to_be_visible()
        pending.click()
        expect(self.page.locator('#account')).to_have_value(first)
        expect(self.page.locator('#loginBtn')).to_be_disabled()
        self.page.locator('#loginCancel').click()
        expect(self.page.locator('#loginView')).to_be_hidden()
        self.finish_login(first)
        self.page.wait_for_function("Object.keys(ACCOUNTS).length === 2")
        self.assertEqual(self.page.evaluate('activeAccount'), second)
        self.assertEqual(len(self.login_requests), 2)
        self.open_switcher()
        self.page.locator('#accCurrentBtn').click()
        self.page.locator('#logoutBtn').click()
        self.page.wait_for_function('Object.keys(ACCOUNTS).length === 1')
        self.open_switcher()
        expect(self.page.locator('.acc-item')).to_have_count(1)
        expect(self.page.locator(f'.acc-item[data-email="{first}"]')).to_be_visible()
        self.assertTrue(self.page.evaluate('email => Boolean(savedAccount(email))', second))

    def test_accounts_requiring_password_remain_in_password_login_chooser(self):
        self.saved[0]['hasToken'] = False
        self.saved[1]['tokenError'] = True
        self.page.evaluate("initAccounts()")
        expect(self.page.locator('#loginCredentials')).to_be_visible()
        expect(self.page.locator('#savedLoginGrid')).to_be_hidden()
        expect(self.page.locator('#loginModeSwitch')).to_be_hidden()
        self.page.locator('#acctCaret').click()
        expect(self.page.locator('.sa-opt')).to_have_count(2)
        email = self.saved[1]['account']
        self.page.locator(f'.sa-opt[data-email="{email}"]').click()
        expect(self.page.locator('#account')).to_have_value(email)
        self.page.locator('#loginBtn').click()
        self.assertEqual(self.login_requests, [])
        self.page.locator('#password').fill('replacement')
        with self.page.expect_request('**/api/login'):
            self.page.locator('#loginBtn').click()
        self.finish_login(email)
        self.open_switcher()
        expect(self.page.locator('.acc-item')).to_have_count(1)
        expect(self.page.locator(f'.acc-item[data-email="{email}"]')).to_be_visible()

    def test_failed_member_can_return_and_retry_with_password(self):
        first, second = [row['account'] for row in self.saved]
        self.start_selected([first, second])
        self.finish_login(first, error='登录凭证已失效')
        expect(self.chosen(first)).to_have_count(0)
        self.finish_login(second)
        expect(self.page.locator('#loginView')).to_be_hidden()
        self.open_switcher()
        failed = self.page.locator(f'.acc-item[data-email="{first}"]')
        expect(failed.locator('.acc-connection.is-disconnected')).to_be_visible()
        failed.click()
        expect(self.page.locator('#account')).to_have_value(first)
        expect(self.page.locator('#loginStatus')).to_contain_text('凭证已失效')
        self.page.locator('#password').fill('replacement')
        with self.page.expect_request('**/api/login'):
            self.page.locator('#loginBtn').click()
        self.assertEqual(self.login_requests[-1], ('/api/login', {'account': first, 'password': 'replacement'}))
        self.finish_login(first)
        expect(self.page.locator('#loginView')).to_be_hidden()
        self.assertEqual(self.page.evaluate('activeAccount'), first)

    def test_temporary_saved_login_failure_leaves_the_avatar_available_for_retry(self):
        email = self.saved[0]['account']
        self.start_selected([email])
        self.pending_logins.pop(email).fulfill(status=503, json={'detail': '登录服务暂时不可用'})
        expect(self.page.locator('#loginStatus')).to_contain_text('暂时不可用')
        expect(self.chosen(email).get_by_role('checkbox')).to_be_checked()
        self.start_selected([email])
        self.finish_login(email)
        expect(self.page.locator('#loginView')).to_be_hidden()
        self.open_switcher()
        expect(self.page.locator('.acc-item')).to_have_count(1)

    def test_login_status_stays_below_actions_without_moving_them(self):
        panel = self.page.locator('#loginPanel')
        status = self.page.locator('#loginStatus')
        for adding, width, height in ((False, 1280, 800), (True, 320, 568)):
            self.page.set_viewport_size({'width': width, 'height': height})
            if adding:
                self.show_online_account()
                self.page.locator('#accAddBtn').click()
            self.assertEqual(self.page.locator('#loginCancel').is_visible(), adding)
            for mode in ('saved', 'password'):
                with self.subTest(adding=adding, mode=mode):
                    if mode == 'password':
                        self.page.get_by_role('button', name='账号密码登录').click()
                    expect(panel).to_have_attribute('data-login-mode', mode)
                    panel.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
                    actions = panel.locator('#loginBtn:visible, #loginCancel:visible, #loginModeSwitch:visible').all()
                    initial = [button.bounding_box() for button in actions]
                    messages = [('正在登录…', 'pending'),
                                ('登录失败：无法连接游戏服务器，请检查网络连接后再次尝试。', 'err'),
                                ('', 'hint')]
                    for message, kind in messages:
                        self.page.evaluate("([text, kind]) => loginStatus(text, kind)", [message, kind])
                        if message:
                            expect(status).to_be_visible()
                            self.assertGreaterEqual(status.bounding_box()['y'],
                                                    max(box['y'] + box['height'] for box in initial))
                        for button, box in zip(actions, initial):
                            self.assertAlmostEqual(button.bounding_box()['y'], box['y'], delta=1)

    def test_saved_grid_centers_wraps_and_scrolls_while_login_stays_visible(self):
        first = self.saved.pop(0)
        self.page.evaluate("initAccounts()")
        tile = self.chosen(self.saved[0]['account'])
        expect(tile.get_by_role('checkbox')).to_be_checked()
        expect(tile.locator('.saved-login-name')).to_have_text(self.saved[0]['name'])
        self.assertEqual(tile.locator('img').count(), 0)
        for width in (390, 1024):
            self.page.set_viewport_size({'width': width, 'height': 740})
            rect = tile.bounding_box()
            self.assertAlmostEqual(rect['x'] + rect['width'] / 2, width / 2, delta=3)
        self.saved.append(first)
        self.page.evaluate("initAccounts()")
        left, right = [item.bounding_box() for item in self.page.locator('.saved-login-option').all()]
        self.assertAlmostEqual(left['y'], right['y'], delta=2)
        self.assertGreater(right['x'], left['x'])
        self.saved.extend({'account': f'user{i}@example.com', 'hasToken': True} for i in range(50))
        self.page.set_viewport_size({'width': 320, 'height': 568})
        self.page.evaluate("initAccounts()")
        self.assertTrue(self.page.locator('#savedLoginGrid').evaluate(
            "el => el.scrollHeight > el.clientHeight && el.scrollWidth <= el.clientWidth + 1"))
        expect(self.page.locator('#loginBtn')).to_be_in_viewport()
        self.page.get_by_role('button', name='账号密码登录').click()
        expect(self.page.locator('#password')).to_be_visible()
        self.page.locator('#loginModeSwitch').click()
        expect(self.page.locator('#savedLoginGrid')).to_be_visible()

    def test_no_accounts_shows_original_password_login(self):
        self.saved.clear()
        self.page.evaluate("initAccounts()")
        expect(self.page.locator('#loginCredentials')).to_be_visible()
        expect(self.page.locator('#loginModeSwitch')).to_be_hidden()
        self.page.locator('#account').fill('new@example.com')
        self.page.locator('#password').fill('password')
        with self.page.expect_request('**/api/login'):
            self.page.locator('#password').press('Enter')
        self.finish_login('new@example.com')
        expect(self.page.locator('#loginView')).to_be_hidden()
        self.assertEqual(self.page.evaluate('activeAccount'), 'new@example.com')

    def test_login_cancel_button_backdrop_and_escape_never_delete(self):
        for cancel in ('button', 'backdrop', 'escape'):
            self.open_saved_delete()
            if cancel == 'escape':
                self.page.keyboard.press('Escape')
            else:
                selector = '.confirm-actions [data-confirm-cancel]' if cancel == 'button' else '.confirm-backdrop'
                self.page.locator(selector).click(position={'x': 5, 'y': 5})
            expect(self.page.locator('#confirmModal')).to_be_hidden()
            self.assertEqual(self.deletions, [])
            self.assertEqual(self.page.evaluate('SAVED_ACCTS.length'), 2)

    def test_login_confirm_deletes_only_selected_account(self):
        self.open_saved_delete()
        self.page.locator('#confirmAction').tap()
        self.page.wait_for_function('SAVED_ACCTS.length === 1')
        self.assertEqual(self.deletions, [{'account': 'first@example.com'}])
        self.assertEqual(self.page.evaluate('SAVED_ACCTS[0].account'), 'second@example.com')
        self.assertEqual(self.page.locator('.sa-del[data-del="first@example.com"]').count(), 0)
        expect(self.page.locator('#loginView')).to_be_visible()

    def test_login_failed_delete_keeps_account_and_shows_toast(self):
        self.delete_error = True
        self.open_saved_delete()
        self.page.locator('#confirmAction').tap()
        expect(self.page.locator('#messageToastRegion')).to_contain_text('删除账号失败：测试删除失败')
        self.assertEqual(self.page.evaluate('SAVED_ACCTS.length'), 2)
        self.assertEqual(self.page.locator('.sa-del[data-del="first@example.com"]').count(), 1)

    def test_online_cancel_then_confirm_uses_same_dialog(self):
        self.show_online_account()
        self.page.locator('.acc-x[data-del="first@example.com"]').tap()
        expect(self.page.locator('#confirmModal')).to_be_visible()
        expect(self.page.locator('#confirmMessage')).to_contain_text('将下线 first@example.com')
        self.assertEqual(self.deletions, [])
        self.page.locator('.confirm-actions [data-confirm-cancel]').tap()
        self.assertTrue(self.page.evaluate("!!ACCOUNTS['first@example.com']"))
        self.page.evaluate('setDrawer(true)')
        self.page.locator('#accCurrentBtn').click()
        self.page.locator('.acc-x[data-del="first@example.com"]').tap()
        self.page.locator('#confirmAction').tap()
        self.page.wait_for_function("!ACCOUNTS['first@example.com']")
        expect(self.page.locator('#loginView')).to_be_visible()
        self.assertEqual(self.deletions, [{'account': 'first@example.com'}])
        self.assertEqual(self.page.evaluate('SAVED_ACCTS[0].account'), 'second@example.com')

    def test_online_failed_delete_preserves_connected_account(self):
        self.delete_error = True
        self.show_online_account()
        self.page.locator('.acc-x[data-del="first@example.com"]').tap()
        self.page.locator('#confirmAction').tap()
        expect(self.page.locator('#messageToastRegion')).to_contain_text('删除账号失败：测试删除失败')
        self.assertTrue(self.page.evaluate("!!ACCOUNTS['first@example.com']"))
        self.assertEqual(self.page.evaluate('activeAccount'), 'first@example.com')
        self.assertEqual(self.page.evaluate('SAVED_ACCTS.length'), 2)


if __name__ == '__main__':
    unittest.main()
