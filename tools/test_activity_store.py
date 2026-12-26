"""Offline event-shop settlement and scheduler checks; no game connections."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from backend import accounts, activity_store as shop, config, runtime_data, tasks
from backend.game_client import GameClient, GameMessage, TaskDeferred

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_793_714_000_000
CURRENT, OLD = 'ActivityH806', 'ActivityH610'
ITEM = CURRENT + '_2'


def catalog():
    stores = [dict(ID=sid, Type='SideStory', ActivityID=aid, Icon=f'Hero/{aid[6:]}/Img[Icon_Head_S_{aid[6:]}]')
              for sid, aid in [(CURRENT, 'BranchH806'), (OLD, 'BranchH610')]]
    activities = [dict(ID=aid, Name=name, RemainDay='7') for aid, name in
                  [('BranchH806', '甜蜜顾问的优雅清算'), ('BranchH610', '远离喧嚣的插曲')]]
    commodities = [dict(ID=sid + suffix, Store=sid, ActivityID=aid, LimitCount=limit,
                        PriceItemID=currency, Price=price, ItemID=item, ItemCount=amount)
                   for sid, aid, currency in [(CURRENT, 'BranchH806', 'AH806'), (OLD, 'BranchH610', 'AH610')]
                   for suffix, limit, price, item, amount in
                   [('_2', '5', '90', 'TH806', '5'), ('_1', '1', '1200', '211', '1'),
                    ('_28', '-1', '15', '1', '2500')]]
    return shop.build_catalog(stores, commodities, activities, {'TH806': '专属契约', '211': '技能道具'}, {})


def state():
    return {'Utc': NOW, 'ItemContainer': {'Items': [
        {'StaticID': 'AH806', 'Count': 478}, {'StaticID': 'AH610', 'Count': 180}]},
        'StoreRecordContainer': {'Records': []},
        'ActivityDBSettingContainer': {'SettingList': [
            {'ActivityID': 'BranchH806', 'StartTime': {'$date': NOW - shop.DAY_MS},
             'EndTime': {'$date': NOW + shop.DAY_MS}},
            {'ActivityID': 'BranchH610', 'StartTime': {'$date': NOW - 20 * shop.DAY_MS},
             'EndTime': {'$date': NOW - 6 * shop.DAY_MS}}]}}


class ReplayClient(GameClient):
    def __init__(self):
        self.aid, self.session_id = 'test-aid', 'test-session'
        self.account_state = state()
        self.calls, self.transform, self.error = [], None, None

    def call(self, route, data=None):
        self.calls.append((route, deepcopy(data)))
        if self.error:
            raise self.error
        saved, count = data['Record'], data['Count']
        definition = next(row for row in catalog()['stores'][saved['Store']]['goods']
                          if row['id'] == saved['StaticID'])
        balance = next(item['Count'] for item in self.account_state['ItemContainer']['Items']
                       if item['StaticID'] == definition['currency'])
        # The captured H806 exchange used Count=5, spent 450, retained 28,
        # received TH806 x25, and returned BuyCount=5.
        record = {**saved, '_id': {'$oid': saved['StaticID']}, 'BuyCount': saved['BuyCount'] + count}
        result = {'CommodityRecord': record,
                  'CostItems': [{'Item': {'StaticID': definition['currency'], 'Count': count * definition['price']},
                                 'NowItem': {'StaticID': definition['currency'],
                                             'Count': balance - count * definition['price']}}],
                  'Drop': {'Items': [{'Item': {'StaticID': definition['item'],
                                              'Count': count * definition['amount']}}]}}
        return self.transform(result) if self.transform else result


class StoreUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.bundled = json.loads((ROOT / 'assets/game_config.json').read_bytes())['activityStores']
        self.source = json.loads((ROOT / 'assets/ark2_skill_static.json').read_bytes())['source']
        self.legacy = deepcopy(self.bundled)
        for sid in shop.REGULAR_STORES:
            self.legacy['stores'].pop(sid)
        self.manifest = {'catalog': self.bundled['catalog'], 'buildVersion': 18,
                         'sources': {'staticdata': {'hash': self.source['staticdata_content_hash']}}}
        self.enterContext(patch.dict(os.environ, {'ARK_ASSET_ROOT': str(ROOT)}))

    def snapshot(self, data):
        return runtime_data.Snapshot('old', {'assets/game_config.json': {'activityStores': data}}, self.manifest)

    def test_event_only_cache_recovers_regular_shelves_before_rebuild(self):
        snapshot = self.snapshot(self.legacy)
        account = state()
        account['ActivityDBSettingContainer']['SettingList'].append(
            {'ActivityID': 'Version_VIPGIFT', 'IsIgnoreTime': True})
        with patch.object(runtime_data, 'snapshot', return_value=snapshot):
            self.assertEqual(shop.catalog(), self.bundled)
            self.assertIs(shop.catalog(), shop.catalog())
            visible = shop.status(account, now_ms=NOW)
        self.assertEqual({s['id'] for s in visible['stores'] if s.get('regular')}, set(shop.REGULAR_STORES))
        self.assertFalse(set(shop.REGULAR_STORES).intersection(self.legacy['stores']))
        self.assertEqual(visible['dataVersion'], 'old')

    def test_different_catalog_or_replaced_static_data_keeps_original_prices(self):
        for kind in ('catalog', 'source'):
            manifest = deepcopy(self.manifest)
            if kind == 'catalog':
                manifest['catalog'] = 'catalog_9999999'
            else:
                manifest['sources']['staticdata']['hash'] = '0' * 32
            with self.subTest(kind=kind), patch.object(runtime_data, 'snapshot', return_value=runtime_data.Snapshot(
                    kind, {'assets/game_config.json': {'activityStores': self.legacy}}, manifest)):
                self.assertIs(shop.catalog(), self.legacy)

    def test_complete_runtime_config_is_not_replaced(self):
        current = deepcopy(self.bundled)
        current['stores']['Normal']['goods'][0]['price'] += 1
        with patch.object(runtime_data, 'snapshot', return_value=self.snapshot(current)):
            self.assertIs(shop.catalog(), current)


class ActivityStoreTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.enterContext(patch.object(runtime_data, 'registry', runtime_data.Registry(self.folder.name)))
        self.enterContext(patch.object(shop, 'catalog', side_effect=catalog))
        self.enterContext(patch.object(shop.game_clock, 'now_ms', return_value=NOW))
        self.enterContext(patch.object(config, 'get_request_delay_config', return_value={'enabled': False}))
        self.client, self.runtime = ReplayClient(), {}

    def status(self, items=None, now=NOW):
        return shop.status(self.client.account_state, {'items': items or [ITEM]}, self.runtime, now_ms=now)

    def run_shop(self, items=None, on_partial=None):
        return shop.task(self.client, {'items': items or [ITEM]}, self.runtime, on_partial)

    def test_two_shops_include_previous_exchange_week_and_close_on_time(self):
        self.assertEqual([row['id'] for row in self.status()['stores']], [CURRENT, OLD])
        self.assertEqual([row['id'] for row in self.status(now=NOW + shop.DAY_MS)['stores']], [CURRENT])
        self.assertEqual(self.status(now=NOW + 8 * shop.DAY_MS)['stores'], [])
        self.run_shop([OLD + '_2'])
        self.assertEqual(self.client.calls[0][1]['Count'], 2)

    def test_catalog_and_executor_exclude_unlimited_even_when_selected(self):
        self.assertNotIn(CURRENT + '_28', [row['id'] for row in catalog()['stores'][CURRENT]['goods']])
        result = self.run_shop([CURRENT + '_28'])
        self.assertTrue(result['skipped'])
        self.assertEqual(self.client.calls, [])

    def test_same_shop_in_a_new_event_period_does_not_inherit_old_targets(self):
        params = {'items': [ITEM], 'periods': {CURRENT: NOW - shop.DAY_MS}}
        self.assertTrue(shop.status(self.client.account_state, params, now_ms=NOW)['ready'])
        self.client.account_state['ActivityDBSettingContainer']['SettingList'][0]['StartTime']['$date'] += 1000
        self.assertFalse(shop.status(self.client.account_state, params, now_ms=NOW)['ready'])

    def test_additional_activity_condition_is_respected_without_ending_exchange_week_early(self):
        data = catalog()
        data['activities']['Version_Test'] = {'IsUnlimitTime': ''}
        data['stores'][CURRENT]['goods'][0]['activities'].append('Version_Test')
        with patch.object(shop, 'catalog', return_value=data):
            self.assertFalse(self.status()['ready'])
            self.client.account_state['ActivityDBSettingContainer']['SettingList'].append(
                {'ActivityID': 'Version_Test', 'IsIgnoreTime': True})
            self.assertTrue(self.status()['ready'])

    def test_closing_during_purchase_delay_prevents_next_shop_request(self):
        self.client.account_state['ActivityDBSettingContainer']['SettingList'][1]['EndTime']['$date'] = NOW - 7 * shop.DAY_MS + 1
        with patch.object(shop.game_clock, 'now_ms', side_effect=[NOW, NOW + 2]):
            self.run_shop([ITEM, OLD + '_2'])
        self.assertEqual(len(self.client.calls), 1)

    def test_capture_batch_confirms_balance_and_count_and_never_repeats(self):
        result = self.run_shop()
        self.assertTrue(result['ok'], result)
        self.assertIn('×25', result['detail'])
        self.assertEqual(self.client.calls[0][0], 'StoreHandler.BuyCommodity')
        self.assertEqual(self.client.calls[0][1]['Count'], 5)
        self.assertEqual(self.status()['stores'][0]['wallet']['AH806'], 28)
        self.assertEqual(self.status()['stores'][0]['goods'][0]['remaining'], 0)
        self.assertEqual(self.status()['note'], '所选商品已全部买完')
        self.run_shop()
        self.assertEqual(len(self.client.calls), 1)

    def test_bond_ticket_purchase_logs_the_actual_drops(self):
        ticket_id = CURRENT + '_1'
        bond = {'DropID': '', 'DropIndex': 0,
                'Artifact': {'_id': {'$oid': 'bond-1'}, 'StaticID': 'A0030', 'Star': 4}}
        ticket = {'Item': {'StaticID': '211', 'Count': 1}}
        cases = [
            ('opened', [bond], {}, 1, False, False),
            ('duplicate instance', [bond], {'Items': [deepcopy(bond)]}, 1, False, False),
            ('ticket only', [ticket], {}, 0, True, False),
            ('incomplete drop', [{'Artifact': {'Star': 4}}], {}, 0, False, True),
        ]
        for name, drops, virtual_drop, bond_count, has_ticket, incomplete in cases:
            with self.subTest(name=name):
                client, runtime = ReplayClient(), {}
                client.account_state['ItemContainer']['Items'][0]['Count'] = 1200
                client.transform = lambda result: {**result, 'Drop': {'Items': drops}, 'VirtualDrop': virtual_drop}
                picks = [{'storeId': CURRENT, 'itemId': ticket_id, 'count': 1, 'startMs': NOW - shop.DAY_MS}]
                result = shop.buy_batch(client, picks, params={}, runtime=runtime)
                self.assertEqual(result['purchased'], [0], result)
                self.assertNotIn(ticket_id, runtime['waitingForLogin'])
                line, = result['lines']
                self.assertEqual(line.count('4★ 羁绊·压抑的愉悦'), bond_count)
                self.assertEqual('4★羁绊券' in line, has_ticket)
                self.assertEqual('掉落明细未能完整解析' in line, incomplete)

    def test_manual_purchase_uses_exact_count_and_shares_stock_with_automatic_purchase(self):
        start = self.status()['stores'][0]['startMs']
        for quantity, period in ((2, start - 1000), (6, start), (0, start), (True, start)):
            rejected = shop.buy_one(self.client, CURRENT, ITEM, quantity, period, params={}, runtime=self.runtime)
            self.assertFalse(rejected['ok'])
        self.assertEqual(self.client.calls, [])
        result = shop.buy_one(self.client, CURRENT, ITEM, 2, start, params={}, runtime=self.runtime)
        self.assertTrue(result['ok'], result)
        self.assertEqual(self.client.calls[0][1]['Count'], 2)
        self.assertEqual(self.status()['stores'][0]['goods'][0]['remaining'], 3)
        self.assertEqual(self.status()['stores'][0]['wallet']['AH806'], 298)
        self.assertTrue(self.run_shop()['ok'])
        self.assertEqual([request['Count'] for _, request in self.client.calls], [2, 3])

    def test_unconfirmed_manual_purchase_pauses_manual_and_automatic_purchases(self):
        start = self.status()['stores'][0]['startMs']
        self.client.error = TimeoutError('timeout')
        result = shop.buy_one(self.client, CURRENT, ITEM, 2, start, params={}, runtime=self.runtime)
        self.assertFalse(result['ok'])
        self.assertTrue(self.status()['stores'][0]['goods'][0]['waiting'])
        self.assertFalse(shop.buy_one(self.client, CURRENT, ITEM, 2, start, params={}, runtime=self.runtime)['ok'])
        self.assertTrue(self.run_shop()['skipped'])
        self.assertEqual(len(self.client.calls), 1)

    def test_manual_batch_caps_remaining_stock_and_skips_sold_out_products(self):
        open_stores = self.status()['stores']
        records = self.client.account_state['StoreRecordContainer']['Records']
        for store_id, item_id, bought in ((CURRENT, ITEM, 3), (CURRENT, CURRENT + '_1', 1)):
            record = tasks._synth_record(item_id, store_id)
            records.append({**record, '_id': {'$oid': item_id}, 'BuyCount': bought})
        picks = [
            {'storeId': CURRENT, 'itemId': CURRENT + '_1', 'count': 1, 'startMs': open_stores[0]['startMs']},
            {'storeId': CURRENT, 'itemId': ITEM, 'count': 5, 'startMs': open_stores[0]['startMs']},
            {'storeId': OLD, 'itemId': OLD + '_2', 'count': 2, 'startMs': open_stores[1]['startMs']},
        ]
        result = shop.buy_batch(self.client, picks, params={}, runtime=self.runtime)
        self.assertEqual(result['purchased'], [1, 2])
        self.assertIn('售罄跳过 1 项', result['detail'])
        self.assertEqual([(request['Record']['StaticID'], request['Count']) for _, request in self.client.calls],
                         [(ITEM, 2), (OLD + '_2', 2)])

    def test_insufficient_balance_waits_without_request_then_inventory_increase_resumes(self):
        self.client.account_state['ItemContainer']['Items'][0]['Count'] = 80
        self.assertEqual(self.status()['note'], '活动道具不足')
        self.run_shop()
        self.run_shop()
        self.assertEqual(self.client.calls, [])
        self.client._apply_now_items({'Drop': {'Items': [{'NowItem': {'StaticID': 'AH806', 'Count': 180}}]}})
        self.run_shop()
        self.assertEqual(self.client.calls[0][1]['Count'], 2)
        self.assertFalse(self.status()['ready'])
        self.assertEqual(self.status()['note'], '活动道具不足')

    def test_timeout_pauses_shared_currency_but_other_shop_continues(self):
        def transform(result):
            if result['CommodityRecord']['Store'] == CURRENT:
                raise TimeoutError('timeout')
            return result
        self.client.transform = transform
        result = self.run_shop([ITEM, CURRENT + '_1', OLD + '_2'])
        self.assertIn('等待登录同步刷新', result['detail'])
        self.assertEqual(len(self.client.calls), 2)
        self.run_shop([ITEM, CURRENT + '_1', OLD + '_2'])
        self.assertEqual(len(self.client.calls), 2)

    def test_missing_cost_holds_currency_and_missing_record_pauses_only_product(self):
        for field in ['CostItems', 'CommodityRecord']:
            with self.subTest(field=field):
                self.client, self.runtime = ReplayClient(), {}
                def transform(result):
                    result.pop(field)
                    return result
                self.client.transform = transform
                self.run_shop()
                self.assertFalse(self.status()['ready'])
                self.assertIn(ITEM, self.runtime['waitingForLogin'])
                self.run_shop()
                self.assertEqual(len(self.client.calls), 1)
                self.assertEqual(self.runtime['waitingForLogin'][ITEM]['hold'], field == 'CostItems')

    def test_record_without_id_does_not_allow_purchase_loop(self):
        def transform(result):
            result['CommodityRecord'].pop('_id')
            return result
        self.client.transform = transform
        self.run_shop()
        self.assertFalse(self.status()['ready'])
        self.assertEqual(len(self.client.calls), 1)

    def test_partial_logs_emit_success_and_failure_once_each(self):
        emitted = []
        def transform(result):
            if result['CommodityRecord']['Store'] == OLD:
                raise TimeoutError('timeout')
            return result
        self.client.transform = transform
        result = self.run_shop([ITEM, OLD + '_2'], emitted.append)
        self.assertEqual([row['ok'] for row in emitted], [True, False])
        self.assertTrue(result['liveLogged'])
        self.assertTrue(result['retryManaged'])

    def test_item_not_enough_waits_for_higher_balance_instead_of_five_minute_retry(self):
        self.client.error = GameMessage('Item not enough')
        self.run_shop()
        self.assertEqual(self.status()['note'], '活动道具不足')
        self.assertNotIn('retryAtMs', self.runtime)
        self.client.error = None
        self.run_shop()
        self.assertEqual(len(self.client.calls), 1)
        self.client._apply_now_items({'Drop': {'Items': [{'NowItem': {'StaticID': 'AH806', 'Count': 500}}]}})
        self.run_shop()
        self.assertEqual(len(self.client.calls), 2)

    def test_stopping_after_first_request_prevents_second_purchase(self):
        self.client.activity_store_enabled = lambda: not self.client.calls
        with self.assertRaises(TaskDeferred):
            self.run_shop([ITEM, OLD + '_2'])
        self.assertEqual(len(self.client.calls), 1)
        self.assertNotIn(ITEM, self.runtime['waitingForLogin'])

    def test_unknown_balance_or_missing_record_container_never_authorizes_purchase(self):
        self.client.account_state.pop('ItemContainer')
        self.assertFalse(self.status()['ready'])
        self.assertEqual(self.status()['note'], '等待登录同步刷新')
        self.client.account_state = state()
        self.client.account_state.pop('StoreRecordContainer')
        self.run_shop()
        self.assertEqual(self.client.calls, [])

    def test_inventory_wakes_only_interested_enabled_account_and_due_gates_use_status(self):
        acc = object.__new__(accounts.Account)
        acc.client = self.client
        acc.toggles, acc.params = {'activity_store': True}, {'activity_store': {'items': [ITEM]}}
        acc.task_runtime, acc._wake = {}, threading.Event()
        acc.guild_runtime = {}
        acc._on_inventory_increase({'1'})
        self.assertFalse(acc._wake.is_set())
        acc._on_inventory_increase({'AH806'})
        self.assertTrue(acc._wake.is_set())
        acc._enabled_ids = lambda: ['activity_store']
        acc.automation_wait_reason = lambda: None
        acc.next_claims = lambda now: {'activity_store': self.status()}
        self.assertEqual(acc._due_ids(), ['activity_store'])
        self.client.account_state['ItemContainer']['Items'][0]['Count'] = 0
        self.assertEqual(acc._due_ids(), [])

    def test_server_clock_deadline_is_converted_to_local_scheduler_time(self):
        result = tasks.next_claim_times(self.client.account_state, {}, now_ms=NOW, local_now_ms=NOW + 60_000)
        self.assertEqual(result['activity_store']['nextMs'], NOW + shop.DAY_MS + 60_000)

    def test_oath_tickets_use_separate_balances_and_reset_monthly(self):
        from datetime import datetime, timezone
        month_start = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
        data = json.loads((ROOT / 'assets/game_config.json').read_text(encoding='utf8'))['activityStores']
        st = self.client.account_state
        recruit, mystery = 'OathCertificate14', 'OathCertificate13'
        st['ItemContainer']['Items'] += [{'StaticID': '22', 'Count': 20}, {'StaticID': '21', 'Count': 1}]
        st['ActivityDBSettingContainer']['SettingList'].append({'ActivityID': 'Version_OCshopTicket', 'IsIgnoreTime': True})
        record = tasks._synth_record(recruit, 'OathCertificate')
        record.update(BuyCount=5, LastBuyTime={'$date': month_start - 1000})
        st['StoreRecordContainer']['Records'].append(record)
        def goods(now):
            result = shop.status(st, {'items': [recruit, mystery]}, now_ms=now)
            return {row['id']: row for store in result['stores'] if store['id'] == 'OathCertificate' for row in store['goods']}
        with patch.object(shop, 'catalog', return_value=data):
            self.assertEqual(goods(month_start - 1)[recruit]['remaining'], 0)
            rows = goods(month_start)
            self.assertEqual((rows[recruit]['remaining'], rows[recruit]['buyable'], rows[mystery]['buyable']), (5, 1, 0))
            st['ItemContainer']['Items'][-1]['Count'] = 2
            self.assertEqual(goods(month_start)[mystery]['buyable'], 1)
            for key, price, limit in [('OathCertificate4', 8, 1), ('OathCertificate11', 12, 2)]:
                row = rows[key]
                self.assertEqual((row['reset'], row['currency'], row['price'], row['limit'], row['buyable']), ('Week', '22', price, limit, 1))

    def test_vip_resource_pack_needs_stage_clear_and_gold(self):
        data = json.loads((ROOT / 'assets/game_config.json').read_text(encoding='utf8'))['activityStores']
        st = self.client.account_state
        st['ActivityDBSettingContainer']['SettingList'] += [
            {'ActivityID': aid, 'IsIgnoreTime': True} for aid in ('Version_VIPGIFT', 'VIPGIFT_VIP0')]
        st['ItemContainer']['Items'].append({'StaticID': '1', 'Count': 9999})
        with patch.object(shop, 'catalog', return_value=data):
            def pack():
                result = shop.status(st, {'items': ['VIPGIFT_VIP0']}, now_ms=NOW)
                return next(row for store in result['stores'] for row in store['goods'] if row['id'] == 'VIPGIFT_VIP0')
            self.assertEqual(pack()['requirement'], '需通关 1-3-6')
            st['SceneDataContainer'] = {'Scenes': [{'StaticID': '1_3_6', 'PassCount': 1}]}
            self.assertEqual(pack()['buyable'], 0)
            st['ItemContainer']['Items'][-1]['Count'] = 10000
            row = pack()
            self.assertEqual((row['buyable'], row['limit'], row['reset']), (1, 1, 'Month'))

    def test_periodic_shop_crosses_week_and_only_spends_available_balance(self):
        from datetime import datetime, timezone
        monday = int(datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp() * 1000)
        sid, store = 'MedalHonor2', 'MedalHonor'
        data = json.loads((ROOT / 'assets/game_config.json').read_text(encoding='utf8'))['activityStores']
        st = self.client.account_state
        st['ItemContainer']['Items'].append({'StaticID': '26', 'Count': 30})
        previous = tasks._synth_record(sid, store)
        previous.update(_id={'$oid': 'm'}, BuyCount=3, LastBuyTime={'$date': monday-10000},
                        LastResetTime={'$date': monday-10000})
        st['StoreRecordContainer']['Records'].append(previous)
        weekly = {**previous, 'StaticID': 'MedalHonor1', '_id': {'$oid': 'w'}, 'BuyCount': 1}
        st['StoreRecordContainer']['Records'].append(weekly)
        params = {'items': [sid, 'MedalHonor1']}
        def settle(route, payload):
            self.assertEqual((payload['Record']['StaticID'], payload['Count'], payload['Record']['BuyCount']),
                             (sid, 1, 0))
            return {'CommodityRecord': {**previous, 'BuyCount': 1, 'LastResetTime': {'$date': monday},
                                        'LastBuyTime': {'$date': monday}},
                    'CostItems': [{'NowItem': {'StaticID': '26', 'Count': 0}}]}
        with patch.object(shop, 'catalog', return_value=data), patch.object(shop.game_clock, 'now_ms', return_value=monday+5000):
            self.assertFalse(shop.status(st, params, now_ms=monday-1)['ready'])
            status = shop.status(st, params, now_ms=monday+5000)
            rows = next(s['goods'] for s in status['stores'] if s['id'] == store)
            self.assertEqual([(r['remaining'], r['buyable']) for r in rows], [(1, 0), (3, 1)])
            with patch.object(self.client, 'call', side_effect=settle) as request:
                result = shop.task(self.client, params, {})
                self.assertTrue(result['ok'], result)
                request.assert_called_once()
            tuesday = shop.status(st, params, now_ms=monday+shop.DAY_MS+5000)
            rows = next(s['goods'] for s in tuesday['stores'] if s['id'] == store)
            self.assertEqual([r['remaining'] for r in rows], [1, 3])
            self.assertIn('26', tuesday['watchCurrencies'])


if __name__ == '__main__':
    unittest.main()
