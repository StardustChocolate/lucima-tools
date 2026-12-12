"""Replay redacted anniversary claims without game requests or credentials."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import accounts, anniversary, config, runtime_data, tasks
from backend.game_client import GameClient, GameMessage, TaskDeferred

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/anniversary.json').read_text(encoding='utf-8'))
NOW = int(FIXTURE['state']['Utc']) * 1000


class ReplayClient(GameClient):
    def __init__(self):
        self.aid, self.session_id = 'test-aid', 'test-session'
        self.account_state = deepcopy(FIXTURE['state'])
        self.calls, self.responses = [], deepcopy(FIXTURE['responses'])

    def call(self, route, data=None):
        self.calls.append((route, deepcopy(data)))
        sid = data['RewardQuestInfos'][0]['ID']
        result = self.responses[sid]
        if isinstance(result, Exception):
            raise result
        result = deepcopy(result)
        self._apply_now_items(result)
        self._apply_quest_updates(result)
        return result


class AnniversaryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(runtime_data, 'registry', runtime_data.Registry(folder.name)))
        self.enterContext(patch.object(anniversary, 'catalog', return_value=deepcopy(FIXTURE['catalog']['activities'])))
        self.enterContext(patch.object(anniversary.game_clock, 'now_ms', return_value=NOW))
        self.enterContext(patch.object(config, 'get_request_delay_config', return_value={'enabled': False}))
        self.client, self.runtime = ReplayClient(), {}

    def run_claims(self, on_partial=None):
        return anniversary.task(self.client, runtime=self.runtime, on_partial=on_partial)

    def status(self):
        return anniversary.status(self.client.account_state, runtime=self.runtime, now_ms=NOW)

    def quest(self, sid):
        return next(q for q in self.client.account_state['QuestContainer']['Quests'] if q['StaticID'] == sid)

    def apply_equipment_progress(self):
        for update in FIXTURE['progressUpdates']:
            self.client._apply_quest_updates(update)

    def test_official_catalog_has_five_daily_quests_and_fourteen_zero_based_tiers(self):
        source = FIXTURE['source']
        catalog = anniversary.build_catalog(source['quests'], source['activities'], source['drops'],
                                             source['names'], source['loc'], 'catalog_116310')
        self.assertEqual(catalog, FIXTURE['catalog'])
        event = catalog['activities']['Carnival03']
        self.assertEqual(len(event['quests']), 5)
        self.assertEqual([t['index'] for t in event['tiers']], list(range(14)))
        self.assertEqual([t['target'] for t in event['tiers']], list(range(5, 71, 5)))
        self.assertEqual(event['pointItem'], 'Carnival03')
        self.assertEqual(event['quests'][0]['rewards'], [
            {'item': '3', 'name': source['names']['3'], 'count': 50},
            {'item': 'Carnival03', 'name': source['names']['Carnival03'], 'count': 1}])

    def test_replays_five_daily_claims_then_newly_unlocked_tier_without_repeats(self):
        self.apply_equipment_progress()
        self.assertTrue(self.run_claims()['ok'])
        self.assertEqual([data['RewardQuestInfos'][0] for _, data in self.client.calls],
                         [{'ID': sid, 'Index': 0} for sid in FIXTURE['responses']])
        self.assertEqual(self.quest('Carnival3')['ReceivedList'], [0])
        event = self.status()['activities'][0]
        self.assertEqual(event['points'], 5)
        self.assertTrue(event['tiers'][0]['claimed'])
        self.assertFalse(self.status()['ready'])
        self.assertTrue(self.run_claims()['skipped'])
        self.assertEqual(len(self.client.calls), 6)

    def test_only_completed_daily_quests_are_claimed(self):
        for row in self.client.account_state['QuestContainer']['Quests']:
            if row['StaticID'] != 'CarnivalOnline3':
                row.update(IsFinish=False, Count=0)
        result = self.run_claims()
        self.assertTrue(result['ok'])
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(self.quest('Carnival3')['Count'], 1)

    def test_received_list_authorizes_each_reached_tier_even_when_isfinish_is_false(self):
        for q in self.client.account_state['QuestContainer']['Quests']:
            q['IsRewarded'] = True
        q = self.quest('Carnival3')
        q.update(Count=15, ReceivedList=[0], IsRewarded=False, IsFinish=False)
        calls = []
        def claim(route, data):
            index = data['RewardQuestInfos'][0]['Index']
            calls.append(index)
            updated = deepcopy(q)
            updated['ReceivedList'].append(index)
            response = {'Results': [{'Quests': [updated]}]}
            self.client._apply_quest_updates(response)
            return response
        self.client.call = claim
        self.assertTrue(self.run_claims()['ok'])
        self.assertEqual(calls, [1, 2])
        self.assertEqual(self.quest('Carnival3')['ReceivedList'], [0, 1, 2])

    def test_missing_or_invalid_total_record_never_guesses_a_claim(self):
        for field, value in [('Count', None), ('Count', -1), ('ReceivedList', None),
                             ('ReceivedList', [False]), ('ReceivedList', [14])]:
            with self.subTest(field=field, value=value):
                self.client = ReplayClient()
                for q in self.client.account_state['QuestContainer']['Quests']:
                    q['IsRewarded'] = True
                self.quest('Carnival3').update(Count=70, ReceivedList=[])
                self.quest('Carnival3')[field] = value
                event = self.status()['activities'][0]
                self.assertIsNone(event['points'])
                self.assertFalse(any(t['ready'] for t in event['tiers']))
                self.assertTrue(self.run_claims()['skipped'])
                self.assertEqual(self.client.calls, [])

    def test_claim_timeout_waits_for_login_without_periodic_retries(self):
        self.client.responses['CarnivalOnline3'] = TimeoutError('response lost')
        result = self.run_claims()
        self.assertFalse(result['ok'])
        self.assertTrue(result['retryManaged'])
        self.assertEqual(self.status()['note'], '等待登录同步刷新')
        self.assertFalse(self.status()['ready'])
        self.assertTrue(self.run_claims()['skipped'])
        self.assertEqual(len(self.client.calls), 1)
        self.runtime.clear()
        self.client.responses['CarnivalOnline3'] = deepcopy(FIXTURE['responses']['CarnivalOnline3'])
        self.assertTrue(self.run_claims()['ok'])

    def test_daily_and_tier_confirmations_are_distinct(self):
        self.client.responses['CarnivalOnline3'] = {'Results': [{'Quests': [{'StaticID': 'CarnivalOnline3', 'ReceivedList': [0]}]}]}
        self.assertFalse(self.run_claims()['ok'])
        self.assertFalse(self.status()['ready'])
        self.assertEqual(len(self.client.calls), 1)
        self.runtime.clear()
        for q in self.client.account_state['QuestContainer']['Quests']:
            q['IsRewarded'] = True
        self.quest('Carnival3').update(Count=5, IsFinish=True, IsRewarded=False)
        self.client.responses['Carnival3'] = {'Results': [{'Quests': [{'StaticID': 'Carnival3', 'IsRewarded': True}]}]}
        self.assertFalse(self.run_claims()['ok'])
        self.assertEqual(self.status()['note'], '等待登录同步刷新')

    def test_guard_and_explicit_rejection_allow_later_retry(self):
        self.client.responses['CarnivalOnline3'] = TaskDeferred('daily login pending')
        with self.assertRaises(TaskDeferred):
            self.run_claims()
        self.assertTrue(self.status()['ready'])
        self.client.responses['CarnivalOnline3'] = GameMessage('not ready')
        self.assertFalse(self.run_claims()['ok'])
        self.assertTrue(self.status()['ready'])

    def test_scheduler_does_not_schedule_a_five_minute_retry_for_an_unknown_claim(self):
        self.enterContext(patch.object(config, 'load_accounts', return_value={}))
        account = accounts.Account('anniversary-test', self.client, None)
        self.addCleanup(account._stop.set)
        account.toggles = {'anniversary': True}
        self.client.responses['CarnivalOnline3'] = TimeoutError('response lost')
        with patch.object(account, 'daily_state_current', return_value=True):
            self.assertFalse(account.run_due()[0]['ok'])
            self.assertNotIn('retryAtMs', account.task_runtime['anniversary'])
            self.assertNotIn('anniversary', account._due_ids())
            self.assertEqual(account.run_due(), [])
        self.assertEqual(len(self.client.calls), 1)
        account.reset_task_runtime()
        self.assertNotIn('anniversary', account.task_runtime)

    def test_options_endpoint_reads_cached_progress_without_sending_game_requests(self):
        from backend import appcore, server
        from types import SimpleNamespace
        account = SimpleNamespace(client=self.client, task_runtime={})
        with patch.object(appcore, '_require', return_value=account):
            state = server._route_api('GET', '/api/anniversary/options', {}, {'account': 'test'})
        self.assertEqual(len(state['activities'][0]['quests']), 5)
        self.assertIn('localNowMs', state)
        self.assertEqual(self.client.calls, [])

    def test_switch_off_after_one_claim_stops_next_request(self):
        enabled = True
        self.client.anniversary_enabled = lambda: enabled
        def stop(_):
            nonlocal enabled
            enabled = False
        with self.assertRaises(TaskDeferred):
            self.run_claims(on_partial=stop)
        self.assertEqual(len(self.client.calls), 1)

    def test_expired_activity_is_hidden_and_future_activity_is_scheduled(self):
        setting = self.client.account_state['ActivityDBSettingContainer']['SettingList'][0]
        setting['EndTime']['$date'] = NOW + 4_999
        self.assertTrue(self.run_claims()['skipped'])
        self.assertEqual(self.client.calls, [])
        setting['StartTime']['$date'] = NOW + 3_600_000
        setting['EndTime']['$date'] = NOW + 7_200_000
        self.assertEqual(self.status()['nextMs'], NOW + 3_600_000)

    def test_scheduler_wakes_on_quest_updates_and_requires_daily_login(self):
        self.enterContext(patch.object(config, 'load_accounts', return_value={}))
        account = accounts.Account('anniversary-test', self.client, None)
        self.addCleanup(account._stop.set)
        account.toggles = {'anniversary': True}
        with patch.object(account, 'daily_state_current', return_value=True):
            self.assertIn('anniversary', account._due_ids())
        account._wake.clear()
        self.apply_equipment_progress()
        self.assertTrue(account._wake.is_set())
        with patch.object(account, 'daily_state_current', return_value=False):
            self.assertNotIn('anniversary', account._due_ids())
            self.assertEqual(account.run_toggles(['anniversary'], 'test'), [])
        self.assertEqual(self.client.calls, [])

    def test_streams_rewards_and_uses_server_progress_with_local_deadlines(self):
        self.apply_equipment_progress()
        lines = []
        self.assertTrue(self.run_claims(on_partial=lines.append)['liveLogged'])
        self.assertEqual(len(lines), 6)
        self.assertIn('累计 5 积分', lines[-1]['detail'])
        state = tasks.next_claim_times(self.client.account_state, now_ms=NOW, local_now_ms=NOW + 80_000)['anniversary']
        self.assertEqual(state['serverNowMs'], NOW)
        self.assertEqual(state['localNowMs'], NOW + 80_000)
        self.assertEqual(tasks.TASKS['anniversary']['ui'], 'anniversary')

    def test_ticket_logs_actual_role_and_virtual_artifact_once(self):
        self.apply_equipment_progress()
        tier = self.client.responses['Carnival3']['Results'][0]
        bond = {'Artifact': {'StaticID': 'A0174', '_id': {'$oid': 'bond'}}}
        tier['Drop'] = {'Items': [{'RoleData': {'StaticID': 'H140', 'Star': 5}}, bond]}
        tier['VirtualDrop'] = {'Items': [bond, {'Artifact': {'StaticID': 'A0410'}}]}
        lines = []
        self.run_claims(on_partial=lines.append)
        detail = lines[-1]['detail']
        self.assertIn('5★ 团员·蝶子', detail)
        self.assertEqual(detail.count('5★ 羁绊·'), 2)


if __name__ == '__main__':
    unittest.main()
