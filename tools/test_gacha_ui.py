"""Actual desktop/mobile UI with local responses; no external network access."""
from copy import deepcopy
import json
import mimetypes
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from backend import gacha, runtime_data
from tools.test_gacha import NOW, POOL, ReplayClient

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://gacha-test.invalid'


class GachaUITests(unittest.TestCase):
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
        self.enterContext(patch.object(gacha.time, 'time', return_value=NOW))
        self.pools = [pool for pool in gacha.options(ReplayClient().account_state) if pool['id'] == POOL]
        self.account_pools = {email: deepcopy(self.pools) for email in ['first', 'second']}
        self.configs = {email: {} for email in ['first', 'second']}
        self.jobs = {email: {'state': 'idle', 'running': False, 'completed': 0, 'requested': 0,
                             'message': '等待开始', 'results': [], 'blocked': False}
                     for email in ['first', 'second']}
        self.requests, self.errors, self.unexpected = [], [], []
        self.history_queries = []
        self.history_revision = {'first': 0, 'second': 0}
        self.history_sync = {email: {'phase': 'ready', 'done': 5, 'total': 5, 'added': 0, 'error': ''}
                             for email in ['first', 'second']}
        self.history_rows = {email: [
            {'id': f'{email}-{i}', 'poolId': 'UpCurrent', 'poolName': '当期 UP', 'category': 'up',
             'kind': 'role', 'sid': None if i == 0 else 'H195',
             'name': '尚未出五星' if i == 0 else '庆典女王艾乐莱思', 'count': count,
             'guarantee': 120, 'pending': i == 0, 'time': 1794874521003 - i * 1000}
            for i, count in enumerate([32, 10, 80, 119] + [40] * 21)]
            for email in ['first', 'second']}
        self.context = self.browser.new_context(viewport={'width': 390, 'height': 900}, has_touch=True)
        self.addCleanup(self.context.close)
        self.context.route('**/*', self.serve)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.goto(ORIGIN)
        self.page.wait_for_function("typeof enterApp === 'function' && updateStartupReady")
        self.open_app()

    def open_app(self):
        self.page.evaluate("""async () => {
            for (const account of ['first', 'second']) rememberAccount({account, status:{name:account}});
            activeAccount='first'; enterApp(); await loadTasks(); showSection('toolbox'); showToolboxPage('gacha');
        }""")
        self.page.wait_for_selector('#gachaStart')

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertEqual(self.unexpected, [])

    def test_combination_picker_and_first_draw_confirmation(self):
        sid = 'MultiSummonLimit1'
        state = ReplayClient().account_state
        state['ActivityDBSettingContainer']['SettingList'][0]['ActivityID'] = sid
        state['StoreRecordContainer']['Records'] = [
            {'StaticID': sid, 'Store': 'Summon', 'SummonRoleIDs': ['H119', 'H612'], 'BuyCount': 0}]
        state['CollectBook'] = {'Datas': [{'Type': 'Role', 'StaticID': 'H119'},
                                        {'Type': 'Artifact', 'StaticID': 'A0410'}]}
        def pool():
            return next(row for row in gacha.options(state) if row['id'] == sid)
        self.account_pools['first'] = [pool()]
        self.page.evaluate("loadGachaOptions()")
        self.assertTrue(self.page.locator('#gachaStart').is_disabled())
        token = self.page.locator('#gachaToken [data-gacha-balance="306"]')
        self.assertEqual(token.inner_text(), '0')
        self.assertEqual(self.page.locator('#gachaContracts [data-gacha-balance="306"]').count(), 0)
        def select(route):
            body = route.request.post_data_json
            self.assertEqual((body['expected'], body['role'], body['remove']), (['H119', 'H612'], 'H176', False))
            state['StoreRecordContainer']['Records'][0]['SummonRoleIDs'].append('H176')
            self.account_pools['first'] = [pool()]
            route.fulfill(json={'pools': self.account_pools['first'], 'job': self.jobs['first']})
        self.page.route('**/api/gacha/selection', select)
        self.page.locator('#gachaCombinationButton').click()
        slots = self.page.locator('.combination-slots')
        self.assertEqual(slots.locator(':scope > *').count(), 3)
        self.page.locator('label:has(#comboMissingRoles)').click()
        self.assertEqual(slots.locator('[data-role="H119"] .obtained img.role').count(), 1)
        self.assertEqual(slots.locator('.obtained img.bond').count(), 0)
        self.page.locator('label:has(#comboMissingBonds)').click()
        self.assertEqual(slots.locator('[data-role="H612"] .obtained img.bond').count(), 1)
        self.assertEqual(slots.locator('[data-role="H119"] .missing img.bond').count(), 1)
        self.page.locator('.combination-candidates [data-role="H176"]').click()
        self.page.wait_for_function("!$('gachaStart').disabled")
        self.assertEqual(slots.locator('[data-role="H176"]').count(), 1)
        self.page.locator('.gacha-combination-dialog [aria-label="关闭"]').click()
        self.assertEqual(self.page.locator('.gacha-target-media.artifact').count(), 3)
        self.assertTrue(self.page.locator('#gachaPityField').is_hidden())
        self.page.locator('#gachaStart').click()
        self.page.wait_for_selector('#confirmAction')
        self.assertFalse(any(path == '/api/gacha/start' for path, _ in self.requests))
        self.page.locator('#confirmAction').click()
        self.page.wait_for_function("gachaState().job.running")
        sent = next(body for path, body in self.requests if path == '/api/gacha/start')
        self.assertEqual(sent['params']['selected'], ['H119', 'H612', 'H176'])
        self.page.evaluate("""applyGachaJob('first', {...gachaState().job, balances: {'306': 12}})""")
        self.assertEqual(token.inner_text(), '12')

    def serve(self, route):
        url = urlsplit(route.request.url)
        path = url.path
        body = route.request.post_data_json if route.request.method == 'POST' else None
        self.requests.append((path, body))
        if url.netloc != urlsplit(ORIGIN).netloc:
            self.unexpected.append(route.request.url)
            route.abort()
            return
        if path.startswith('/api/'):
            email = (body or {}).get('account') or parse_qs(url.query).get('account', ['first'])[0]
            if path == '/api/gacha/history':
                params = parse_qs(url.query)
                category, kind = params.get('category', ['up'])[0], params.get('kind', ['role'])[0]
                show_historical_pity = params.get('showHistoricalPity', ['0'])[0] == '1'
                self.history_queries.append({'category': category, 'kind': kind,
                                             'showHistoricalPity': show_historical_pity})
                page = int(params.get('page', ['1'])[0])
                rows = [{**row, 'category': category, 'kind': kind,
                         'sid': ('A0001' if kind == 'artifact' else row['sid']) if not row['pending'] else None,
                         'name': ('炙热的心' if kind == 'artifact' else row['name']) if not row['pending'] else row['name']}
                        for row in self.history_rows[email]]
                if category == 'up' and not show_historical_pity:
                    rows = [row for row in rows if not row['pending'] or row['poolId'] == 'UpCurrent']
                if category == 'mystic' and kind == 'role' and params.get('showOffBanner') == ['0']:
                    rows = [row for row in rows if not row.get('offBanner')]
                data = {'summary': [{'id': sid, 'name': name, 'total': 345 if email == 'first' else 6,
                                     'fiveStars': 6, 'roles': 2, 'artifacts': 4,
                                     'average': 57.5 if email == 'first' else 1}
                                    for sid, name in [('normal', '常规招募'), ('up', 'UP 招募'),
                                                      ('mystic', '神秘招募'), ('galaxy', '银河招募')]],
                        'rows': rows[(page - 1)*20:page*20], 'page': page, 'pages': 2,
                        'rowCount': len(rows), 'category': category, 'kind': kind,
                        'sync': self.history_sync[email], 'gachaHistoryRevision': self.history_revision[email],
                        'lastSync': 1794874521003,
                        'showHistoricalPity': show_historical_pity}
                route.fulfill(content_type='application/json', body=json.dumps(data))
                return
            if path == '/api/gacha/history/sync':
                route.fulfill(content_type='application/json', body=json.dumps({'sync': self.history_sync[email]}))
                return
            if path == '/api/toggles':
                self.configs[email] = deepcopy(body['params']['gacha'])
            if path == '/api/gacha/start':
                self.configs[email] = deepcopy(body['params'])
                self.jobs[email] = {'id': body['requestId'], 'sequence': 1, 'revision': 1,
                                    'state': 'running', 'running': True, 'completed': 0,
                                    'requested': body['params']['count'], 'params': body['params'],
                                    'guaranteedCount': next(pool['guaranteedCount'] for pool in self.account_pools[email]
                                                            if pool['id'] == body['params']['poolId']),
                                    'message': '正在抽取第 1 次', 'results': [], 'blocked': False}
            elif path == '/api/gacha/cancel':
                self.jobs[email].update(state='stopped', running=False, message='已停止抽卡', revision=5)
            elif path == '/api/gacha/milestones/claim':
                pool = next(pool for pool in self.account_pools[email] if pool['id'] == body['poolId'])
                for track in pool['milestones']:
                    for tier in track['tiers']:
                        if tier['state'] == 'ready':
                            tier['state'] = 'claimed'
            responses = {
                '/api/accounts': {'accounts': []}, '/api/preferences': {'settings': {}},
                '/api/config': {'platform': 'windows', 'version': 'test'},
                '/api/tasks': {'toggle': [], 'manual': []},
                '/api/update/status': {'testServer': True, 'available': False},
                '/api/update/check': {'testServer': True, 'available': False},
                '/api/resources/status': {'phase': 'ready'},
                '/api/logs/auto': {'entries': [], 'logSeq': 0, 'gacha': self.jobs[email],
                                   'gachaHistoryRevision': self.history_revision[email]},
                '/api/gacha/options': {'pools': self.account_pools[email], 'config': self.configs[email], 'job': self.jobs[email], 'dataVersion': 'test'},
                '/api/gacha/start': {'job': self.jobs[email]}, '/api/gacha/cancel': {'job': self.jobs[email]},
                '/api/gacha/milestones/claim': {'claimed': 1},
                '/api/status': {'status': {}, 'nextClaims': {}},
                '/api/roster': {'heroes': [], 'items': []}, '/api/inventory': {'items': [], 'full': True},
                '/api/accounts/start': {'ok': True},
                '/api/toggles': {'ok': True, 'params': {'gacha': self.configs[email]}},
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

    def test_pool_targets_and_common_controls_render_without_auto_start(self):
        self.assertIn('蜜拉贝儿', self.page.locator('.gacha-pool .dd-cur').inner_text())
        self.assertIn('甜蜜的顾问', self.page.locator('.gacha-targets').inner_text())
        self.assertEqual(self.page.locator('.gacha-target-media img').count(), 2)
        self.assertEqual(self.page.locator('.gacha-currency').count(), 0)
        self.assertEqual(self.page.locator('.gacha-contract img').count(), 2)
        self.assertEqual(self.page.locator('[data-gacha-balance="TH806"]').inner_text(), '0')
        self.assertEqual(self.page.locator('[data-gacha-balance="5"]').inner_text(), '50')
        self.assertTrue(self.page.locator('#gachaStopRole').is_checked())
        self.assertTrue(self.page.locator('#gachaPreferExclusive').is_checked())
        self.assertEqual(self.page.locator('#gachaPage .card:visible').count(), 1)
        self.assertEqual(self.page.locator('#gachaStop, #gachaRecent, #gachaMessage, #gachaProgressRow').count(), 0)
        self.assertTrue(self.page.locator('#gachaPityField').is_visible())
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '1 / 120')
        self.assertTrue(self.page.locator('#gachaPityField').evaluate("""field => {
            const pool = document.querySelector('.gacha-pool').getBoundingClientRect();
            const targets = document.querySelector('.gacha-targets').getBoundingClientRect();
            const rect = field.getBoundingClientRect();
            return pool.bottom <= targets.top && targets.bottom <= rect.top;
        }"""))
        self.assertFalse(any(path == '/api/gacha/start' for path, _ in self.requests))
        self.page.locator('#gachaDrawCount').fill('237')
        self.page.evaluate("applyGachaJob('first', {state:'idle',running:false,message:'等待开始',results:[]})")
        self.assertEqual(self.page.locator('#gachaDrawCount').input_value(), '237')

    def open_history(self):
        self.page.locator('[data-gacha-tab="history"]').click()
        self.page.wait_for_selector('.gacha-history-row')
        self.page.wait_for_function('!gachaHistoryState().requesting && !gachaHistoryState().loading')

    def test_history_entry_filters_and_pagination_only_read_local_data(self):
        self.open_history()
        self.assertEqual(len(self.history_queries), 1)
        self.assertEqual(self.page.locator('.gacha-history-pools .active').get_attribute(
            'data-history-category'), 'up')
        self.assertEqual(self.history_queries[0]['category'], 'up')
        self.assertEqual(self.page.locator('.gacha-history-stat').count(), 4)
        self.assertEqual(['团员', '羁绊', '出货数', '2', '4', '平均抽数', '172.5', '86.3'],
                         self.page.locator('.gacha-history-stat-details').first.inner_text().split())
        self.assertEqual(self.page.locator('.gacha-history-row').count(), 20)
        self.assertIn('?', self.page.locator('.gacha-history-avatar').first.inner_text())
        self.assertEqual(self.page.locator('.gacha-history-avatar-label').first.inner_text(), '未知')
        self.page.locator('[data-history-page="1"]').click()
        self.page.wait_for_function('gachaHistoryState().data.page === 2')
        self.assertEqual(self.page.locator('.gacha-history-row').count(), 5)
        self.page.locator('.gacha-history-pools [data-history-category="normal"]').click()
        self.page.wait_for_function("gachaHistoryState().data.category === 'normal'")
        self.assertEqual(self.page.locator('.gacha-history-row').count(), 20)
        self.page.locator('[data-history-kind="artifact"]').click()
        self.page.wait_for_function("gachaHistoryState().data.kind === 'artifact'")
        self.assertEqual(['团员', '羁绊'], self.page.locator('[data-history-kind]').all_text_contents())
        self.assertTrue(self.page.locator('.gacha-history-avatar img').first.get_attribute('src').endswith('A0001.webp'))
        self.assertFalse(any(path == '/api/gacha/history/sync' for path, _ in self.requests))
        self.assertFalse(any(path == '/api/gacha/start' for path, _ in self.requests))

    def test_mystic_pool_uses_guaranteed_target_label_and_only_its_contract(self):
        pool = self.account_pools['first'][0]
        pool.update(category='mystic', guarantee=200,
                    roles=[{'id': 'H208', 'name': '安朵梅达', 'star': 5,
                            'image': '/assets/avatars/H208.png'}], artifacts=[],
                    prices=[{'item': '6', 'name': '神秘契约', 'count': 50, 'balance': 150}],
                    freeCount=0, freeRemaining=0, guaranteedCount=12)
        self.page.evaluate('void loadGachaOptions()')
        self.page.wait_for_function("gachaState().data.pools[0].category === 'mystic'")
        self.assertIn('保证目标', self.page.locator('.gacha-targets').inner_text())
        self.assertEqual(self.page.locator('.gacha-targets').inner_text().count('无 UP 目标'), 0)
        self.assertEqual(self.page.locator('#gachaPreferExclusive').count(), 0)
        self.assertEqual(self.page.locator('#gachaStopRole').count(), 1)
        self.assertIn('保证目标停止', self.page.locator('.gacha-stop-row').first.inner_text())

    def test_mystic_target_selection_and_replacement_on_phone_and_desktop(self):
        pool = self.account_pools['first'][0]
        candidates = {'H182': {'name': '望月', 'element': 'Dark', 'roleOwned': True},
                      'H124': {'name': '欧贝恩丝', 'element': 'Dark', 'roleOwned': False},
                      'H170': {'name': '甜蜜美梦安熙恩', 'element': 'Light', 'roleOwned': False}}
        pool.update(id='MultiSummonMystic1', name='精选神秘招募', selectionMode='mystic',
                    slots=1, selected=[], candidates=candidates, roles=[], artifacts=[], locked=False,
                    category='mystic', prices=[{'item': '6', 'name': '神秘契约', 'count': 50, 'balance': 150}],
                    guarantee=200, guaranteedCount=12, collectionKnown=True)
        changes = []

        def select(route):
            body = route.request.post_data_json
            changes.append(body)
            role = body['role']
            pool.update(selected=[role], roles=[{'id': role, 'name': candidates[role]['name'],
                                                 'image': f'/assets/avatars/{role}.png'}])
            route.fulfill(json={'pools': [pool], 'job': self.jobs['first']})

        self.page.route('**/api/gacha/selection', select)
        self.page.evaluate('loadGachaOptions()')
        target = self.page.locator('.gacha-mystic-target')
        picker = self.page.locator('#gachaMysticPicker')
        button = self.page.locator('#gachaMysticButton')
        toggle = picker.get_by_role('switch', name='显示未拥有')
        confirm = picker.get_by_role('button', name='确认', exact=True)
        self.assertIn('未选择', target.inner_text())
        self.assertTrue(self.page.locator('#gachaStart').is_disabled())
        self.assertEqual(self.page.locator('#gachaStopArtifact, #gachaCombinationButton').count(), 0)
        for width, role in [(360, 'H182'), (1200, 'H170')]:
            self.page.set_viewport_size({'width': width, 'height': 720})
            button.click()
            self.assertEqual(picker.locator('h4').all_text_contents(), ['光', '暗'])
            self.assertEqual(picker.locator('section[aria-label="暗属性"] label').count(), 2)
            self.assertTrue(confirm.is_disabled())
            self.assertTrue(picker.evaluate('d => d.scrollWidth <= d.clientWidth && d.getBoundingClientRect().right <= innerWidth'))
            self.assertFalse(toggle.is_checked())
            toggle.press('Space')
            self.assertTrue(confirm.is_disabled())
            self.assertEqual(picker.get_by_role('radio').count(), 3)
            self.assertEqual(picker.get_by_role('radio', name='已拥有').count(), 1)
            self.assertEqual(picker.get_by_role('radio', name='未拥有').count(), 2)
            owned_image = picker.locator('label:has(input[value="H182"]) img')
            self.assertIn('grayscale', owned_image.evaluate('img => getComputedStyle(img).filter'))
            missing_image = picker.locator('label:has(input[value="H170"]) img')
            self.assertEqual(missing_image.evaluate('img => getComputedStyle(img).outlineStyle'), 'solid')
            picker.locator(f'label:has(input[value="{role}"])').click()
            toggle.press('Space')
            self.assertTrue(picker.locator(f'input[value="{role}"]').is_checked())
            self.assertFalse(confirm.is_disabled())
            self.assertEqual(picker.get_by_role('radio', name='未拥有').count(), 0)
            self.assertNotIn('grayscale', owned_image.evaluate('img => getComputedStyle(img).filter'))
            self.page.keyboard.press('Escape')
            self.assertEqual(len(changes), 0 if width == 360 else 1)
            button.click()
            if width == 1200:
                toggle.press('Space')
            picker.locator(f'label:has(input[value="{role}"])').click()
            picker.get_by_role('button', name='确认', exact=True).click()
            self.page.wait_for_function('id => gachaState().data.pools[0].selected[0] === id', arg=role)
            self.assertIn(candidates[role]['name'], target.inner_text())
            self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '12 / 200')
            self.assertEqual(button.inner_text(), '更换')
        self.assertEqual([(entry['expected'], entry['role'], entry['remove']) for entry in changes],
                         [([], 'H182', False), (['H182'], 'H170', False)])
        pool['collectionKnown'] = False
        self.page.evaluate('loadGachaOptions()')
        button.click()
        self.assertTrue(toggle.is_disabled())
        self.assertEqual(picker.get_by_role('radio').count(), 3)
        self.assertEqual(picker.get_by_role('radio', name='未拥有').count(), 0)
        self.page.keyboard.press('Escape')
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function('gachaState().job.running')
        self.assertTrue(button.is_disabled())
        self.assertEqual(self.page.locator('#confirmAction:visible').count(), 0)
        sent = next(body for path, body in self.requests if path == '/api/gacha/start')
        self.assertEqual(sent['params']['selected'], ['H170'])
        self.assertFalse(sent['params']['stopArtifact'])

    def test_historical_pity_toggle_only_appears_for_up_and_only_changes_history_query(self):
        self.open_history()
        self.assertEqual(self.page.locator('#gachaHistoryPityToggle').count(), 1)
        self.assertFalse(self.page.locator('#gachaHistoryPityToggle').is_checked())
        self.history_rows['first'] = [
            {'id': 'old-pending', 'poolId': 'UpOld', 'poolName': '往期 UP', 'category': 'up',
             'kind': 'role', 'sid': None, 'name': '尚未出五星', 'count': 78,
             'guarantee': 120, 'pending': True, 'time': 1794000000000},
            {'id': 'old-hit', 'poolId': 'UpOld', 'poolName': '往期 UP', 'category': 'up',
             'kind': 'role', 'sid': 'H195', 'name': '庆典女王艾乐莱思', 'count': 30,
             'guarantee': 120, 'pending': False, 'time': 1794100000000},
            {'id': 'current-pending', 'poolId': 'UpCurrent', 'poolName': '当期 UP', 'category': 'up',
             'kind': 'role', 'sid': None, 'name': '尚未出五星', 'count': 12,
             'guarantee': 120, 'pending': True, 'time': 1794200000000},
            {'id': 'current-hit', 'poolId': 'UpCurrent', 'poolName': '当期 UP', 'category': 'up',
             'kind': 'role', 'sid': 'H195', 'name': '庆典女王艾乐莱思', 'count': 25,
             'guarantee': 120, 'pending': False, 'time': 1794300000000},
        ]

        self.page.evaluate('void loadGachaHistory()')
        self.page.wait_for_function("gachaHistoryState().data.category === 'up'")
        toggle = self.page.locator('#gachaHistoryPityToggle')
        self.assertEqual(toggle.count(), 1)
        self.assertFalse(toggle.is_checked())
        self.assertEqual(self.page.locator('.gacha-history-rows [data-history-row]').count(), 3)
        self.assertFalse(self.page.locator('[data-history-row="old-pending"]').count())
        self.assertTrue(self.page.locator('[data-history-row="old-hit"]').count())
        self.page.locator('label.request-delay-toggle').filter(has=toggle).click()
        self.page.wait_for_function('gachaHistoryState().data.showHistoricalPity === true')
        self.assertTrue(self.page.locator('#gachaHistoryPityToggle').is_checked())
        self.assertEqual(self.page.locator('.gacha-history-rows [data-history-row]').count(), 4)
        self.assertTrue(self.page.locator('[data-history-row="old-pending"]').count())
        self.assertTrue(self.page.locator('[data-history-row="old-hit"]').count())
        self.page.locator('label.request-delay-toggle').filter(
            has=self.page.locator('#gachaHistoryPityToggle')).click()
        self.page.wait_for_function('gachaHistoryState().data.showHistoricalPity === false')
        self.assertEqual(self.page.locator('.gacha-history-rows [data-history-row]').count(), 3)
        self.assertGreaterEqual(sum(query['category'] == 'up' and query['showHistoricalPity']
                                    for query in self.history_queries), 1)

        self.page.locator('.gacha-history-pools [data-history-category="normal"]').click()
        self.page.wait_for_function("gachaHistoryState().data.category === 'normal'")
        self.assertEqual(self.page.locator('#gachaHistoryPityToggle').count(), 0)
        self.assertEqual(self.page.locator('.gacha-history-rows [data-history-row]').count(), 4)
        self.assertFalse(any(path == '/api/gacha/history/sync' for path, _ in self.requests))

    def test_off_banner_stamp_and_mystic_role_filter(self):
        self.history_rows['first'][1]['offBanner'] = True
        self.history_rows['first'][2]['offBanner'] = False
        self.open_history()
        self.page.wait_for_function("gachaHistoryState().data.category === 'up'")
        toggle = self.page.get_by_label('显示歪的团员')
        self.assertEqual(toggle.count(), 0)
        marked = self.page.locator('.gacha-history-stamp')
        self.assertEqual(marked.count(), 1)
        self.assertEqual(marked.get_attribute('alt'), '歪')
        self.assertEqual(self.page.locator('[data-history-row="first-2"] .gacha-history-stamp').count(), 0)
        self.assertEqual(self.page.locator('img[src="/static/gacha-off-banner.svg"]').count(), 1)
        self.page.locator('.gacha-history-pools [data-history-category="mystic"]').click()
        self.page.wait_for_function("gachaHistoryState().data.category === 'mystic'")
        self.assertEqual(marked.count(), 1)
        self.assertTrue(toggle.is_checked())
        label = self.page.locator('label.request-delay-toggle').filter(has=toggle)
        label.click()
        self.page.wait_for_function('gachaHistoryState().data.showOffBanner === false')
        self.assertEqual(marked.count(), 0)
        self.assertEqual(self.page.locator('[data-history-row="first-1"]').count(), 0)
        self.assertEqual(self.page.locator('[data-history-row="first-2"]').count(), 1)
        self.page.get_by_role('button', name='羁绊', exact=True).click()
        self.page.wait_for_function("gachaHistoryState().data.kind === 'artifact'")
        self.assertEqual(toggle.count(), 0)
        self.page.get_by_role('button', name='团员', exact=True).click()
        self.page.wait_for_function("gachaHistoryState().data.kind === 'role'")
        self.assertFalse(toggle.is_checked())
        label.click()
        self.page.wait_for_function('gachaHistoryState().data.showOffBanner === true')
        self.assertEqual(marked.count(), 1)
        self.assertFalse(any(path == '/api/gacha/history/sync' for path, _ in self.requests))

    def test_history_colors_galaxy_neutral_and_mobile_layout_in_both_themes(self):
        self.open_history()
        for i, tone in [(1, 'early'), (2, 'middle'), (3, 'late')]:
            self.assertIn(tone, self.page.locator('.gacha-history-bar').nth(i).get_attribute('class'))
        for width in [360, 390, 1280]:
            self.page.set_viewport_size({'width': width, 'height': 900})
            for theme in ['dark', 'light']:
                self.page.evaluate('theme => document.documentElement.dataset.theme = theme', theme)
                self.assertTrue(self.page.locator('#gachaPage').evaluate('root => root.scrollWidth <= root.clientWidth + 1'), (width, theme))
        self.page.locator('.gacha-history-pools [data-history-category="galaxy"]').click()
        self.page.wait_for_function("gachaHistoryState().data.category === 'galaxy'")
        bars = self.page.locator('.gacha-history-bar')
        self.assertEqual(bars.nth(0).get_attribute('class').split()[1], 'early')
        self.assertEqual(bars.nth(2).get_attribute('class').split()[1], 'middle')
        self.assertEqual(bars.nth(3).get_attribute('class').split()[1], 'late')
        self.assertAlmostEqual(float(bars.nth(3).locator('.gacha-history-fill').evaluate(
            "fill => parseFloat(fill.style.width)")), 99.1667, places=2)
        self.history_rows['first'][3]['count'] = 150
        self.page.locator('.gacha-history-pools [data-history-category="normal"]').click()
        self.page.locator('.gacha-history-pools [data-history-category="galaxy"]').click()
        self.page.wait_for_function("gachaHistoryState().data.category === 'galaxy'")
        self.assertIn('late', self.page.locator('.gacha-history-bar').nth(3).get_attribute('class'))
        self.assertEqual(self.page.locator('.gacha-history-bar').nth(3).locator(
            '.gacha-history-fill').evaluate('fill => fill.style.width'), '100%')
        self.assertIn('150', self.page.locator('.gacha-history-bar').nth(3).inner_text())

    def test_failed_history_sync_keeps_local_rows_and_only_retries_on_manual_refresh(self):
        self.history_sync['first'].update(phase='failed', error='offline')
        self.open_history()
        self.assertIn('同步失败', self.page.locator('.gacha-history-status').inner_text())
        self.assertEqual(self.page.locator('.gacha-history-row').count(), 20)
        self.page.clock.install()
        self.page.clock.fast_forward(10000)
        self.assertFalse(any(path == '/api/gacha/history/sync' for path, _ in self.requests))
        self.history_sync['first'].update(phase='ready', error='')
        self.page.locator('#gachaHistoryRefresh').click()
        self.page.wait_for_function('!gachaHistoryState().requesting')
        self.assertNotIn('同步失败', self.page.locator('.gacha-history-status').inner_text())
        self.assertEqual(sum(path == '/api/gacha/history/sync' for path, _ in self.requests), 1)
        self.page.locator('#gachaBack').click()
        self.page.locator('[data-tool="gacha"]').click()
        self.page.wait_for_function('!gachaHistoryState().loading')
        self.assertEqual(sum(path == '/api/gacha/history/sync' for path, _ in self.requests), 1)

    def test_history_account_switch_retains_each_accounts_own_category_and_data(self):
        self.open_history()
        self.page.locator('.gacha-history-pools [data-history-category="up"]').click()
        self.page.wait_for_function("gachaHistoryState().data.category === 'up'")
        self.page.evaluate("switchAccount('second')")
        self.page.wait_for_function("activeAccount === 'second'")
        self.assertTrue(self.page.locator('#gachaSettings').is_visible())
        self.page.locator('[data-gacha-tab="history"]').click()
        self.page.wait_for_function("gachaHistoryState().data?.summary[0].total === 6")
        self.assertEqual(self.page.locator('.gacha-history-stat .gacha-history-total').first.text_content(), '6抽')
        self.page.evaluate("switchAccount('first')")
        self.page.wait_for_function("activeAccount === 'first' && gachaHistoryState().data?.category === 'up'")
        self.assertTrue(self.page.locator('#gachaHistory').is_visible())
        self.assertIn('345', self.page.locator('.gacha-history-total').first.inner_text())

    def test_history_view_does_not_stop_an_active_summon_job(self):
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function('gachaState().job?.running && !gachaState().starting')
        self.open_history()
        self.page.locator('[data-gacha-tab="summon"]').click()
        self.assertEqual(self.page.locator('#gachaStart').inner_text(), '停止')
        self.assertEqual(sum(path == '/api/gacha/start' for path, _ in self.requests), 1)
        self.assertFalse(any(path == '/api/gacha/cancel' for path, _ in self.requests))

    def test_open_history_updates_on_changed_revision_only(self):
        self.open_history()
        self.history_rows['first'][0]['count'] = 33
        self.history_revision['first'] += 1
        self.page.evaluate('pollAutoLogs()')
        self.page.wait_for_function('gachaHistoryState().data.rows[0].count === 33')
        self.assertIn('33', self.page.locator('.gacha-history-count').first.inner_text())
        self.assertEqual(len(self.history_queries), 2)
        self.page.evaluate('pollAutoLogs()')
        self.assertEqual(len(self.history_queries), 2)
        self.page.locator('[data-gacha-tab="summon"]').click()
        self.history_revision['first'] += 1
        self.page.evaluate('pollAutoLogs()')
        self.assertEqual(len(self.history_queries), 2)
        self.assertFalse(any(path == '/api/gacha/history/sync' for path, _ in self.requests))

    def test_old_accounts_delayed_failure_does_not_replace_data_or_block_current_updates(self):
        self.open_history()
        pending = []
        def hold_first_account(route):
            if parse_qs(urlsplit(route.request.url).query).get('account') == ['first']:
                pending.append(route)
            else:
                self.serve(route)
        self.context.route('**/api/gacha/history?*', hold_first_account)
        self.page.evaluate("void loadGachaHistory('first')")
        self.history_sync['second'].update(phase='syncing', done=1)
        self.page.evaluate("switchAccount('second')")
        self.page.wait_for_function("activeAccount === 'second'")
        self.page.locator('[data-gacha-tab="history"]').click()
        self.page.wait_for_function('gachaHistoryState().data?.summary[0].total === 6')
        self.assertTrue(self.page.locator('#gachaHistoryRefresh').is_disabled())
        self.assertEqual(len(pending), 1)
        pending[0].fulfill(status=500, content_type='application/json', body=json.dumps({'error': 'delayed failure'}))
        self.page.wait_for_function("!!gachaHistoryState('first').error")
        self.history_sync['second'].update(phase='ready')
        self.history_revision['second'] += 1
        self.page.evaluate('pollAutoLogs()')
        self.page.wait_for_function("!$('gachaHistoryRefresh').disabled")
        self.assertEqual(self.page.locator('.gacha-history-total').first.text_content(), '6抽')
        self.assertNotIn('delayed failure', self.page.locator('.gacha-history-status').inner_text())

    def test_current_queen_avatar_and_bond_image_load_on_mobile_and_desktop(self):
        self.account_pools['first'][0].update(
            name='【庆典女王艾乐莱思】招募机率UP',
            roles=[{'id': 'H195', 'name': '庆典女王艾乐莱思', 'image': '/assets/avatars/H195.png'}],
            artifacts=[{'id': 'A0443', 'name': '专属的乐趣', 'image': '/assets/gacha/artifacts/A0443.webp'}],
        )
        self.page.evaluate("loadGachaOptions('first')")
        self.page.wait_for_function("gachaState().data.pools[0].roles[0].id === 'H195'")
        for width in (390, 1024):
            self.page.set_viewport_size({'width': width, 'height': 900})
            images = self.page.locator('.gacha-target-media img')
            self.assertEqual(2, images.count())
            self.page.wait_for_function("[...document.querySelectorAll('.gacha-target-media img')].every(img => !img.hidden && img.complete && img.naturalWidth > 0)")
            self.assertEqual(['/assets/avatars/H195.png', '/assets/gacha/artifacts/A0443.webp'],
                             images.evaluate_all("images => images.map(img => img.getAttribute('src'))"))
            self.assertTrue(self.page.locator('.gacha-targets').evaluate("""group => {
                const rows = [...group.querySelectorAll('.settings-row')];
                const [role, artifact] = rows.map(row => row.getBoundingClientRect());
                return rows.length === 2 && role.bottom <= artifact.top && rows.every(row => {
                    const label = row.firstElementChild.getBoundingClientRect();
                    const tile = row.querySelector('.gacha-target-item');
                    const icon = tile.firstElementChild.getBoundingClientRect();
                    const name = tile.lastElementChild.getBoundingClientRect();
                    return label.right < icon.left && icon.bottom < name.top
                        && Math.abs(icon.left + icon.width / 2 - name.left - name.width / 2) < 1;
                });
            }"""), width)
            self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        self.assertFalse(any(path == '/api/gacha/start' for path, _ in self.requests))

    def test_milestone_track_and_manual_claim(self):
        self.assertTrue(self.page.locator('#gachaMilestones').is_hidden())
        self.assertFalse(self.page.locator('#gachaAutoMilestones').is_checked())
        self.account_pools['first'][0]['milestones'] = [{
            'id': 'ActivitySummonUPQuestH806', 'count': 80, 'tiers': [
                {'index': 0, 'target': 80, 'state': 'ready',
                 'rewards': [{'item': '5', 'name': '契约', 'count': 20}]},
                {'index': 1, 'target': 145, 'state': 'progress',
                 'rewards': [{'item': 'A0001', 'name': '羁绊', 'count': 1}]},
            ],
        }]
        self.page.evaluate('loadGachaOptions()')
        track = self.page.locator('.gacha-milestone-track')
        self.assertEqual(track.get_attribute('aria-disabled'), 'false')
        self.assertEqual(self.page.locator('#gachaMilestones button').count(), 0)
        self.assertIn('80 抽', self.page.locator('#gachaMilestones').inner_text())
        self.assertEqual(self.page.locator('.gacha-milestone-head .gacha-milestone-count').inner_text(), '80 抽')
        self.assertEqual(self.page.locator('#gachaMilestones .reward-tier.progress img').get_attribute('src'),
                         '/assets/gacha/artifacts/A0001.webp')
        reward_track = track.locator('reward-track')
        bounds = reward_track.bounding_box()
        x, y = bounds['x'] + 30, bounds['y'] + 15
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        self.page.mouse.move(x + 30, y, steps=4)
        self.page.mouse.up()
        self.assertFalse(any(path == '/api/gacha/milestones/claim' for path, _ in self.requests))
        track.locator('.reward-tier.ready').click()
        self.page.wait_for_selector('#gachaMilestones .reward-tier.claimed')
        self.assertEqual(track.get_attribute('aria-disabled'), 'true')
        track.locator('.reward-tier.claimed').dispatch_event('click')
        self.assertEqual([body for path, body in self.requests if path == '/api/gacha/milestones/claim'],
                         [{'account': 'first', 'poolId': POOL}])

    def test_start_settings_and_stop_use_captured_account_and_single_job(self):
        self.page.locator('#gachaDrawCount').fill('25')
        self.page.locator('label.gacha-stop-row').filter(has=self.page.locator('#gachaStopArtifact')).click()
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("gachaState().job?.running")
        starts = [body for path, body in self.requests if path == '/api/gacha/start']
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]['params'], {'poolId': POOL, 'count': 25,
                                               'stopRole': True, 'stopArtifact': True, 'preferExclusive': True,
                                               'autoMilestones': False})
        self.assertTrue(self.page.locator('#gachaDrawCount').is_disabled())
        self.assertTrue(self.page.locator('#gachaPreferExclusive').is_disabled())
        self.assertEqual(self.page.locator('#gachaStart').inner_text(), '停止')
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '1 / 120')
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("!gachaState().job.running")
        self.assertFalse(self.page.locator('#gachaDrawCount').is_disabled())
        self.assertTrue(self.page.locator('#gachaPreferExclusive').is_enabled())
        self.assertEqual(self.page.locator('#gachaStart').inner_text(), '▶ 开始抽卡')
        self.assertTrue(self.page.locator('#gachaStart').is_enabled())
        self.assertEqual(sum(path == '/api/gacha/start' for path, _ in self.requests), 1)
        self.assertEqual(sum(path == '/api/gacha/cancel' for path, _ in self.requests), 1)

    def test_disabled_specific_priority_is_sent_and_restored_from_saved_settings(self):
        self.page.locator('label.gacha-stop-row').filter(has=self.page.locator('#gachaPreferExclusive')).click()
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("gachaState().job?.running && !gachaState().starting")
        starts = [body for path, body in self.requests if path == '/api/gacha/start']
        self.assertFalse(starts[0]['params']['preferExclusive'])
        self.assertFalse(self.page.locator('#gachaPreferExclusive').is_checked())
        self.assertTrue(self.page.locator('#gachaPreferExclusive').is_disabled())
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("!gachaState().job.running")
        self.page.evaluate('async () => { gachaState().draft = null; await loadGachaOptions(); }')
        self.assertFalse(self.page.locator('#gachaPreferExclusive').is_checked())
        self.assertTrue(self.page.locator('#gachaPreferExclusive').is_enabled())

    def test_recruit_sale_switches_use_current_accounts_toolbox_rules(self):
        role = self.page.get_by_role('switch', name='团员自动分解', exact=True)
        artifact = self.page.get_by_role('switch', name='羁绊自动分解', exact=True)
        self.assertFalse(role.is_checked())
        self.assertFalse(artifact.is_checked())
        self.page.locator('label.gacha-stop-row').filter(has=role).click()
        self.assertIn('按工具箱规则', self.page.locator('#gachaAutoSellRolesHint').inner_text())
        self.assertFalse(self.page.locator('#gachaAutoSellArtifactsHint').is_visible())
        self.page.evaluate("""() => {
            frontendStorageSet('ark_inventory_sale::role::first', JSON.stringify({stars:[]}));
            renderGachaSettings();
        }""")
        self.assertIn('选择星级', self.page.locator('#gachaAutoSellRolesHint').inner_text())
        self.page.evaluate("""() => {
            frontendStorageSet('ark_inventory_sale::role::first',
                JSON.stringify({stars:[3,5], elements:['Ice'], smartKeepSSS:true}));
            frontendStorageSet('ark_inventory_sale::artifact::first',
                JSON.stringify({stars:[4,5], protectedArtifacts:['A0019'], protectedArtifactsVersion:2}));
            frontendStorageSet('ark_inventory_sale::role::second', JSON.stringify({stars:[4]}));
            gachaState().data.nativeSale = {Star3RoleElements:['Dark']};
            renderGachaSettings();
        }""")
        self.assertIn('游戏内已开启', self.page.locator('#gachaAutoSellRolesHint').inner_text())
        self.page.locator('label.gacha-stop-row').filter(has=artifact).click()
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("gachaState().job?.running && !gachaState().starting")
        sent = next(body for path, body in self.requests if path == '/api/gacha/start')
        self.assertEqual(sent['account'], 'first')
        self.assertTrue(sent['params']['autoSellRoles'])
        self.assertTrue(sent['params']['autoSellArtifacts'])
        self.assertEqual(sent['params']['roleSaleRule'], {'stars': [3], 'smartKeepSSS': True})
        self.assertEqual(sent['params']['artifactSaleRule'],
                         {'stars': [4], 'smartKeepMax': True, 'protectedArtifacts': ['A0019']})
        self.assertTrue(role.is_disabled())
        self.assertTrue(artifact.is_disabled())

    def test_replacing_expired_pool_and_editing_settings_survive_reload_without_starting(self):
        self.configs['first'] = {'poolId': 'ExpiredPool', 'count': 41, 'stopRole': True,
                                 'stopArtifact': False, 'preferExclusive': True}
        self.page.evaluate('async () => { gachaState().draft = null; await loadGachaOptions(); }')
        self.page.evaluate('async () => { await gachaState().saving; }')
        self.assertEqual(POOL, self.configs['first']['poolId'])
        self.assertIn('蜜拉贝儿', self.page.locator('.gacha-pool .dd-cur').inner_text())
        self.page.locator('#gachaDrawCount').fill('57')
        self.page.locator('#gachaDrawCount').press('Tab')
        self.page.locator('label.gacha-stop-row').filter(has=self.page.locator('#gachaPreferExclusive')).click()
        self.page.locator('label.gacha-stop-row').filter(has=self.page.locator('#gachaStopArtifact')).click()
        self.page.evaluate('async () => { await gachaState().saving; }')
        expected = {'poolId': POOL, 'count': 57, 'stopRole': True,
                    'stopArtifact': True, 'preferExclusive': False}
        self.assertEqual(expected, self.configs['first'])
        self.assertEqual(expected, self.page.evaluate('ACCOUNTS.first.params.gacha'))
        self.assertEqual({}, self.configs['second'])
        self.page.reload()
        self.page.wait_for_function("typeof enterApp === 'function' && updateStartupReady")
        self.open_app()
        self.assertIn('蜜拉贝儿', self.page.locator('.gacha-pool .dd-cur').inner_text())
        self.assertEqual(0, self.page.locator('.gacha-pool .dd-opt[data-val="ExpiredPool"]').count())
        self.assertEqual('57', self.page.locator('#gachaDrawCount').input_value())
        self.assertFalse(self.page.locator('#gachaPreferExclusive').is_checked())
        self.assertTrue(self.page.locator('#gachaStopArtifact').is_checked())
        self.assertFalse(any(path == '/api/gacha/start' for path, _ in self.requests))
        saves = [body for path, body in self.requests if path == '/api/toggles']
        self.assertTrue(saves)
        self.assertTrue(all(body['account'] == 'first' and body['toggles'] is None
                            and set(body['params']) == {'gacha'} for body in saves))

    def test_start_waits_for_pending_setting_saves_and_keeps_latest_choices(self):
        pending = []

        def hold_first_save(route):
            if not pending:
                pending.append(route)
            else:
                self.serve(route)

        self.context.route('**/api/toggles', hold_first_save)
        self.page.locator('label.gacha-stop-row').filter(has=self.page.locator('#gachaPreferExclusive')).click()
        self.page.locator('label.gacha-stop-row').filter(has=self.page.locator('#gachaStopArtifact')).click()
        self.page.locator('#gachaStart').click()
        self.assertEqual(1, len(pending))
        self.assertFalse(any(path == '/api/gacha/start' for path, _ in self.requests))
        self.serve(pending[0])
        self.page.wait_for_function('gachaState().job?.running && !gachaState().starting')
        self.assertEqual(False, self.configs['first']['preferExclusive'])
        self.assertEqual(True, self.configs['first']['stopArtifact'])
        self.assertEqual(self.configs['first'], self.jobs['first']['params'])
        writes = [path for path, _ in self.requests if path in ('/api/toggles', '/api/gacha/start')]
        self.assertEqual('/api/gacha/start', writes[-1])
        self.assertGreaterEqual(writes.count('/api/toggles'), 2)
        self.assertEqual(1, writes.count('/api/gacha/start'))

    def test_stop_waits_for_in_flight_draw_without_allowing_a_second_start(self):
        self.page.locator('#gachaDrawCount').fill('25')
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("gachaState().job?.running && !gachaState().starting")
        pending = []
        self.context.route('**/api/gacha/cancel', lambda route: pending.append(route))
        self.page.locator('#gachaStart').click()
        self.assertEqual(self.page.locator('#gachaStart').inner_text(), '停止中…')
        self.assertTrue(self.page.locator('#gachaStart').is_disabled())
        self.assertTrue(self.page.locator('#gachaDrawCount').is_disabled())
        self.assertEqual(len(pending), 1)
        self.jobs['first'].update(state='stopping', revision=2, completed=2, guaranteedCount=3)
        pending[0].fulfill(content_type='application/json', body=json.dumps({'job': self.jobs['first']}))
        self.page.wait_for_function("!gachaState().stopping")
        self.assertEqual(self.page.locator('#gachaStart').inner_text(), '停止中…')
        self.assertTrue(self.page.locator('#gachaStart').is_disabled())
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '3 / 120')
        self.account_pools['first'][0]['guaranteedCount'] = 4
        self.jobs['first'].update(state='stopped', running=False, revision=3, completed=3, guaranteedCount=4)
        self.page.evaluate("job => applyGachaJob('first', job)", self.jobs['first'])
        self.page.wait_for_function("$('gachaStart').textContent === '▶ 开始抽卡'")
        self.assertTrue(self.page.locator('#gachaStart').is_enabled())
        self.assertFalse(self.page.locator('#gachaDrawCount').is_disabled())
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '4 / 120')
        self.assertEqual(sum(path == '/api/gacha/start' for path, _ in self.requests), 1)

    def test_server_resets_pity_and_new_run_keeps_current_count(self):
        self.account_pools['first'][0]['guaranteedCount'] = 119
        self.page.evaluate('loadGachaOptions()')
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '119 / 120')
        self.page.locator('#gachaDrawCount').fill('25')
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("gachaState().job?.running && !gachaState().starting")
        self.account_pools['first'][0]['guaranteedCount'] = 0
        self.jobs['first'].update(state='done', running=False, completed=1, revision=3, guaranteedCount=0)
        self.page.evaluate("job => applyGachaJob('first', job)", self.jobs['first'])
        self.page.wait_for_function("$('gachaStart').textContent === '▶ 开始抽卡'")
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '0 / 120')
        self.assertEqual(self.page.locator('#gachaPityProgress').get_attribute('aria-valuenow'), '0')
        self.assertFalse(self.page.locator('#gachaStart').evaluate("el => el.classList.contains('task-stop-button')"))
        self.page.locator('#gachaDrawCount').fill('10')
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("gachaState().job?.running && !gachaState().starting")
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '0 / 120')
        self.assertEqual(self.page.locator('#gachaPityProgress').get_attribute('aria-valuenow'), '0')
        self.assertEqual(sum(path == '/api/gacha/start' for path, _ in self.requests), 2)

    def test_contract_balances_update_while_running_without_rebuilding_controls(self):
        self.page.locator('#gachaDrawCount').fill('25')
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("gachaState().job?.running")
        self.page.evaluate("window.gachaCountControl = $('gachaDrawCount')")
        self.jobs['first'].update(revision=2, completed=1, balances={'TH806': 0, '5': 45},
                                  freeRemaining=0, guaranteedCount=2)
        self.page.evaluate("job => applyGachaJob('first', job)", self.jobs['first'])
        self.assertEqual(self.page.locator('[data-gacha-balance="TH806"]').inner_text(), '0')
        self.assertEqual(self.page.locator('[data-gacha-balance="5"]').inner_text(), '45')
        self.assertTrue(self.page.evaluate("window.gachaCountControl === $('gachaDrawCount')"))
        self.assertEqual(self.page.locator('#gachaDrawCount').input_value(), '25')
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '2 / 120')
        self.assertEqual(self.page.locator('#gachaPityProgress').get_attribute('aria-valuenow'), '2')
        self.assertEqual(self.page.locator('#gachaPityProgress').get_attribute('aria-valuemax'), '120')

    def test_navigation_and_account_switch_keep_running_job_and_own_drafts(self):
        self.account_pools['second'][0]['guaranteedCount'] = 34
        self.page.locator('label.gacha-stop-row').filter(has=self.page.locator('#gachaPreferExclusive')).click()
        self.page.locator('#gachaDrawCount').fill('42')
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("gachaState().job?.running")
        self.jobs['first'].update(revision=2, completed=5, guaranteedCount=6)
        self.account_pools['first'][0]['guaranteedCount'] = 6
        self.page.evaluate("job => applyGachaJob('first', job)", self.jobs['first'])
        self.page.locator('#gachaBack').click()
        self.page.locator('[data-tool="gacha"]').click()
        self.page.wait_for_function("gachaState().job?.running")
        self.page.evaluate("switchAccount('second')")
        self.page.wait_for_function("!!gachaState().data")
        self.assertEqual(self.page.locator('#gachaStart').inner_text(), '▶ 开始抽卡')
        self.assertTrue(self.page.locator('#gachaPreferExclusive').is_checked())
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '34 / 120')
        self.page.locator('#gachaDrawCount').fill('13')
        self.page.evaluate("switchAccount('first')")
        self.page.wait_for_function("activeAccount === 'first' && $('gachaDrawCount').value === '42'")
        self.assertTrue(self.page.locator('#gachaStart').is_enabled())
        self.assertEqual(self.page.locator('#gachaStart').inner_text(), '停止')
        self.assertFalse(self.page.locator('#gachaPreferExclusive').is_checked())
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '6 / 120')
        self.page.evaluate("switchAccount('second')")
        self.page.wait_for_function("activeAccount === 'second' && $('gachaDrawCount').value === '13'")
        self.assertEqual(sum(path == '/api/gacha/start' for path, _ in self.requests), 1)
        self.assertFalse(any(path == '/api/gacha/cancel' for path, _ in self.requests))

    def test_selected_pool_has_its_own_pity_count_and_limit(self):
        normal = next(pool for pool in gacha.options(ReplayClient().account_state) if pool['id'] == 'NormalSummon')
        normal['guaranteedCount'] = 57
        self.account_pools['first'].append(normal)
        self.page.evaluate('loadGachaOptions()')
        self.page.locator('.gacha-pool .dd-btn').click()
        self.page.locator('.gacha-pool .dd-opt[data-val="NormalSummon"]').click()
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '57 / 180')
        self.assertEqual(self.page.locator('#gachaPityProgress').get_attribute('aria-valuemax'), '180')
        self.page.locator('.gacha-pool .dd-btn').click()
        self.page.locator(f'.gacha-pool .dd-opt[data-val="{POOL}"]').click()
        self.assertEqual(self.page.locator('#gachaPityCount').inner_text(), '1 / 120')
        self.assertFalse(any(path == '/api/gacha/start' for path, _ in self.requests))

    def test_mobile_and_desktop_have_no_horizontal_overflow(self):
        self.page.locator('#gachaDrawCount').fill('9999')
        self.page.locator('#gachaStart').click()
        self.page.wait_for_function("gachaState().job?.running && !gachaState().starting")
        self.jobs['first'].update(revision=2, completed=1234, guaranteedCount=119)
        self.page.evaluate("job => applyGachaJob('first', job)", self.jobs['first'])
        for width in [360, 390, 1280]:
            self.page.set_viewport_size({'width': width, 'height': 900})
            for theme in ['light', 'dark']:
                self.page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                self.assertTrue(self.page.locator('#gachaPage').evaluate(
                    "root => root.scrollWidth <= root.clientWidth + 1"), (width, theme))
                self.assertTrue(self.page.locator('#gachaPityProgress').evaluate("""bar => {
                    const track = bar.getBoundingClientRect(), count = document.getElementById('gachaPityCount').getBoundingClientRect();
                    return track.width > 0 && track.right < count.left && Math.abs(track.top + track.height/2 - count.top - count.height/2) < 1;
                }"""), (width, theme))
                self.assertTrue(self.page.locator('.gacha-progress-row').evaluate("""row => {
                    const pity = row.getBoundingClientRect();
                    const pool = document.querySelector('.gacha-pool').getBoundingClientRect();
                    return Math.abs(pity.left - pool.left) < 1 && Math.abs(pity.right - pool.right) < 1;
                }"""), (width, theme))


if __name__ == '__main__':
    unittest.main()
