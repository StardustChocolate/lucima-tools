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
        # The mock route sends all startup assets through Playwright, including the film.
        self.page.set_default_navigation_timeout(15000)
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
        expect(self.page.locator('#appView:not([inert])')).to_be_visible(timeout=10000)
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
        expect(self.page.locator('.lci-root')).to_have_count(1)
        expect(self.page.locator('.lci-frame')).to_have_attribute('data-layout', 'phone')
        self.assertTrue(self.page.locator('#loginView').evaluate('el => el.inert'))
        self.finish_login(second)
        expect(self.page.locator('#loginView')).to_be_hidden()
        self.assertEqual(self.page.evaluate('activeAccount'), second)
        self.open_switcher()
        expect(self.page.locator('.lci-root')).to_have_count(0)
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
        expect(self.page.locator('.lci-root')).to_have_count(0)
        self.page.locator('#password').fill('replacement')
        with self.page.expect_request('**/api/login'):
            self.page.locator('#loginBtn').click()
        expect(self.page.locator('.lci-root')).to_have_count(1)
        self.finish_login(email)
        self.open_switcher()
        expect(self.page.locator('.acc-item')).to_have_count(1)
        expect(self.page.locator(f'.acc-item[data-email="{email}"]')).to_be_visible()

    def test_failed_member_can_return_and_retry_with_password(self):
        first, second = [row['account'] for row in self.saved]
        self.start_selected([first, second])
        self.finish_login(first, error='登录凭证已失效')
        expect(self.chosen(first)).to_have_count(0)
        expect(self.page.locator('.lci-root')).to_have_count(1)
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
        expect(self.page.locator('.lci-root')).to_have_count(0)
        self.assertEqual(self.login_requests[-1], ('/api/login', {'account': first, 'password': 'replacement'}))
        self.finish_login(first)
        expect(self.page.locator('#loginView')).to_be_hidden()
        self.assertEqual(self.page.evaluate('activeAccount'), first)

    def test_temporary_saved_login_failure_leaves_the_avatar_available_for_retry(self):
        email = self.saved[0]['account']
        self.start_selected([email])
        self.pending_logins.pop(email).fulfill(status=503, json={'detail': '登录服务暂时不可用'})
        expect(self.page.locator('#loginStatus')).to_contain_text('暂时不可用')
        expect(self.page.locator('.lci-root, #loginView[inert], #appView[inert]')).to_have_count(0, timeout=10000)
        expect(self.chosen(email).get_by_role('checkbox')).to_be_checked()
        self.start_selected([email])
        self.finish_login(email)
        expect(self.page.locator('#loginView')).to_be_hidden()
        self.open_switcher()
        expect(self.page.locator('.acc-item')).to_have_count(1)

    def test_fast_success_and_failure_wait_for_the_last_intro_frame(self):
        if not self.page.evaluate("""document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"')"""):
            self.skipTest('H.264 playback unavailable')
        email = self.saved[0]['account']
        for failure in (True, False):
            with self.subTest(failure=failure):
                self.start_selected([email])
                self.page.evaluate("""() => {
                    const root = document.querySelector('.lci-root');
                    const film = root.querySelector('video');
                    window.exitFrame = null;
                    new MutationObserver(() => {
                        exitFrame = [root.dataset.phase, film.currentTime];
                    }).observe(root, {attributes:true, attributeFilter:['data-phase']});
                }""")
                if failure:
                    self.pending_logins.pop(email).fulfill(status=503, json={'detail': '请重试'})
                    expect(self.page.locator('#loginStatus')).to_contain_text('请重试')
                else:
                    self.finish_login(email)
                    self.page.wait_for_function("activeAccount && !loginPending.size")
                self.page.wait_for_function("document.querySelector('.lci-live')?.currentTime > 1")
                expect(self.page.locator('.lci-root')).to_have_attribute('data-phase', 'intro')
                expect(self.page.locator('#appView')).to_be_hidden()
                self.page.wait_for_function("window.exitFrame !== null", timeout=9000)
                phase, elapsed = self.page.evaluate('window.exitFrame')
                self.assertEqual(phase, 'return' if failure else 'release')
                self.assertGreaterEqual(elapsed, 7.49)
                expect(self.page.locator('.lci-root, #loginView[inert], #appView[inert]')).to_have_count(0)
                if failure:
                    expect(self.page.locator('#loginStatus.err')).to_be_visible()
                    expect(self.page.locator('#loginBtn')).to_be_enabled()
                else:
                    expect(self.page.locator('#appView')).to_be_visible()

    def test_slow_login_loops_title_and_returns_on_error(self):
        if not self.page.evaluate("""document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"')"""):
            self.skipTest('H.264 playback unavailable')
        email = self.saved[0]['account']
        self.start_selected([email])
        expect(self.page.locator('.lci-root')).to_have_attribute('data-phase', 'hold', timeout=10000)
        video = self.page.locator('video.lci-live')
        self.assertTrue(video.evaluate("""v => v.loop && !v.paused && v.duration === 6
            && new URL(v.src).pathname.endsWith('/phone-hold.mp4')"""))
        self.pending_logins.pop(email).fulfill(status=503, json={'detail': '暂时不可用'})
        expect(self.page.locator('.lci-root, #loginView[inert], #appView[inert]')).to_have_count(0, timeout=2500)
        expect(self.page.locator('#loginStatus.err')).to_contain_text('暂时不可用')

    def test_intro_compositions_and_optical_return_follow_the_same_clock(self):
        self.assertEqual(self.page.evaluate("LucimaMotion.timing"), {"intro": 7.5, "hold": 6, "fps": 60})
        for layout, width in (("phone", 390), ("phone", 500), ("phone", 563), ("phone", 649),
                              ("panel", 650), ("panel", 750), ("panel", 1000), ("panel", 1179),
                              ("wide", 1180), ("wide", 1333), ("wide", 1500), ("wide", 2400)):
            with self.subTest(width=width):
                actual, valid, seam = self.page.evaluate("""w => {
                    const motion = LucimaMotion;
                    const name = motion.type(w, 1000);
                    const frame = motion.fit(name, w, 1000);
                    const track = LucimaTracks[name];
                    const points = [0, .68, 5.56, 7.49, 7.5, 10.06, 13.49, 19.5]
                        .map(t => motion.crystalAt(frame, t));
                    const valid = track[2].length === 811 * 3 &&
                        track[0] * frame.scale === frame.w && track[1] * frame.scale === frame.h &&
                        points.every(p =>
                        p.x > 0 && p.x < w && p.y > 0 && p.y < 1000 && p.size > 0);
                    return [name, valid, Math.hypot(points[4].x - points[7].x, points[4].y - points[7].y)];
                }""", width)
                self.assertEqual(actual, layout)
                self.assertTrue(valid)
                self.assertLess(seam, .01)

    def test_intro_layout_switch_preserves_playback_and_cleans_up(self):
        if not self.page.evaluate("""document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"')"""):
            self.skipTest('H.264 playback unavailable')
        email = self.saved[0]['account']
        self.start_selected([email])
        self.page.wait_for_function("document.querySelector('video.lci-live')?.currentTime > .75")
        self.page.set_viewport_size({'width': 1050, 'height': 700})
        self.page.wait_for_function("""() => document.querySelector('.lci-frame')?.dataset.layout === 'wide' &&
            !document.querySelector('.lci-previous')""")
        video = self.page.locator('video.lci-live')
        self.assertTrue(video.evaluate("""v => v.currentTime > .75 && v.duration === 7.5 &&
            new URL(v.src).pathname.endsWith('/wide-intro.mp4')"""))
        # Let the replacement play through the handoff, including its own loop preload.
        expect(self.page.locator('.lci-root')).to_have_attribute('data-phase', 'hold', timeout=11000)
        self.page.set_viewport_size({'width': 390, 'height': 844})
        self.page.wait_for_function("""() => document.querySelector('.lci-frame')?.dataset.layout === 'phone' &&
            !document.querySelector('.lci-previous')""")
        self.assertTrue(video.evaluate("v => v.loop && v.muted && new URL(v.src).pathname.endsWith('/phone-hold.mp4')"))
        self.finish_login(email)
        expect(self.page.locator('.lci-root, #appView[inert], #loginView[inert]')).to_have_count(0)
        expect(self.page.locator('#appView')).to_be_visible()

    def test_unavailable_intro_uses_matching_still_and_does_not_block_login(self):
        self.page.route('**/static/intro/media/*.mp4*', lambda route: route.abort())
        self.page.evaluate('LucimaIntro.clear()')
        email = self.saved[0]['account']
        self.start_selected([email])
        still = self.page.locator('.lci-static.lci-live')
        expect(still).to_be_visible()
        self.assertTrue(still.evaluate("img => img.naturalWidth > 0 && new URL(img.src).pathname.endsWith('/phone.webp')"))
        self.page.set_viewport_size({'width': 720, 'height': 800})
        expect(self.page.locator('.lci-frame')).to_have_attribute('data-layout', 'panel')
        self.assertTrue(still.evaluate("img => new URL(img.src).pathname.endsWith('/panel.webp')"))
        self.finish_login(email)
        expect(self.page.locator('#appView:not([inert])')).to_be_visible()
        expect(self.page.locator('.lci-root')).to_have_count(0)

    def test_skip_after_login_failure_keeps_the_failure_result(self):
        email = self.saved[0]['account']
        self.start_selected([email])
        self.page.evaluate("() => { window.result = loginIntro.finished; }")
        self.pending_logins.pop(email).fulfill(status=503, json={'detail': '请重试'})
        expect(self.page.locator('#loginStatus.err')).to_contain_text('请重试')
        self.page.keyboard.press('Escape')
        expect(self.page.locator('.lci-root')).to_have_count(0, timeout=2000)
        self.assertEqual(self.page.evaluate("window.result"), 'failed')
        expect(self.page.locator('#loginBtn')).to_be_enabled()

    def test_skip_intro_keeps_login_pending_until_the_server_answers(self):
        email = self.saved[0]['account']
        self.start_selected([email])
        self.page.keyboard.press('Escape')
        expect(self.page.locator('.lci-root')).to_have_attribute('data-phase', 'waiting')
        expect(self.page.locator('.lci-readout')).to_have_text('正在登录…')
        expect(self.page.locator('#appView')).to_be_hidden()
        # The rim lighting is directional. The icon must keep its orientation
        # across all four pulses, including the seam at a full revolution.
        spinner = self.page.locator('.lci-spinner')
        expect(spinner).to_be_visible()
        samples = spinner.evaluate("""async el => {
            const animation = el.getAnimations()[0];
            animation.pause();
            await animation.ready;
            const sample = ms => {
                animation.currentTime = ms;
                const {a, b} = new DOMMatrix(getComputedStyle(el).transform);
                return [a, b];
            };
            return [2400, 4800, 7200, 9600].map(ms => [sample(ms - 8), sample(ms + 8)]);
        }""")
        for pair, expected in zip(samples, [(0, .92), (-.92, 0), (0, -.92), (.92, 0)]):
            for x, y in pair:
                self.assertAlmostEqual(x, expected[0], delta=.005)
                self.assertAlmostEqual(y, expected[1], delta=.005)
        self.finish_login(email)
        expect(self.page.locator('#appView:not([inert])')).to_be_visible()
        self.assertEqual(len(self.login_requests), 1)

    def test_reduced_motion_omits_intro_and_keeps_login_working(self):
        self.page.emulate_media(reduced_motion='reduce')
        email = self.saved[0]['account']
        self.start_selected([email])
        expect(self.page.locator('.lci-root, [inert]')).to_have_count(0)
        self.finish_login(email)
        expect(self.page.locator('#appView:not([inert])')).to_be_visible()

    def test_intro_stays_silent_with_previously_enabled_sound(self):
        self.page.route('**/api/preferences', lambda route: route.fulfill(json={'settings': {'ark_intro_sound': '1'}}))
        self.page.add_init_script("""window.Audio = function () { throw new Error('Unexpected login audio'); };""")
        self.page.reload()
        self.page.wait_for_function("updateStartupReady && SAVED_ACCTS.length === 2")
        expect(self.page.locator('#loginSoundBtn')).to_have_count(0)
        expect(self.page.locator('#loginThemeBtn')).to_be_visible()
        email = self.saved[0]['account']
        self.start_selected([email])
        expect(self.page.locator('.lci-root video')).to_have_count(1)
        self.assertTrue(self.page.locator('.lci-root video').evaluate('v => v.muted && v.defaultMuted'))
        self.assertTrue(self.page.evaluate('returnToLoggedInAccount()'))
        expect(self.page.locator('.lci-root')).to_have_attribute('data-phase', 'waiting')
        self.finish_login(email)
        expect(self.page.locator('#appView:not([inert])')).to_be_visible()

    def test_login_status_stays_below_actions_without_moving_them(self):
        panel = self.page.locator('#loginPanel')
        status = self.page.locator('#loginStatus')
        for adding, width, height in ((False, 1280, 800), (True, 320, 568)):
            self.page.set_viewport_size({'width': width, 'height': height})
            if adding:
                self.show_online_account()
                self.page.locator('#accAddBtn').click()
            self.assertEqual(self.page.locator('#loginCancel').is_visible(), adding)
            expect(panel.locator('.theme-mini')).to_have_count(1)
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
        # Scrolling must never paint account placeholders over the title or actions in the fold.
        self.assertTrue(self.page.locator('#savedLoginGrid').evaluate("""grid => {
          const outsideGrid = () => {
            const {source, r} = LucimaMotion.plate(document.getElementById('loginPanel'));
            const view = grid.getBoundingClientRect();
            source.getContext('2d').clearRect(0, view.top - r.top - 1, r.width, view.height + 2);
            return source.toDataURL();
          };
          const before = outsideGrid();
          grid.scrollTop = grid.scrollHeight / 2;
          return grid.scrollTop > 0 && before === outsideGrid();
        }"""))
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
