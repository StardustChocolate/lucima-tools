"""Real mobile/desktop event-shop UI with local fixtures and no game traffic."""
from copy import deepcopy
import json
import mimetypes
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import sync_playwright

from backend import activity_store, runtime_data, tasks
from tools.test_activity_store import CURRENT, ITEM, NOW, OLD, catalog, state

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://event-shop-test.invalid'


class ActivityStoreUITests(unittest.TestCase):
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
        self.enterContext(patch.object(activity_store, 'catalog', side_effect=catalog))
        self.states = {email: activity_store.status(state(), now_ms=NOW) for email in ('first', 'second')}
        self.params, self.requests, self.errors = {'first': {}, 'second': {}}, [], []
        self.preferences = {}
        self.unexpected = []
        self.context = self.browser.new_context(viewport={'width': 390, 'height': 900}, has_touch=True)
        self.addCleanup(self.context.close)
        self.context.route('**/*', self.serve)
        self.page = self.context.new_page()
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.set_default_timeout(5000)
        self.page.goto(ORIGIN)
        self.enter_app()
        self.root = self.page.locator('#auto-activity_store')

    def enter_app(self, email='first'):
        self.page.wait_for_function("typeof enterApp === 'function' && updateStartupReady")
        self.page.evaluate("""async email => {
            for (const account of ['first', 'second']) rememberAccount({account, status:{name:account}});
            activeAccount=email; enterApp(); await loadTasks(); showSection('auto');
        }""", email)

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertEqual(self.unexpected, [])

    def serve(self, route):
        url = urlsplit(route.request.url)
        path = unquote(url.path)
        body = route.request.post_data_json if route.request.method == 'POST' else None
        self.requests.append((path, body))
        if url.netloc != urlsplit(ORIGIN).netloc:
            self.unexpected.append(route.request.url)
            route.abort()
            return
        if path.startswith('/api/'):
            email = (body or {}).get('account') or parse_qs(url.query).get('account', ['first'])[0]
            if path == '/api/toggles':
                self.params[email].update(body.get('params') or {})
            if path == '/api/preferences' and body:
                self.preferences = body['settings']
            if path == '/api/activity-store/buy':
                snapshot = deepcopy(self.states[email])
                purchased, lines = [], []
                for index, pick in enumerate(body['picks']):
                    store = next(shop for shop in snapshot['stores'] if shop['id'] == pick['storeId'])
                    good = next(g for g in store['goods'] if g['id'] == pick['itemId'])
                    quantity = min(pick['count'], good['remaining'])
                    if not quantity:
                        lines.append(f"{good['name']}已售罄")
                        continue
                    lines.append(f"购入{good['name']} ×{quantity}")
                    good['bought'] += quantity
                    good['remaining'] -= quantity
                    store['wallet'][good['currency']] -= quantity * good['price']
                    for item in store['goods']:
                        item['balance'] = store['wallet'][item['currency']]
                        item['buyable'] = min(item['remaining'], item['balance'] // item['price'])
                    purchased.append(index)
                snapshot['serverNowMs'] += 1000
                self.states[email] = snapshot
                skipped = len(body['picks']) - len(purchased)
                detail = f'已购买 {len(purchased)} 项' + (f' · 售罄跳过 {skipped} 项' if skipped else '')
                route.fulfill(content_type='application/json', body=json.dumps({
                    'ok': True, 'detail': detail, 'lines': lines, 'skipped': not purchased, 'shelf': snapshot,
                    'purchased': purchased,
                    'nextClaims': {'activity_store': snapshot},
                }))
                return
            responses = {
                '/api/accounts': {'accounts': []}, '/api/preferences': {'settings': self.preferences},
                '/api/config': {'platform': 'windows', 'version': 'test'},
                '/api/tasks': {'toggle': [t for t in tasks.toggle_tasks() if t['id'] == 'activity_store'],
                               'manual': [{'id': 'store_buy', 'ui': 'storebuy', 'name': '商店购买', 'desc': ''}]},
                '/api/update/status': {'testServer': True, 'available': False},
                '/api/update/check': {'testServer': True, 'available': False},
                '/api/resources/status': {'phase': 'ready'},
                '/api/logs/auto': {'entries': [], 'logSeq': 0, 'gameDataSnapshot': self.states[email]['dataVersion']},
                '/api/toggles': {'ok': True, 'params': self.params[email]},
                '/api/activity-store/options': self.states[email],
                '/api/status': {'status': {}, 'nextClaims': {'activity_store': self.states[email]}},
                '/api/tasks/auto': {'results': []},
            }
            if path not in responses:
                self.unexpected.append(path)
            route.fulfill(content_type='application/json', body=json.dumps(responses.get(path, {})))
            return
        file = ROOT / 'frontend/index.html' if path == '/' else (
            ROOT / 'frontend' / path.removeprefix('/static/') if path.startswith('/static/') else ROOT / path.lstrip('/'))
        if not file.resolve().is_relative_to(ROOT):
            self.unexpected.append(path)
            route.abort()
            return
        if not file.is_file():
            if not path.startswith('/assets/items/'):
                self.unexpected.append(path)
            route.fulfill(status=404, body='')
            return
        route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or 'application/octet-stream')

    def open_options(self):
        self.root.locator('.activity-store-toggle').click()
        self.page.wait_for_function("!!accountOptionCache('activityStore')")
        self.assertTrue(self.root.locator('.activity-store-wrap').is_visible())

    def test_auto_select_all_confirms_once_and_only_changes_current_shop(self):
        self.open_options()
        all_box = self.root.get_by_role('checkbox', name='全选', exact=True)
        label = self.root.locator('.activity-store-all')
        modal = self.page.locator('#confirmModal')

        def saves():
            return [body for path, body in self.requests if path == '/api/toggles' and body]

        label.click()
        self.assertEqual(modal.locator('#confirmMessage').inner_text(),
                         '全选会实时生效，确定商店中没有不想购买的物品吗？')
        self.assertFalse(all_box.is_checked())
        modal.locator('.confirm-cancel').click()
        self.assertEqual(saves(), [])
        self.root.locator(f'[data-event-store="{OLD}"]').click()
        self.root.locator(f'[data-event-good="{OLD}_2"]').click()
        self.root.locator(f'[data-event-store="{CURRENT}"]').click()
        self.root.locator(f'[data-event-good="{ITEM}"]').click()
        self.assertTrue(all_box.evaluate('el => el.indeterminate'))
        label.click()
        modal.locator('.confirm-backdrop').click(position={'x': 5, 'y': 5})
        self.assertTrue(all_box.evaluate('el => el.indeterminate'))
        self.assertEqual(len(saves()), 2)
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '478/ 450')

        all_box.press('Space')
        updated = deepcopy(self.states['first'])
        updated['serverNowMs'] += 1000
        updated['stores'][0]['wallet']['AH806'] = 298
        updated['stores'][0]['goods'][0].update(bought=2, remaining=3)
        self.page.evaluate("value => {NEXT_CLAIMS.activity_store=value;renderNextClaims()}", updated)
        with self.page.expect_response('**/api/toggles'):
            modal.locator('#confirmAction').click()
        self.assertTrue(all_box.is_checked())
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '298/ 1,470')
        self.assertEqual(len(saves()), 3)
        saved = saves()[-1]
        self.assertFalse(saved['toggles'].get('activity_store'))
        targets = saved['params']['activity_store']
        self.assertCountEqual(targets['items'], [OLD + '_2', ITEM, CURRENT + '_1'])
        self.assertEqual(targets['periods'][CURRENT], updated['stores'][0]['startMs'])
        with self.page.expect_response('**/api/toggles'):
            label.click()
        self.assertFalse(modal.is_visible())
        self.assertEqual(len(saves()), 4)
        self.assertEqual(saves()[-1]['params']['activity_store']['items'], [OLD + '_2'])
        self.assertEqual(self.root.locator('.guild-store-good.selected').count(), 0)
        self.assertFalse(any(path in ('/api/tasks/auto', '/api/activity-store/buy') for path, _ in self.requests))

    def test_auto_select_all_rejects_changed_shelf_or_account(self):
        self.open_options()
        label = self.root.locator('.activity-store-all')
        snapshot = deepcopy(self.states['first'])
        for change in ('period', 'goods', 'account'):
            with self.subTest(change=change):
                label.click()
                if change == 'account':
                    self.page.evaluate("activeAccount='second'; NEXT_CLAIMS={}; renderAutoPanel(TOGGLE_TASKS)")
                else:
                    if change == 'period':
                        snapshot['stores'][0]['startMs'] += 1000
                    else:
                        snapshot['stores'][0]['goods'][0]['id'] = 'new-product'
                    snapshot['serverNowMs'] += 1000
                    self.page.evaluate("value => {NEXT_CLAIMS.activity_store=value;renderNextClaims()}", snapshot)
                self.page.locator('#confirmAction').click()
                self.assertEqual(self.params, {'first': {}, 'second': {}})
                self.assertFalse(any(path == '/api/toggles' and body for path, body in self.requests))

    def test_auto_select_all_failed_save_restores_partial_selection(self):
        self.open_options()
        self.root.locator(f'[data-event-good="{ITEM}"]').click()
        self.page.route('**/api/toggles', lambda route: route.fulfill(status=503, json={'detail': '保存异常'}))
        self.root.locator('.activity-store-all').click()
        self.page.locator('#confirmAction').click()
        self.page.locator('#log .l-err').filter(has_text='保存购买目标失败：保存异常').wait_for(state='attached')
        self.assertTrue(self.root.locator('.activity-store-all input').evaluate('el => el.indeterminate'))
        self.assertEqual(self.root.locator('.guild-store-good.selected').count(), 1)
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '478/ 450')

    def test_shops_switch_and_limited_targets_save_without_starting_when_disabled(self):
        self.open_options()
        self.assertEqual(self.root.locator('[data-event-store]').count(), 2)
        for sid, portrait in ((CURRENT, 'H806'), (OLD, 'H610')):
            tab = self.root.locator(f'[data-event-store="{sid}"]')
            days = 8 if sid == CURRENT else 1
            self.assertEqual(tab.inner_text().splitlines(), ['活动商店', f'剩 {days} 天'])
            self.assertEqual(tab.locator('img').get_attribute('src'), f'/assets/avatars/{portrait}.png')
        self.assertEqual(self.root.locator('.guild-store-good').count(), 2)
        self.assertEqual(self.root.locator('[data-event-good$="_28"]').count(), 0)
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '478/ 0')
        self.root.locator(f'[data-event-good="{ITEM}"]').click()
        self.page.wait_for_function("ACCOUNTS.first.params.activity_store?.items?.length === 1")
        self.assertEqual(self.params['first']['activity_store']['items'], [ITEM])
        self.assertTrue(self.root.locator(f'[data-event-good="{ITEM}"] input').is_checked())
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '478/ 450')
        self.root.locator(f'[data-event-good="{CURRENT}_1"]').click()
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '478/ 1,650')
        self.root.locator(f'[data-event-good="{CURRENT}_1"]').click()
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '478/ 450')
        self.root.locator(f'[data-event-store="{OLD}"]').click()
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '180/ 0')
        self.assertFalse(any(path == '/api/tasks/auto' for path, _ in self.requests))

    def test_product_titles_show_bundle_amount_only_once(self):
        self.open_options()
        cases = [
            ('2個上級火元素', 2, '2個上級火元素'),
            ('3个中级水元素', 3, '3个中级水元素'),
            ('蜜拉贝儿招募契约X5', 5, '蜜拉贝儿招募契约X5'),
            ('专属契约 ×5', 5, '专属契约 ×5'),
            ('专属契约 x 5', 5, '专属契约 x 5'),
            ('专属契约', 5, '专属契约 ×5'),
            ('2★团员券', 5, '2★团员券 ×5'),
            ('5★羁绊券', 1, '5★羁绊券'),
        ]
        snapshot = deepcopy(self.states['first'])
        template = snapshot['stores'][0]['goods'][0]
        snapshot['stores'][0]['goods'] = [
            {**template, 'id': f'{CURRENT}_title_{index}', 'name': name, 'amount': amount}
            for index, (name, amount, _) in enumerate(cases)
        ]
        self.page.evaluate("value => renderActivityStoreProgress('activity_store', value)", snapshot)
        self.assertEqual(self.root.locator('.guild-store-name').all_text_contents(),
                         [expected for _, _, expected in cases])
        self.page.set_viewport_size({'width': 1280, 'height': 900})
        shelf = self.root.locator('.activity-store-goods')
        for width, columns in ((280, 1), (486, 2), (732, 3)):
            with self.subTest(shelf_width=width):
                shelf.evaluate('(el, width) => { el.style.width = `${width}px`; }', width)
                self.assertEqual(shelf.evaluate(
                    'el => getComputedStyle(el).gridTemplateColumns.split(" ").length'), columns)
                self.assertTrue(shelf.evaluate('el => el.scrollWidth <= el.clientWidth + 1'))
        self.assertFalse(any(path == '/api/tasks/auto' for path, _ in self.requests))

    def test_regular_shop_labels_icons_and_periodic_targets(self):
        data = json.loads((ROOT / 'assets/game_config.json').read_text(encoding='utf8'))['activityStores']
        snapshot = state()
        snapshot['ActivityDBSettingContainer']['SettingList'].append(
            {'ActivityID': 'Version_VIPGIFT', 'IsIgnoreTime': True})
        with patch.object(activity_store, 'catalog', return_value=data):
            self.states['first'] = activity_store.status(snapshot, now_ms=NOW)
        self.open_options()
        self.assertEqual(self.root.locator('[data-event-store]').evaluate_all(
            'els => els.map(el => el.dataset.eventStore)'), [*activity_store.REGULAR_STORES, OLD, CURRENT])
        for sid in activity_store.REGULAR_STORES:
            tab = self.root.locator(f'[data-event-store="{sid}"]')
            tab.click()
            self.assertEqual(tab.inner_text(), data['stores'][sid]['name'])
            self.assertEqual(tab.locator('img').get_attribute('src'), '/assets/ui/' + data['stores'][sid]['icon'] + '.png')
            if sid == 'VIPGift':
                image = self.root.locator('[data-event-good="VIPGIFT_VIP0"] .guild-store-icon')
                self.assertEqual(image.get_attribute('src'), '/assets/ui/activity_on.png')
                self.page.wait_for_function("document.querySelector('[data-event-good=VIPGIFT_VIP0] .guild-store-icon')?.naturalWidth > 0")
            if sid == 'OathCertificate':
                for product, currency in [('OathCertificate14', '22'), ('OathCertificate13', '21')]:
                    good = self.root.locator(f'[data-event-good="{product}"]')
                    src = f'/assets/items/{currency}.png'
                    self.assertEqual(good.locator('.guild-store-price img').get_attribute('src'), src)
                    self.assertEqual(self.root.locator(f'.guild-store-balances img[src="{src}"]').count(), 1)
            if sid == 'FriendShip':
                self.assertEqual(self.root.locator('[data-event-good]').evaluate_all('els => els.map(el => el.dataset.eventGood)'),
                                 [f'FriendShip{i}' for i in (3, 4, 10, 11, 12, 5, 6, 7)])
        daily = self.root.locator('[data-event-good="MedalHonor2"]')
        self.assertIn('每日', daily.inner_text())
        daily.click()
        self.page.wait_for_function("ACCOUNTS.first.params.activity_store.items.includes('MedalHonor2')")
        self.assertNotIn('MedalHonor', self.params['first']['activity_store']['periods'])

    def test_equipment_uses_equipment_images_and_chips_keep_item_images(self):
        self.open_options()
        snapshot = deepcopy(self.states['first'])
        template = snapshot['stores'][0]['goods'][0]
        snapshot['stores'][0]['goods'] = [
            {**template, 'id': f'{CURRENT}_icon_{sid}', 'item': sid}
            for sid in ('E1161', 'EC11')
        ]
        self.page.evaluate("value => renderActivityStoreProgress('activity_store', value)", snapshot)
        for sid, category in (('E1161', 'equip'), ('EC11', 'items')):
            with self.subTest(sid=sid):
                image = self.root.locator(f'[data-event-good="{CURRENT}_icon_{sid}"] .guild-store-icon')
                expected = f'/assets/{category}/{sid}.png'
                self.assertEqual(expected, image.get_attribute('src'))
                self.page.wait_for_function("src => [...document.images].some(img => img.getAttribute('src') === src && img.naturalWidth > 0)", arg=expected)
                self.assertGreater(image.evaluate('img => img.naturalWidth'), 0)
                self.assertEqual(expected, self.page.evaluate("id => {const tile = document.createElement('div'); tile.innerHTML = itemTileHTML({id, count:1}); return tile.querySelector('img').getAttribute('src')}", sid))

    def test_switching_accounts_restores_panel_tab_and_targets(self):
        self.open_options()
        self.root.locator(f'[data-event-good="{ITEM}"]').click()
        self.root.locator(f'[data-event-store="{OLD}"]').click()
        self.page.evaluate("activeAccount='second'; NEXT_CLAIMS={}; renderAutoPanel(TOGGLE_TASKS)")
        self.assertFalse(self.root.locator('.auto-body').is_visible())
        self.page.evaluate("activeAccount='first'; NEXT_CLAIMS={}; renderAutoPanel(TOGGLE_TASKS)")
        self.assertTrue(self.root.locator('.auto-body').is_visible())
        self.assertTrue(self.root.locator(f'[data-event-store="{OLD}"]').evaluate("el => el.classList.contains('active')"))
        self.root.locator(f'[data-event-store="{CURRENT}"]').click()
        self.assertTrue(self.root.locator(f'[data-event-good="{ITEM}"] input').is_checked())
        self.assertEqual(self.params['second'], {})

    def test_live_purchase_updates_stock_and_balance_without_resetting_selection(self):
        self.open_options()
        self.root.locator(f'[data-event-good="{ITEM}"]').click()
        snapshot = deepcopy(self.states['first'])
        snapshot['stores'][0]['wallet']['AH806'] = 298
        snapshot['stores'][0]['goods'][0].update(bought=2, remaining=3, buyable=3)
        snapshot['serverNowMs'] += 1000
        self.page.evaluate("value => {NEXT_CLAIMS.activity_store=value;renderNextClaims()}", snapshot)
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '298/ 270')
        snapshot['stores'][0]['wallet']['AH806'] = 28
        snapshot['stores'][0]['goods'][0].update(bought=5, remaining=0, buyable=0)
        snapshot['serverNowMs'] += 1000
        self.page.evaluate("value => {NEXT_CLAIMS.activity_store=value;renderNextClaims()}", snapshot)
        self.assertIn('已售罄', self.root.locator(f'[data-event-good="{ITEM}"]').inner_text())
        self.assertEqual(self.root.locator('.guild-store-balances').text_content(), '28/ 0')
        self.assertTrue(self.root.locator(f'[data-event-good="{ITEM}"] input').is_checked())

    def test_mobile_and_desktop_have_no_horizontal_overflow_and_images_fall_back(self):
        self.open_options()
        for width in (320, 390, 1024):
            self.page.set_viewport_size({'width': width, 'height': 900})
            self.assertTrue(self.root.locator('.activity-store-goods').evaluate('''grid => {
                const shelf = grid.getBoundingClientRect();
                return grid.scrollWidth <= grid.clientWidth + 1 && [...grid.children].every(row => {
                    const card = row.getBoundingClientRect();
                    const rect = selector => row.querySelector(selector).getBoundingClientRect();
                    const art = rect('.guild-store-icon'), copy = rect('.guild-store-copy');
                    const price = rect('.guild-store-price'), check = rect('.check-box');
                    return card.left >= shelf.left && card.right <= shelf.right + 1 && card.height >= 54 &&
                        art.right <= copy.left && copy.right <= price.left && price.right <= check.left;
                });
            }'''))
            self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        self.page.wait_for_function("[...document.querySelectorAll('.activity-store-wrap img')].every(img => img.hidden || img.complete && img.naturalWidth > 0)")

    def test_shelf_heading_centers_deadline_and_keeps_select_all_on_the_right(self):
        self.check_shelf_heading()

    def test_amount_and_requirement_share_the_same_baseline(self):
        self.states['first']['stores'][0]['wallet']['AH806'] = 590
        self.open_options()
        amount = self.root.locator('.activity-store-amount')
        self.assertEqual(amount.inner_text().replace('\n', ''), '590/ 0')
        for width in (320, 390, 1050):
            self.page.set_viewport_size({'width': width, 'height': 900})
            self.assertTrue(amount.evaluate("""el => {
                const [left, right] = [...el.children];
                const a = getComputedStyle(left), b = getComputedStyle(right);
                return a.fontFamily === b.fontFamily && a.lineHeight === b.lineHeight &&
                    a.fontSize === b.fontSize && getComputedStyle(el).alignItems === 'baseline' &&
                    Math.abs(left.getBoundingClientRect().bottom - right.getBoundingClientRect().bottom) < 1;
            }"""))

    def test_data_rebuild_refreshes_both_open_shelves_once_without_relogin(self):
        self.page.evaluate("clearInterval(autoLogTimer); ensureAccountStarted = () => {}")
        self.states['first']['dataVersion'] = 'catalog_117147-b18'
        self.open_options()
        self.root.locator(f'[data-event-good="{ITEM}"]').click()
        self.page.evaluate("showSection('manual')")
        manual = self.page.locator('#store-store_buy')
        manual.locator('.store-toggle').click()
        manual.locator(f'[data-event-store="{CURRENT}"]').click()
        row = manual.locator(f'[data-manual-good="{ITEM}"]')
        row.locator('.count-in').fill('2')
        row.locator('.manual-store-pick').click()
        snapshot = self.states['first']
        snapshot['dataVersion'] = 'catalog_117147-b32'
        snapshot['stores'].append({**snapshot['stores'][0], 'id': 'Normal', 'name': '一般',
                                   'regular': True, 'endMs': None, 'goods': []})
        self.requests.clear()
        self.page.evaluate('pollAutoLogs()')
        manual.locator('[data-event-store="Normal"]').wait_for()
        self.assertEqual(row.locator('.count-in').input_value(), '2')
        self.assertTrue(row.get_by_role('checkbox').is_checked())
        self.page.evaluate("showSection('auto')")
        self.root.locator('[data-event-store="Normal"]').wait_for()
        self.assertTrue(self.root.locator(f'[data-event-good="{ITEM}"] input').is_checked())
        self.page.evaluate('pollAutoLogs()')
        self.assertEqual([path for path, _ in self.requests].count('/api/activity-store/options'), 1)
        self.assertFalse(any(path in ('/api/activity-store/buy', '/api/login', '/api/refresh') for path, _ in self.requests))

    def test_shelf_heading_on_webviews_without_has_or_container_queries(self):
        # Simulate a WebView that ignores unsupported selectors and at-rules.
        self.page.evaluate("""() => {
            for (const sheet of document.styleSheets) {
                for (let i = sheet.cssRules.length - 1; i >= 0; i--) {
                    const rule = sheet.cssRules[i];
                    if (rule.selectorText?.includes(':has(') || rule.cssText.startsWith('@container')) {
                        sheet.deleteRule(i);
                    }
                }
            }
        }""")
        self.check_shelf_heading()

    def check_shelf_heading(self):
        self.states['first']['stores'][0]['wallet']['AH806'] = 1234567
        self.states['first']['stores'][1].update(endMs=None, goods=[])
        self.open_options()
        manual = self.page.locator('#store-store_buy')
        for root in (self.root, manual):
            if root is manual:
                self.page.evaluate("showSection('manual')")
                manual.locator('.store-toggle').click()
            heading = root.locator('.activity-store-heading')
            for width in (320, 360, 390, 412, 1050):
                with self.subTest(manual=root is manual, width=width):
                    self.page.set_viewport_size({'width': width, 'height': 900})
                    self.assertTrue(heading.evaluate("""el => {
                        const rect = selector => el.querySelector(selector).getBoundingClientRect();
                        const bar = el.getBoundingClientRect(), wallet = rect('.guild-store-balances');
                        const time = rect('.activity-store-deadline'), all = rect('.activity-store-all');
                        return Math.abs(time.left + time.right - bar.left - bar.right) < 2 &&
                            Math.abs(time.top + time.bottom - all.top - all.bottom) < 2 &&
                            wallet.right <= time.left && time.right <= all.left && Math.abs(bar.right - all.right) < 1 &&
                            [...el.querySelectorAll('.activity-store-amount, .activity-store-all')].every(
                                item => item.scrollWidth <= item.clientWidth + 1);
                    }"""))
            root.locator(f'[data-event-store="{OLD}"]').click()
            self.assertEqual(heading.locator('.activity-store-deadline').count(), 0)
            self.assertTrue(heading.get_by_role('checkbox', name='全选').is_disabled())
            self.assertTrue(heading.evaluate("""el => {
                const bar = el.getBoundingClientRect();
                const all = el.querySelector('.activity-store-all').getBoundingClientRect();
                return Math.abs(bar.right - all.right) < 1 && Math.abs(bar.top + bar.bottom - all.top - all.bottom) < 2;
            }"""))

    def prepare_long_store_and_short_store(self):
        store = next(s for s in self.states['first']['stores'] if s['id'] == CURRENT)
        template = next(g for g in store['goods'] if g['id'] == ITEM)
        store['goods'] = [{**template, 'id': f'item-{index}'} for index in range(50)]
        short_store = next(s for s in self.states['first']['stores'] if s['id'] == OLD)
        short_store['goods'] = short_store['goods'][:1]
        return template

    def check_half_height_scrolling(self, shelf, stationary):
        shelf.wait_for()
        for width, height in ((1280, 900), (390, 760)):
            with self.subTest(width=width, height=height):
                self.page.set_viewport_size({'width': width, 'height': height})
                shelf.evaluate('el => el.scrollTop = 0')
                content_height = self.page.locator('#content').evaluate('''el => new Promise(resolve => {
                    const observer = new ResizeObserver(([entry]) => {
                        observer.disconnect();
                        resolve(entry.contentRect.height);
                    });
                    observer.observe(el);
                })''')
                size = shelf.bounding_box()
                self.assertAlmostEqual(size['height'], content_height / 2, delta=2)
                self.assertLess(size['height'], shelf.evaluate('el => el.scrollHeight'))
                positions = [item.bounding_box()['y'] for item in stationary]
                shelf.evaluate('el => el.scrollTop = el.scrollHeight')
                self.assertGreater(shelf.evaluate('el => el.scrollTop'), 0)
                for item, y in zip(stationary, positions):
                    self.assertAlmostEqual(item.bounding_box()['y'], y, delta=1)

    def check_short_store(self, root, shelf):
        root.locator(f'[data-event-store="{OLD}"]').click()
        self.assertEqual(shelf.evaluate('el => el.scrollTop'), 0)
        self.assertTrue(shelf.evaluate('el => el.clientHeight === el.scrollHeight'))
        self.assertAlmostEqual(shelf.bounding_box()['height'],
                               shelf.locator('.guild-store-good').first.bounding_box()['height'], delta=3)

    def test_long_auto_shelf_scrolls_independently_and_preserves_position(self):
        self.prepare_long_store_and_short_store()
        self.open_options()
        shelf = self.root.locator('.activity-store-goods')
        self.check_half_height_scrolling(shelf, [self.root.locator('.activity-store-tabs'),
                                                self.root.locator('.activity-store-heading')])
        top = shelf.evaluate('el => el.scrollTop')
        tail = shelf.locator('[data-event-good]').last
        tail.click()
        self.assertTrue(tail.get_by_role('checkbox').is_checked())
        self.assertAlmostEqual(shelf.evaluate('el => el.scrollTop'), top, delta=1)
        self.check_short_store(self.root, shelf)

    def test_long_manual_shelf_scrolls_independently_and_preserves_position(self):
        template = self.prepare_long_store_and_short_store()
        self.page.evaluate("showSection('manual')")
        manual = self.page.locator('#store-store_buy')
        manual.locator('.store-toggle').click()
        shelf = manual.locator('.manual-store-goods')
        footer = manual.locator('.manual-store-footer')
        buy_button = footer.get_by_role('button', name='批量购买', exact=True)
        self.check_half_height_scrolling(shelf, [manual.locator('.activity-store-tabs'), buy_button])
        size = shelf.bounding_box()
        self.assertGreaterEqual(footer.bounding_box()['y'], size['y'] + size['height'] - 1)

        tail = shelf.locator('[data-manual-good]').last
        top = shelf.evaluate('el => el.scrollTop')
        tail.locator('.manual-store-pick').click()
        tail.get_by_role('button', name='减少', exact=False).click()
        self.assertTrue(tail.get_by_role('checkbox').is_checked())
        self.assertEqual(tail.get_by_role('spinbutton').input_value(), str(template['limit'] - 1))
        self.assertAlmostEqual(shelf.evaluate('el => el.scrollTop'), top, delta=1)
        buy_button.click()
        self.page.locator('#log').get_by_text('[商店购买] 已购买 1 项', exact=True).wait_for(state='attached')
        self.assertEqual(self.page.locator('#messageToastRegion .message-toast').count(), 0)
        self.assertTrue(tail.get_by_role('checkbox').is_checked())
        self.assertAlmostEqual(shelf.evaluate('el => el.scrollTop'), top, delta=1)

        self.check_short_store(manual, shelf)

    def test_manual_select_all_keeps_counts_and_other_shops_until_batch_purchase(self):
        self.states['first']['stores'][0]['goods'][1].update(bought=1, remaining=0, buyable=0)
        self.page.evaluate("showSection('manual')")
        manual = self.page.locator('#store-store_buy')
        manual.locator('.store-toggle').click()
        all_box = manual.get_by_role('checkbox', name='全选', exact=True)
        label = manual.locator('.activity-store-all')
        summary = manual.locator('.manual-store-summary')
        manual.locator(f'[data-event-store="{OLD}"]').click()
        manual.locator(f'[data-manual-good="{OLD}_2"]').click()
        manual.locator(f'[data-event-store="{CURRENT}"]').click()
        self.assertFalse(all_box.is_checked())
        self.assertFalse(all_box.evaluate('el => el.indeterminate'))
        count = manual.locator(f'[data-manual-good="{ITEM}"] .count-in')
        count.fill('2')
        label.click()
        self.assertFalse(self.page.locator('#confirmModal').is_visible())
        self.assertTrue(all_box.is_checked())
        self.assertEqual(manual.locator('.guild-store-good.selected input:checked').count(), 2)
        self.assertIn('已售罄', manual.locator('.guild-store-good.selected').last.inner_text())
        self.assertIn('已选 3 项', summary.inner_text())
        self.assertEqual(summary.locator('.guild-store-balances b').all_text_contents(), ['180', '450'])
        label.click()
        self.assertEqual(manual.locator('.guild-store-good.selected').count(), 0)
        self.assertIn('已选 1 项', summary.inner_text())
        self.assertEqual(count.input_value(), '2')
        manual.locator(f'[data-manual-good="{CURRENT}_1"]').click()
        self.assertTrue(all_box.evaluate('el => el.indeterminate'))
        label.click()
        manual.locator(f'[data-event-store="{OLD}"]').click()
        self.assertTrue(all_box.evaluate('el => el.indeterminate'))
        manual.locator(f'[data-event-store="{CURRENT}"]').click()
        self.assertTrue(all_box.is_checked())
        self.assertEqual(count.input_value(), '2')
        self.assertFalse(any(path in ('/api/toggles', '/api/activity-store/buy') for path, _ in self.requests))

        pending = []
        self.page.route('**/api/activity-store/buy', lambda route: pending.append(route))
        with self.page.expect_request('**/api/activity-store/buy'):
            manual.locator('.manual-store-buy').click()
        self.assertTrue(all_box.is_disabled())
        self.serve(pending[0])
        self.page.locator('#log').get_by_text('[商店购买] 已购买 2 项 · 售罄跳过 1 项').wait_for(state='attached')
        self.assertTrue(all_box.is_enabled())
        self.assertTrue(all_box.is_checked())
        self.assertEqual(count.input_value(), '2')

    def test_manual_store_batches_selected_counts_and_keeps_sold_out_items_editable(self):
        self.states['first']['stores'][0]['goods'][0].update(bought=3, remaining=2, buyable=2)
        self.states['first']['stores'][0]['goods'][1].update(bought=1, remaining=0, buyable=0)
        self.states['first']['stores'][1]['goods'][0].update(bought=5, remaining=0, buyable=0)
        self.open_options()
        tabs = self.root.locator('[data-event-store]').all_text_contents()
        names = self.root.locator('.guild-store-name').all_text_contents()
        self.page.evaluate("showSection('manual')")
        manual = self.page.locator('#store-store_buy')
        manual.locator('.store-toggle').click()
        goods = manual.locator('[data-manual-good]')
        goods.first.wait_for()
        self.assertEqual(manual.locator('[data-event-store]').all_text_contents(), tabs)
        self.assertEqual(manual.locator('.guild-store-name').all_text_contents(), names)
        self.assertEqual(manual.locator('.manual-store-goods input[type=checkbox]').count(), goods.count())
        self.assertEqual(manual.get_by_role('checkbox', name='全选', exact=True).count(), 1)
        for width, cols in ((320, 1), (390, 1), (1280, 2)):
            with self.subTest(width=width):
                self.page.set_viewport_size({'width': width, 'height': 900})
                shelf = manual.locator('.manual-store-goods')
                self.assertEqual(shelf.evaluate("""grid => getComputedStyle(grid).gridTemplateColumns
                    .split(' ').filter(track => parseFloat(track) > 0).length"""), cols)
                self.assertTrue(shelf.evaluate("""grid => grid.scrollWidth <= grid.clientWidth + 1
                    && [...grid.children].every(row => {
                        const rect = selector => row.querySelector(selector)?.getBoundingClientRect();
                        const name = rect('.guild-store-name'), price = rect('.guild-store-price');
                        const stock = rect('.guild-store-stock'), count = rect('.count-box');
                        const card = row.getBoundingClientRect(), check = rect('.check-box');
                        const pick = rect('.manual-store-pick');
                        return name.right <= price.left &&
                            (!count || (stock.right <= count.left && price.bottom <= count.top &&
                              count.right <= check.left && Math.abs(stock.top + stock.bottom - count.top - count.bottom) < 1)) &&
                            Math.abs(card.top + card.bottom - check.top - check.bottom) < 1 &&
                            Math.abs(pick.left + pick.right - check.left - check.right) < 1 &&
                            !row.querySelector('.count-box .count-unit') &&
                            row.scrollWidth <= row.clientWidth + 1;
                    })"""))
        row = manual.locator(f'[data-manual-good="{ITEM}"]')
        count = row.get_by_role('spinbutton')
        self.assertEqual(count.get_attribute('inputmode'), 'numeric')
        self.assertEqual(count.input_value(), '5')
        row.get_by_role('button', name='减少', exact=False).click()
        self.assertEqual(count.input_value(), '4')
        self.assertFalse(row.get_by_role('checkbox').is_checked())
        row.locator('.guild-store-name').click()
        self.assertTrue(row.get_by_role('checkbox').is_checked())
        single = manual.locator(f'[data-manual-good="{CURRENT}_1"]')
        self.assertEqual(single.get_by_role('spinbutton').count(), 0)
        single.locator('.manual-store-pick').click()
        self.assertTrue(single.get_by_role('checkbox').is_checked())
        self.assertEqual(manual.locator('.manual-store-summary .guild-store-balances b').inner_text(), '180')
        manual.locator(f'[data-event-store="{OLD}"]').click()
        sold_out = manual.locator(f'[data-manual-good="{OLD}_2"]')
        sold_out.get_by_text('已售罄', exact=True).wait_for()
        sold_out.get_by_role('spinbutton').fill('3')
        sold_out.locator('.guild-store-name').click()
        self.assertTrue(sold_out.get_by_role('checkbox').is_checked())
        self.assertEqual(sold_out.get_by_role('spinbutton').input_value(), '3')
        self.assertEqual(manual.locator('.manual-store-summary .guild-store-balances b').inner_text(), '180')
        manual.get_by_role('button', name='批量购买', exact=True).click()
        log = self.page.locator('#log')
        log.get_by_text('[商店购买] 已购买 1 项 · 售罄跳过 2 项', exact=True).wait_for(state='attached')
        self.assertEqual(log.get_by_text('[商店购买] 购入', exact=False).count(), 1)
        self.assertEqual(self.page.locator('#messageToastRegion .message-toast').count(), 0)
        manual.locator(f'[data-event-store="{CURRENT}"]').click()
        row.get_by_text('已售罄', exact=True).wait_for()
        self.assertTrue(row.get_by_role('checkbox').is_checked())
        self.assertEqual(count.input_value(), '4')
        self.assertTrue(single.get_by_role('checkbox').is_checked())
        self.assertEqual(manual.locator('.guild-store-balances b').inner_text(), '298')
        self.assertIn('已售罄', self.root.locator(f'[data-event-good="{ITEM}"]').text_content())
        manual.locator(f'[data-event-store="{OLD}"]').click()
        self.assertTrue(sold_out.get_by_role('checkbox').is_checked())
        self.assertEqual(sold_out.get_by_role('spinbutton').input_value(), '3')
        old = next(store for store in self.states['first']['stores'] if store['id'] == OLD)
        self.assertEqual([body for path, body in self.requests if path == '/api/activity-store/buy'], [{
            'account': 'first', 'picks': [
                {'storeId': CURRENT, 'itemId': ITEM, 'count': 4, 'startMs': NOW - activity_store.DAY_MS},
                {'storeId': CURRENT, 'itemId': CURRENT + '_1', 'count': 1, 'startMs': NOW - activity_store.DAY_MS},
                {'storeId': OLD, 'itemId': OLD + '_2', 'count': 3, 'startMs': old['startMs']},
            ],
        }])
        self.assertFalse(any(path == '/api/toggles' for path, _ in self.requests))

    def test_manual_store_remembers_choices_per_account_and_event_period(self):
        manual = self.page.locator('#store-store_buy')
        row = manual.locator(f'[data-manual-good="{ITEM}"]')
        check, count = row.get_by_role('checkbox'), row.get_by_role('spinbutton')

        def reopen(email):
            self.page.wait_for_function('!frontendSettingsSavePending && !frontendSettingsSaveInFlight')
            self.page.reload()
            self.enter_app(email)
            self.page.evaluate("showSection('manual')")
            manual.locator('.store-toggle').click()
            row.wait_for()

        self.page.evaluate("showSection('manual')")
        manual.locator('.store-toggle').click()
        count.fill('2')
        row.locator('.manual-store-pick').click()
        manual.locator('.manual-store-buy').click()
        self.page.locator('#log').get_by_text('[商店购买] 已购买 1 项', exact=True).wait_for(state='attached')

        reopen('first')
        self.assertTrue(check.is_checked())
        self.assertEqual(count.input_value(), '2')
        row.locator('.manual-store-pick').click()
        reopen('first')
        self.assertFalse(check.is_checked())
        self.assertEqual(count.input_value(), '2')
        row.locator('.manual-store-pick').click()
        reopen('second')
        self.assertFalse(check.is_checked())
        self.assertEqual(count.input_value(), '5')
        next(shop for shop in self.states['first']['stores'] if shop['id'] == CURRENT)['startMs'] += 1000
        reopen('first')
        self.assertFalse(check.is_checked())
        self.assertEqual(count.input_value(), '5')
        self.assertEqual(sum(path == '/api/activity-store/buy' for path, _ in self.requests), 1)

    def test_manual_store_skips_and_request_failures_only_appear_in_run_log(self):
        self.states['first']['stores'][0]['goods'][0].update(bought=5, remaining=0, buyable=0)
        self.page.evaluate("showSection('manual')")
        manual = self.page.locator('#store-store_buy')
        manual.locator('.store-toggle').click()
        manual.locator(f'[data-manual-good="{ITEM}"] .manual-store-pick').click()
        buy = manual.get_by_role('button', name='批量购买', exact=True)
        buy.click()
        log = self.page.locator('#log')
        log.get_by_text('[商店购买] 已购买 0 项 · 售罄跳过 1 项', exact=True).wait_for(state='attached')
        self.assertEqual(log.locator('span').filter(has_text='已售罄').count(), 1)
        self.assertEqual(self.page.locator('#messageToastRegion .message-toast').count(), 0)

        self.page.route('**/api/activity-store/buy', lambda route: route.fulfill(
            status=503, json={'detail': '购买请求异常'}))
        buy.click()
        log.locator('.l-err').filter(has_text='商店购买失败：购买请求异常').wait_for(state='attached')
        self.assertEqual(self.page.locator('#messageToastRegion .message-toast').count(), 0)


if __name__ == '__main__':
    unittest.main()
