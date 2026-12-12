"""Exercise the actual anniversary UI with local, redacted API fixtures."""
from copy import deepcopy
import json
import mimetypes
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import sync_playwright

from backend import anniversary, runtime_data, tasks
from tools.test_anniversary import FIXTURE, NOW

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://anniversary-test.invalid'


class AnniversaryUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(runtime_data, 'registry', runtime_data.Registry(folder.name)))
        self.enterContext(patch.object(anniversary, 'catalog', return_value=deepcopy(FIXTURE['catalog']['activities'])))
        self.states = {email: anniversary.status(deepcopy(FIXTURE['state']), now_ms=NOW)
                       for email in ('first', 'second')}
        self.requests, self.errors, self.unexpected = [], [], []
        self.context = self.browser.new_context(viewport={'width': 390, 'height': 900}, has_touch=True)
        self.addCleanup(self.context.close)
        self.context.route('**/*', self.serve)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.goto(ORIGIN)
        self.page.wait_for_function("typeof enterApp === 'function' && updateStartupReady")
        self.page.evaluate("""async () => {
            for (const account of ['first', 'second']) rememberAccount({account, status:{name:account}});
            activeAccount='first'; enterApp(); await loadTasks(); showSection('auto');
        }""")
        self.root = self.page.locator('#auto-anniversary')

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertEqual(self.unexpected, [])

    def serve(self, route):
        url = urlsplit(route.request.url)
        path = unquote(url.path)
        body = route.request.post_data_json if route.request.method == 'POST' else None
        self.requests.append(path)
        if url.netloc != urlsplit(ORIGIN).netloc:
            self.unexpected.append(route.request.url)
            route.abort()
            return
        if path.startswith('/api/'):
            email = (body or {}).get('account') or parse_qs(url.query).get('account', ['first'])[0]
            responses = {
                '/api/accounts': {'accounts': []}, '/api/preferences': {'settings': {}},
                '/api/config': {'platform': 'windows', 'version': 'test'},
                '/api/tasks': {'toggle': [t for t in tasks.toggle_tasks() if t['id'] == 'anniversary'], 'manual': []},
                '/api/update/status': {'testServer': True, 'available': False},
                '/api/update/check': {'testServer': True, 'available': False},
                '/api/resources/status': {'phase': 'ready'},
                '/api/logs/auto': {'entries': [], 'logSeq': 0},
                '/api/toggles': {'ok': True}, '/api/tasks/auto': {'results': []},
                '/api/anniversary/options': self.states[email],
                '/api/status': {'status': {}, 'nextClaims': {'anniversary': self.states[email]}},
            }
            if path not in responses:
                self.unexpected.append(path)
            route.fulfill(content_type='application/json', body=json.dumps(responses.get(path, {})))
            return
        file = ROOT / 'frontend/index.html' if path == '/' else (
            ROOT / 'frontend' / path.removeprefix('/static/') if path.startswith('/static/') else ROOT / path.lstrip('/'))
        if not file.resolve().is_relative_to(ROOT) or not file.is_file():
            self.unexpected.append(path)
            route.abort()
            return
        route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or 'application/octet-stream')

    def open_options(self):
        self.root.locator('.anniversary-toggle').click()
        self.root.locator('.reward-tier').first.wait_for(state='visible')

    def test_five_quests_and_fourteen_reward_nodes_fit_mobile_without_page_overflow(self):
        self.open_options()
        self.assertEqual(self.root.locator('.anniversary-quests .guild-weekly-task').count(), 5)
        self.assertEqual(self.root.locator('.reward-tier').count(), 14)
        self.assertEqual(self.root.locator('.reward-tier img').count(), 14)
        track = self.root.locator('.reward-track')
        self.assertTrue(track.evaluate('el => el.scrollWidth > el.clientWidth'))
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        self.assertEqual(self.root.locator('.anniversary-quests .guild-weekly-count').all_text_contents(),
                         ['1/1', '1/1', '5/5', '10/10', '0/5'])
        self.assertFalse(self.root.locator('.switch-in').is_checked())

    def test_claim_marks_update_without_losing_horizontal_position(self):
        self.open_options()
        self.root.locator('.reward-track').evaluate('el => el.scrollLeft = 180')
        state = deepcopy(self.states['first'])
        event = state['activities'][0]
        event['points'] = 5
        event['tiers'][0].update(claimed=True, ready=False)
        self.page.evaluate("state => { NEXT_CLAIMS.anniversary = state; renderNextClaims(); }", state)
        self.assertEqual(self.root.locator('.reward-tier.claimed svg').count(), 1)
        self.assertIn('已领取', self.root.locator('.reward-tier').first.get_attribute('aria-label'))
        self.assertEqual(self.root.locator('.reward-track').evaluate('el => el.scrollLeft'), 180)
        self.assertIn('5', self.root.locator('.anniversary-score').inner_text())

    def test_expansion_starts_at_last_reached_reward(self):
        event = self.states['first']['activities'][0]
        for index, tier in enumerate(event['tiers']):
            tier.update(claimed=index < 5, ready=index == 5)
        self.open_options()
        track = self.root.locator('.reward-track')
        def at_last_reached():
            self.page.wait_for_function('''() => {
                const el = document.querySelector('#auto-anniversary .reward-track');
                const ready = el?.querySelector('.reward-tier.ready');
                return ready && el.scrollLeft > 0 && Math.abs(el.scrollLeft - ready.offsetLeft) < 2;
            }''')
        at_last_reached()
        track.evaluate('el => el.scrollLeft = 0')
        self.root.locator('.anniversary-toggle').click()
        self.open_options()
        at_last_reached()

    def test_account_switch_restores_panel_and_keeps_rewards_independent(self):
        self.open_options()
        self.page.evaluate("""async () => { activeAccount='second'; NEXT_CLAIMS={}; await loadTasks(); }""")
        root = self.page.locator('#auto-anniversary')
        self.assertFalse(root.locator('.auto-body').is_visible())
        self.page.evaluate("""async () => { activeAccount='first'; NEXT_CLAIMS={}; await loadTasks(); }""")
        self.assertTrue(self.page.locator('#auto-anniversary .auto-body').is_visible())
        self.assertEqual(self.page.locator('#auto-anniversary .reward-tier').count(), 14)

    def test_small_landscape_and_desktop_layouts_use_local_options_only(self):
        self.open_options()
        for width, height in [(320, 740), (740, 360), (1280, 900)]:
            self.page.set_viewport_size({'width': width, 'height': height})
            self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            self.assertTrue(self.root.locator('.reward-tier').first.is_visible())
        self.assertTrue(all('/api/tasks/auto' != path for path in self.requests))
        output = ROOT / 'build/anniversary-verification'
        output.mkdir(parents=True, exist_ok=True)
        self.page.set_viewport_size({'width': 390, 'height': 900})
        self.root.screenshot(path=str(output / 'mobile.png'))


if __name__ == '__main__':
    unittest.main()
