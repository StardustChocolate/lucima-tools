"""Free batches must never spill into paid draws or retry ambiguous outcomes."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from backend import config, gacha, runtime_data, tasks
from backend.game_client import GameClient, GameMessage, TaskDeferred


NOW = 1_794_471_000_000


class FreeClient(GameClient):
    def __init__(self, used=0, *, bonus=True):
        self.aid, self.session_id = 'test-aid', 'test-session'
        self.account_state = {
            'StoreRecordContainer': {'Records': [{
                '_id': {'$oid': 'normal-record'}, 'StaticID': 'NormalSummon', 'Store': 'Summon',
                'FreeBuyCount': used, 'BuyCount': 0, 'GuaranteedCount': 50}]},
            'StatusContainer': {'List': ([{'StaticID': 'SummonActivity',
                                         'EndTime': {'$date': NOW + 3_600_000}}] if bonus else [])},
        }
        self.calls, self.transform, self.error = [], None, None

    def call(self, route, data=None):
        self.calls.append((route, deepcopy(data)))
        if self.error:
            raise self.error
        record, count = deepcopy(data['Record']), data['Count']
        record.update(FreeBuyCount=record['FreeBuyCount'] + count,
                      GuaranteedCount=record['GuaranteedCount'] + count)
        response = {'CommodityRecord': record, 'Drop': {'Items': [
            {'RoleData': {'_id': {'$oid': f"role-{record['FreeBuyCount']}-{i}"},
                          'StaticID': 'H081', 'Star': 3}} for i in range(count)]}}
        if self.transform:
            response = self.transform(response)
        self._apply_commodity_record(response)
        return response


class FreeSummonTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(runtime_data, 'registry', runtime_data.Registry(folder.name)))
        data = json.loads((Path(__file__).resolve().parents[1] / 'assets/game_config.json').read_bytes())['gacha']
        self.catalog = deepcopy(data)
        self.enterContext(patch.object(gacha, 'catalog', return_value=self.catalog))
        self.now = NOW
        self.enterContext(patch.object(tasks.game_clock, 'now_ms', side_effect=lambda _: self.now))
        self.enterContext(patch.object(config, 'get_request_delay_config', return_value={'enabled': False}))
        self.client = FreeClient()
        self.runtime = {}

    def run_free(self):
        return tasks.task_free_summon(self.client, runtime=self.runtime)

    def status(self):
        return tasks.next_claim_times(self.client.account_state, runtime={'free_summon': self.runtime},
                                      now_ms=self.now)['free_summon']

    def test_anniversary_ten_draws_use_one_request_and_cannot_repeat(self):
        self.assertEqual(self.status()['remaining'], 10)
        result = self.run_free()
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 10)
        self.assertEqual([data['Count'] for _, data in self.client.calls], [10])
        self.assertEqual(self.client.calls[0][1]['SelcetCostItemID'], '')
        self.assertIn('保底计数 60', result['detail'])
        self.assertFalse(self.status()['ready'])
        self.assertTrue(self.run_free()['skipped'])
        self.assertEqual(len(self.client.calls), 1)

    def test_account_records_confirmed_free_batch_including_repeated_and_virtual_drops(self):
        from backend import accounts, summon_history

        folder = self.enterContext(tempfile.TemporaryDirectory())
        store = summon_history.HistoryStore(folder)
        self.enterContext(patch.object(accounts.summon_history, 'store', store))
        with patch.object(config, 'load_accounts', return_value={}):
            acc = accounts.Account('draws@example.test', self.client, None)

        def mixed(response):
            response['CommodityRecord']['LastBuyTime'] = {'$date': NOW}
            items = response['Drop']['Items']
            last = items.pop()['RoleData']
            response['VirtualDrop'] = {'Items': [{'Artifact': {'_id': last['_id'], 'StaticID': 'A0002'}}]}
            return response

        self.client.transform = mixed
        self.assertEqual(self.run_free()['count'], 10)
        self.assertTrue(self.run_free()['skipped'])
        _, rows, _ = store.read(summon_history.account_key(acc))
        self.assertEqual([row['sid'] for row in rows], ['H081'] * 9 + ['A0002'])
        self.assertEqual(len(self.client.calls), 1)

    def test_one_used_means_nine_draw_batch_and_ui_agrees(self):
        self.client = FreeClient(used=1)
        self.assertIn('1/10', self.status()['note'])
        pool = next(p for p in gacha.options(self.client.account_state, now=self.now / 1000)
                    if p['id'] == 'NormalSummon')
        self.assertEqual((pool['freeCount'], pool['freeRemaining']), (10, 9))
        self.assertEqual(self.run_free()['count'], 9)
        self.assertEqual(self.client.calls[0][1]['Count'], 9)

    def test_batch_logs_artifact_stars_without_response_star_fields(self):
        def mixed(response):
            response['Drop']['Items'][:4] = [
                {'Artifact': {'StaticID': sid}} for sid in ('A0048', 'Carnival006', 'A0001', 'UnknownArtifact')]
            return response
        self.client.transform = mixed
        result = self.run_free()
        self.assertTrue(result['ok'])
        for text in ('3★ 羁绊·', '4★ 羁绊·', '5★ 羁绊·', '3★ 团员·', '羁绊·UnknownArtifact'):
            self.assertIn(text, result['detail'])
        self.assertNotIn('1★', result['detail'])
        self.assertEqual([data['Count'] for _, data in self.client.calls], [10])
        self.assertTrue(self.run_free()['skipped'])

    def test_ordinary_day_has_only_one_free_draw(self):
        self.client = FreeClient(bonus=False)
        self.assertEqual(self.run_free()['count'], 1)
        self.assertEqual([data['Count'] for _, data in self.client.calls], [1])

    def test_more_than_ten_uses_fresh_records_for_each_batch(self):
        self.client.account_state['StatusContainer']['List'].append(
            {'StaticID': 'TIME18', 'EndTime': {'$date': NOW + 3_600_000}})
        self.assertEqual(self.run_free()['count'], 19)
        self.assertEqual([(data['Count'], data['Record']['FreeBuyCount']) for _, data in self.client.calls],
                         [(10, 0), (9, 10)])

    def test_expired_and_nearly_expired_bonus_never_fund_a_batch(self):
        status = self.client.account_state['StatusContainer']['List'][0]
        for end in (NOW - 1, NOW, NOW + 5_000):
            with self.subTest(end=end):
                status['EndTime'] = {'$date': end}
                self.assertEqual(self.status()['remaining'], 1)
        self.client = FreeClient(used=1)
        self.client.account_state['StatusContainer']['List'][0]['EndTime'] = {'$date': NOW}
        self.assertTrue(self.run_free()['skipped'])
        self.assertEqual(self.client.calls, [])

    def test_expiry_between_batches_stops_without_paid_followup(self):
        self.client.account_state['StatusContainer']['List'].append(
            {'StaticID': 'TIME18', 'EndTime': {'$date': NOW + 3_600_000}})
        def expire(response):
            self.now += 4_000_000
            return response
        self.client.transform = expire
        self.assertEqual(self.run_free()['count'], 10)
        self.assertEqual(len(self.client.calls), 1)

    def test_bonus_is_checked_again_after_request_delay(self):
        self.client.account_state['StatusContainer']['List'].append(
            {'StaticID': 'TIME18', 'EndTime': {'$date': NOW + 3_600_000}})
        def elapse(seconds):
            self.now += 4_000_000
        with patch.object(config, 'get_request_delay_config',
                          return_value={'enabled': True, 'ms': 5_000, 'jitter': 0}), \
                patch.object(tasks.time, 'sleep', side_effect=elapse):
            self.assertEqual(self.run_free()['count'], 10)
        self.assertEqual(len(self.client.calls), 1)

    def test_virtual_artifacts_are_counted_and_logged(self):
        def virtual(response):
            response['VirtualDrop'] = response.pop('Drop')
            first = response['VirtualDrop']['Items'][0]
            first['Artifact'] = first.pop('RoleData')
            first['Artifact']['StaticID'] = 'A0002'
            return response
        self.client.transform = virtual
        result = self.run_free()
        self.assertTrue(result['ok'])
        self.assertIn('羁绊', result['detail'])

    def test_bad_response_blocks_until_new_login_even_if_toggle_is_retried(self):
        def unchanged(response):
            response['CommodityRecord']['FreeBuyCount'] = 0
            return response
        self.client.transform = unchanged
        self.assertFalse(self.run_free()['ok'])
        self.assertEqual(self.status()['waiting'], '等待登录同步刷新')
        self.assertTrue(self.run_free()['skipped'])
        self.assertEqual(len(self.client.calls), 1)
        self.client.account_state = deepcopy(self.client.account_state)
        self.client.transform = None
        self.assertTrue(self.run_free()['ok'])
        self.assertEqual(len(self.client.calls), 2)

    def test_missing_results_record_identity_or_unexpected_cost_pauses(self):
        def remove_identity(response):
            response['CommodityRecord'].pop('_id')
            return response
        def fewer_drops(response):
            response['Drop']['Items'].pop()
            return response
        def charged(response):
            response['CostItems'] = [{'Item': {'StaticID': '5', 'Count': 5}}]
            return response
        for transform in (remove_identity, fewer_drops, charged):
            with self.subTest(transform=transform.__name__):
                self.client, self.runtime = FreeClient(), {}
                self.client.transform = transform
                self.assertFalse(self.run_free()['ok'])
                self.assertIn('等待登录同步刷新', self.status()['blocked'])
                self.run_free()
                self.assertEqual(len(self.client.calls), 1)

    def test_second_batch_disconnect_is_shown_after_the_first_drop(self):
        self.client.account_state['StatusContainer']['List'].append(
            {'StaticID': 'TIME18', 'EndTime': {'$date': NOW + 3_600_000}})

        def disconnect_next(response):
            self.client.error = httpx.ReadError('connection reset')
            return response

        self.client.transform = disconnect_next
        result = self.run_free()
        self.assertIn('获得', result['lines'][0])
        self.assertEqual(result['lines'][1], '免费招募结果未确认，网络连接异常：connection reset，等待登录同步刷新')
        self.assertTrue(self.run_free()['skipped'])
        self.assertEqual(len(self.client.calls), 2)

    def test_timeout_is_not_retried_but_explicit_refusal_can_retry(self):
        self.client.error = TimeoutError('no response')
        self.assertTrue(self.run_free()['retryManaged'])
        self.assertTrue(self.run_free()['skipped'])
        self.assertEqual(len(self.client.calls), 1)
        self.client, self.runtime = FreeClient(), {}
        self.client.error = GameMessage('Error_ServerBusy')
        self.assertFalse(self.run_free()['ok'])
        self.assertTrue(self.status()['ready'])

    def test_pre_request_deferral_does_not_mark_result_uncertain(self):
        self.client.error = TaskDeferred('waiting')
        with self.assertRaises(TaskDeferred):
            self.run_free()
        self.assertTrue(self.status()['ready'])

    def test_missing_or_invalid_quota_never_sends_a_request(self):
        cases = [lambda: self.catalog.pop('freeBonuses'),
                 lambda: self.client.account_state['StoreRecordContainer']['Records'][0].pop('FreeBuyCount'),
                 lambda: self.client.account_state['StatusContainer']['List'][0].pop('EndTime')]
        for mutate in cases:
            with self.subTest(case=mutate):
                saved = deepcopy(self.catalog)
                self.client, self.runtime = FreeClient(), {}
                mutate()
                self.assertFalse(self.run_free()['ok'])
                self.assertFalse(self.status()['ready'])
                self.assertEqual(self.client.calls, [])
                self.catalog.clear()
                self.catalog.update(saved)

    def test_scheduler_waits_for_login_instead_of_creating_a_five_minute_retry(self):
        from backend import accounts
        with patch.object(config, 'load_accounts', return_value={}), \
                patch.object(accounts.time, 'time', side_effect=lambda: self.now / 1000):
            account = accounts.Account('free@example.test', self.client, None)
            self.addCleanup(account.stop_scheduler)
            account._state_refresh_at = (NOW + 86_400_000) / 1000
            account.toggles = {'free_summon': True}
            self.client.error = TimeoutError('response lost')
            result = account.run_due()[0]
            self.assertFalse(result['ok'])
            self.assertNotIn('retryAtMs', account.task_runtime['free_summon'])
            self.assertEqual(account.next_claims()['free_summon']['waiting'], '等待登录同步刷新')
            self.assertEqual(account.run_due(), [])
            self.assertEqual(len(self.client.calls), 1)

    def test_compiler_keeps_bonus_rules_and_rejects_invalid_counts(self):
        statuses = [{'ID': 'event', 'Type': 'SummonTimes', 'ConditionValue': 'NormalSummon', 'Value': '9'},
                    {'ID': 'other', 'Type': 'Gold', 'Value': '100'}]
        self.assertEqual(gacha.build_free_bonuses(statuses), {'event': {'pool': 'NormalSummon', 'count': 9}})
        for value in ('-1', '9.5', ''):
            statuses[0]['Value'] = value
            with self.assertRaises(ValueError):
                gacha.build_free_bonuses(statuses)


if __name__ == '__main__':
    unittest.main()
