"""Offline summon settlement and cancellation tests; never contact the game."""
from copy import deepcopy
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

from backend import config, gacha, runtime_data
from backend.game_client import GameClient, GameMessage

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / 'tools/fixtures/gacha.json').read_text(encoding='utf-8'))
NOW = FIXTURE['now']
POOL = 'AcyivitySummonH806'
PARAMS = {'poolId': POOL, 'count': 3, 'stopRole': False, 'stopArtifact': False}


class ReplayClient(GameClient):
    def __init__(self, sample='ordinary', *, currency='5', balance=50):
        self.aid, self.session_id = 'test-aid', 'test-session'
        self.sample = deepcopy(FIXTURE['samples'][sample])
        self.account_state = {
            'StoreRecordContainer': {'Records': [deepcopy(self.sample['before'])]},
            'ItemContainer': {'Items': [{'StaticID': currency, 'Count': balance}]},
            'ActivityDBSettingContainer': {'SettingList': [
                {'ActivityID': POOL, 'StartTime': {'$date': (NOW - 3600) * 1000},
                 'EndTime': {'$date': (NOW + 3600) * 1000}, 'Order': 1}]},
        }
        self.calls, self.connected, self.error, self.transform = [], True, None, None
        self.entered, self.release = None, None

    def is_connected(self):
        return self.connected

    def call(self, route, data=None):
        self.calls.append((route, deepcopy(data)))
        if self.entered:
            self.entered.set()
            if not self.release.wait(3):
                raise TimeoutError('test response gate timed out')
        if self.error:
            raise self.error
        result = deepcopy(self.sample['response'])
        result['CommodityRecord'] = {**deepcopy(data['Record']),
                                     'BuyCount': int(data['Record']['BuyCount']) + 1}
        currency = data['SelcetCostItemID']
        result['CostItems'] = [{'Item': {'StaticID': currency, 'Count': 5},
                                'NowItem': {'StaticID': currency,
                                            'Count': gacha.balance(self.account_state, currency) - 5}}]
        if self.transform:
            result = self.transform(result, data)
        return result


class GachaTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(runtime_data, 'registry', runtime_data.Registry(folder.name)))
        self.enterContext(patch.object(gacha.time, 'time', return_value=NOW))
        self.enterContext(patch.object(config, 'get_request_delay_config', return_value={'enabled': False}))
        self.accounts, self.logs = {}, []
        self.manager = gacha.JobManager(self.accounts.get)
        self.acc = self.account('first')

    def account(self, email, client=None):
        acc = SimpleNamespace(email=email, client=client or ReplayClient(), lock=threading.Lock(),
                              state_revision=1, _stop=threading.Event(),
                              push_log=lambda result, prefix='': self.logs.append((email, result)))
        self.accounts[email] = acc
        return acc

    def start(self, acc=None, **overrides):
        acc = acc or self.acc
        self.manager.start(acc, {**PARAMS, **overrides}, str(uuid.uuid4()))
        return self.wait(acc)

    def wait(self, acc=None):
        acc = acc or self.acc
        deadline = time.monotonic() + 4
        while self.manager.status(acc)['running']:
            if time.monotonic() > deadline:
                self.fail('summon job failed to finish')
            threading.Event().wait(.005)
        return self.manager.status(acc)


class GachaTests(GachaTestCase):
    def test_combination_checks_confirmed_targets_and_locks_after_draw(self):
        sid = 'MultiSummonLimit1'
        state = self.acc.client.account_state
        state['ActivityDBSettingContainer']['SettingList'][0]['ActivityID'] = sid
        saved = state['StoreRecordContainer']['Records'][0]
        saved.update(StaticID=sid, SummonRoleIDs=['H119', 'H612'], BuyCount=0, FreeBuyCount=0)
        with self.assertRaisesRegex(gacha.GameError, '选满'):
            self.start(poolId=sid, selected=saved['SummonRoleIDs'])
        saved['SummonRoleIDs'].append('H176')
        with self.assertRaisesRegex(gacha.GameError, '组合已变化'):
            self.start(poolId=sid, selected=['H119', 'H612', 'H173'])
        saved['BuyCount'] = 1
        with self.assertRaisesRegex(gacha.GameError, '锁定'):
            self.manager.change_selection(self.acc, sid, 'H119', saved['SummonRoleIDs'], True)
        self.assertFalse(self.acc.client.calls)
        from backend.summon_history import service
        with patch.object(service, 'remember_combination'):
            job = self.start(poolId=sid, count=1, selected=saved['SummonRoleIDs'])
        self.assertEqual((job['state'], job['completed']), ('done', 1))

    def test_capture_includes_virtual_up_and_exact_cost(self):
        pool = gacha.catalog()['pools'][POOL]
        for key, sample in FIXTURE['samples'].items():
            result, cost = gacha.settle(sample['response'], pool, '5', sample['before'], False)
            self.assertEqual(cost, 5)
            self.assertEqual(result['id'], sample['expected'])
        self.assertTrue(gacha.results(FIXTURE['samples']['up']['response'])[0]['virtual'])

    def test_confirmed_paid_draw_is_sent_to_history_even_when_it_is_auto_converted(self):
        self.acc.client = ReplayClient('up')
        history = self.acc.client.summon_result_callback = Mock()
        self.assertEqual(self.start(count=1)['completed'], 1)
        pool, response, found = history.call_args.args
        self.assertEqual(history.call_count, 1)
        self.assertEqual((pool['id'], response['CommodityRecord']['StaticID']), (POOL, POOL))
        self.assertEqual([(row['id'], row['virtual']) for row in found],
                         [(FIXTURE['samples']['up']['expected'], True)])
        self.assertEqual(len(self.acc.client.calls), 1)

    def test_local_history_write_failure_does_not_retry_a_confirmed_draw(self):
        self.acc.client.summon_result_callback = Mock(side_effect=OSError('disk full'))
        with patch.object(gacha.log, 'exception') as warning:
            job = self.start(count=1)
        self.assertEqual((job['state'], job['completed']), ('done', 1))
        self.assertEqual(len(self.acc.client.calls), 1)
        warning.assert_called_once()

    def milestone_quest(self, *, count=120, received=(), up=True):
        aid = ('ActivitySummonUPQuest' if up else 'ActivitySummonQuest') + 'H806'
        state = self.acc.client.account_state
        state['ActivityDBSettingContainer']['SettingList'].append({
            'ActivityID': aid, 'StartTime': {'$date': (NOW - 60) * 1000},
            'EndTime': {'$date': (NOW + 60) * 1000},
        })
        quest = {'StaticID': aid, 'Count': count, 'ReceivedList': list(received), 'IsFinish': False}
        state['QuestContainer'] = {'Quests': [quest]}
        self.acc.task_runtime = {}
        self.acc._request_scope = nullcontext
        return quest

    def test_milestone_switches_between_up_and_rerun_and_checks_each_index(self):
        for up, thresholds in [(True, [80, 110, 145]), (False, [30, 50, 70])]:
            with self.subTest(up=up):
                state = self.acc.client.account_state
                del state['ActivityDBSettingContainer']['SettingList'][1:]
                quest = self.milestone_quest(count=120, received=[0], up=up)
                pool = gacha.catalog()['pools'][POOL]
                view, = gacha.gacha_milestones.tracks(state, pool, NOW)
                self.assertEqual([tier['target'] for tier in view['tiers'][:3]], thresholds)
                self.assertEqual([tier['state'] for tier in view['tiers'][:2]], ['claimed', 'ready'])
                self.assertEqual(view['count'], quest['Count'])

    def test_manual_milestone_confirms_reward_and_holds_ambiguous_claim_until_sync(self):
        quest = self.milestone_quest()

        def claim(route, payload):
            self.assertEqual(route, 'QuestHandler.RewardQuest')
            info, = payload['RewardQuestInfos']
            self.assertEqual(info['ID'], quest['StaticID'])
            self.assertEqual(payload['CommodityID'], '')
            index = info['Index']
            if index == 1:
                raise TimeoutError('offline fixture')
            return {'Results': [{'Quests': [{**quest, 'ReceivedList': [index]}],
                                 'Drop': {'Items': [{'Item': {'StaticID': '5', 'Count': 20}}]}}]}

        with patch.object(self.acc.client, 'call', side_effect=claim) as request:
            out = self.manager.claim_milestones(self.acc, POOL)
            self.assertEqual(out['claimed'], 1)
            self.assertIn('待确认', out['error'])
            self.assertIn('80 抽', self.logs[0][1]['detail'])
            self.assertEqual(self.manager.claim_milestones(self.acc, POOL), {'claimed': 0})
            self.assertEqual(request.call_count, 2)
            self.acc.state_revision += 1
            self.manager.claim_milestones(self.acc, POOL)
            self.assertEqual(request.call_count, 3)

    def test_auto_claims_before_first_draw_and_after_the_final_draw(self):
        quest = self.milestone_quest(count=144, received=[0])
        client = self.acc.client
        draw = client.call
        sequence = []

        def respond(route, payload):
            if route == 'QuestHandler.RewardQuest':
                index = payload['RewardQuestInfos'][0]['Index']
                sequence.append(index)
                return {'Results': [{'Quests': [{**quest, 'ReceivedList': [*quest['ReceivedList'], index]}]}]}
            sequence.append('draw')
            response = draw(route, payload)
            response['Quests'] = [{**quest, 'Count': 145}]
            client._apply_quest_updates(response)
            return response

        with patch.object(client, 'call', side_effect=respond):
            job = self.start(count=1, autoMilestones=True)
        self.assertEqual((job['state'], job['completed']), ('done', 1))
        self.assertEqual(sequence, [1, 'draw', 2])
        self.assertEqual([tier['state'] for tier in job['milestones'][0]['tiers'][:3]], ['claimed'] * 3)

    def test_virtual_and_real_copy_of_same_drop_are_deduplicated(self):
        value = deepcopy(FIXTURE['samples']['up']['response'])
        value['Drop']['Items'].extend(value['VirtualDrop']['Items'])
        self.assertEqual(len(gacha.results(value)), 1)

    def test_missing_response_stars_use_role_and_artifact_official_fields(self):
        for kind, sid, expected in [('RoleData', 'H044', 4), ('RoleData', 'H081', 3),
                                    ('Artifact', 'A0048', 3), ('Artifact', 'Carnival006', 4),
                                    ('Artifact', 'A0001', 5)]:
            with self.subTest(sid=sid):
                response = {'Drop': {'Items': [{kind: {'StaticID': sid}}]}}
                self.assertEqual(gacha.results(response)[0]['star'], expected)
        response['Drop']['Items'][0]['Artifact']['Star'] = 4
        self.assertEqual(gacha.results(response)[0]['star'], 4)
        for invalid in (0, -1, True, 'invalid'):
            response['Drop']['Items'][0]['Artifact']['Star'] = invalid
            self.assertEqual(gacha.results(response)[0]['star'], 5)

    def test_stars_follow_battle_tables_in_the_pinned_snapshot(self):
        store = runtime_data.registry
        files = {path: {} for path in runtime_data.DATA_FILES}
        files['assets/game_config.json'] = {'gacha': {'schema': 1, 'pools': {}}}
        files['assets/abyss_battle_static.json'] = {'tables': {'Artifact': {'A0048': {'Star': '3'}}}}
        store.publish('old', files, {'catalog': 'catalog_old'})
        response = {'Drop': {'Items': [{'Artifact': {'StaticID': 'A0048'}}]}}
        with runtime_data.pin():
            self.assertEqual(gacha.results(response)[0]['star'], 3)
            files['assets/game_config.json']['gacha']['stars'] = {'A0048': 4}
            store.publish('new', files, {'catalog': 'catalog_new'})
            self.assertEqual(gacha.results(response)[0]['star'], 3)
        self.assertEqual(gacha.results(response)[0]['star'], 4)
        self.assertNotIn('A0001', gacha.star_index())

    def test_artifact_job_logs_actual_stars(self):
        self.acc.client = ReplayClient('artifact')
        self.assertEqual(self.start(count=1)['completed'], 1)
        self.assertIn('3★ 羁绊·', self.logs[0][1]['detail'])

    def test_older_pool_display_uses_the_official_snapshot_stars(self):
        definitions = deepcopy(gacha.catalog())
        definitions.pop('stars')
        definitions['pools'][POOL]['artifacts'][0]['star'] = 1
        definitions['pools'][POOL]['roles'][0]['star'] = 1
        store = runtime_data.registry
        files = {path: {} for path in runtime_data.DATA_FILES}
        files['assets/game_config.json'] = {'gacha': definitions}
        artifact = definitions['pools'][POOL]['artifacts'][0]['id']
        files['assets/abyss_battle_static.json'] = {'tables': {
            'Role': {'H806': {'IsHero': '1', 'InitStar': '5'}},
            'Artifact': {artifact: {'Star': '5'}}}}
        store.publish('old-pool', files, {})
        pool = next(row for row in gacha.options(self.acc.client.account_state) if row['id'] == POOL)
        self.assertEqual(pool['roles'][0]['star'], 5)
        self.assertEqual(pool['artifacts'][0]['star'], 5)

    def test_unknown_stars_do_not_invent_one_star_or_interrupt_settlement(self):
        self.acc.client = ReplayClient('artifact')
        def unknown(response, _):
            response['Drop']['Items'] = [{'Artifact': {'StaticID': 'UnknownArtifact'}}]
            return response
        self.acc.client.transform = unknown
        result = self.start(count=1)
        self.assertEqual(result['completed'], 1)
        self.assertIsNone(result['results'][0]['star'])
        self.assertNotIn('★', self.logs[0][1]['detail'])
        self.assertEqual(len(self.acc.client.calls), 1)

    def test_stops_at_requested_count_and_uses_latest_record(self):
        result = self.start()
        self.assertEqual(result['completed'], 3)
        self.assertEqual(len(self.acc.client.calls), 3)
        self.assertEqual(result['spent'], 15)
        self.assertEqual(gacha.balance(self.acc.client.account_state, '5'), 35)
        self.assertEqual([d['Count'] for _, d in self.acc.client.calls], [1, 1, 1])
        counts = [d['Record']['BuyCount'] for _, d in self.acc.client.calls]
        self.assertEqual(counts, list(range(counts[0], counts[0] + 3)))

    def test_virtual_up_stops_before_next_draw(self):
        self.acc.client = ReplayClient('up')
        result = self.start(stopRole=True, count=10)
        self.assertEqual(result['completed'], 1)
        self.assertIn('UP 角色', result['message'])
        self.assertEqual(len(self.acc.client.calls), 1)

    def test_either_enabled_target_stops_on_up_artifact(self):
        self.acc.client = ReplayClient('artifact')
        def artifact(response, data):
            response['Drop']['Items'][0]['Artifact']['StaticID'] = 'A0464'
            return response
        self.acc.client.transform = artifact
        result = self.start(stopRole=True, stopArtifact=True)
        self.assertEqual(result['completed'], 1)
        self.assertIn('UP 羁绊', result['message'])

    def test_ordinary_role_does_not_trigger_up_stop(self):
        self.assertEqual(self.start(stopRole=True)['completed'], 3)

    def test_specific_contracts_are_used_before_switching_to_ordinary(self):
        self.acc.client = ReplayClient(currency='TH806', balance=10)
        self.acc.client.account_state['ItemContainer']['Items'].append({'StaticID': '5', 'Count': 500})
        result = self.start(preferExclusive=True)
        self.assertEqual(result['completed'], 3)
        self.assertEqual([data['SelcetCostItemID'] for _, data in self.acc.client.calls], ['TH806', 'TH806', '5'])
        self.assertEqual(result['balances'], {'TH806': 0, '5': 495})
        self.assertEqual([entry['currency'] for entry in result['results']], ['TH806', 'TH806', '5'])
        self.assertIn('蜜拉贝儿招募契约', self.logs[0][1]['detail'])

    def test_disabled_specific_priority_uses_only_ordinary_contracts(self):
        self.acc.client = ReplayClient(currency='TH806', balance=100)
        self.acc.client.account_state['ItemContainer']['Items'].append({'StaticID': '5', 'Count': 50})
        result = self.start(preferExclusive=False)
        self.assertEqual(result['completed'], 3)
        self.assertFalse(result['params']['preferExclusive'])
        self.assertEqual([data['SelcetCostItemID'] for _, data in self.acc.client.calls], ['5', '5', '5'])
        self.assertEqual(result['balances'], {'TH806': 100, '5': 35})

    def test_disabled_specific_priority_stops_when_ordinary_runs_out(self):
        self.acc.client = ReplayClient(currency='TH806', balance=100)
        self.acc.client.account_state['ItemContainer']['Items'].append({'StaticID': '5', 'Count': 10})
        result = self.start(preferExclusive=False)
        self.assertEqual(result['completed'], 2)
        self.assertEqual([data['SelcetCostItemID'] for _, data in self.acc.client.calls], ['5', '5'])
        self.assertEqual(result['balances'], {'TH806': 100, '5': 0})
        self.assertIn('契约不足', result['message'])

    def test_disabled_specific_priority_without_ordinary_sends_no_request(self):
        self.acc.client = ReplayClient(currency='TH806', balance=100)
        result = self.start(preferExclusive=False)
        self.assertEqual(result['completed'], 0)
        self.assertEqual(self.acc.client.calls, [])
        self.assertEqual(result['balances']['TH806'], 100)

    def test_unusable_specific_remainder_is_preserved_until_all_contracts_run_out(self):
        self.acc.client = ReplayClient(currency='TH806', balance=4)
        self.acc.client.account_state['ItemContainer']['Items'].append({'StaticID': '5', 'Count': 10})
        result = self.start()
        self.assertEqual(result['completed'], 2)
        self.assertEqual([data['SelcetCostItemID'] for _, data in self.acc.client.calls], ['5', '5'])
        self.assertEqual(result['balances'], {'TH806': 4, '5': 0})
        self.assertIn('契约不足', result['message'])

    def test_specific_priority_is_independent_of_catalog_order_and_legacy_selection(self):
        definitions = deepcopy(gacha.catalog())
        definitions['pools'][POOL]['prices'].reverse()
        self.acc.client.account_state['ItemContainer']['Items'].append({'StaticID': 'TH806', 'Count': 5})
        with patch.object(gacha, 'catalog', return_value=definitions):
            result = self.start(count=1, currency='5')
        self.assertEqual(result['completed'], 1)
        self.assertNotIn('currency', result['params'])
        self.assertTrue(result['params']['preferExclusive'])
        self.assertEqual(self.acc.client.calls[0][1]['SelcetCostItemID'], 'TH806')
        self.assertEqual(result['balances'], {'5': 50, 'TH806': 0})

    def test_unconfirmed_specific_draw_never_falls_back_to_ordinary(self):
        self.acc.client = ReplayClient(currency='TH806', balance=5)
        self.acc.client.account_state['ItemContainer']['Items'].append({'StaticID': '5', 'Count': 500})
        self.acc.client.error = TimeoutError('reply lost')
        result = self.start()
        self.assertTrue(result['blocked'])
        self.assertEqual([data['SelcetCostItemID'] for _, data in self.acc.client.calls], ['TH806'])
        self.assertEqual(gacha.balance(self.acc.client.account_state, '5'), 500)

    def test_displayed_balances_follow_later_account_updates(self):
        self.start(count=1)
        self.acc.client.account_state['ItemContainer']['Items'][0]['Count'] = 70
        self.assertEqual(self.manager.status(self.acc)['balances']['5'], 70)

    def test_displayed_pity_follows_login_snapshot_after_job_finishes(self):
        self.start(count=1)
        self.acc.state_revision += 1
        self.acc.client.account_state['StoreRecordContainer'] = {'Records': [
            {'StaticID': POOL, 'Store': 'Summon', 'GuaranteedCount': 57}]}
        self.assertEqual(self.manager.status(self.acc)['guaranteedCount'], 57)
        self.acc.client.account_state['StoreRecordContainer']['Records'] = []
        self.assertEqual(self.manager.status(self.acc)['guaranteedCount'], 0)

    def test_insufficient_balance_sends_no_request(self):
        self.acc.client = ReplayClient(balance=4)
        self.assertEqual(self.start()['completed'], 0)
        self.assertEqual(self.acc.client.calls, [])

    def test_timeout_blocks_new_jobs_until_login_refresh(self):
        self.acc.client.error = TimeoutError('reply lost')
        result = self.start()
        self.assertEqual(result['state'], 'uncertain')
        with self.assertRaisesRegex(Exception, '等待登录同步刷新'):
            self.start()
        self.assertEqual(len(self.acc.client.calls), 1)
        self.acc.state_revision += 1
        self.assertFalse(self.manager.status(self.acc)['blocked'])
        self.assertIn('同步已完成', self.manager.status(self.acc)['message'])
        self.acc.client.error = None
        self.assertEqual(self.start(count=1)['completed'], 1)

    def test_incomplete_settlement_never_retries(self):
        history = self.acc.client.summon_result_callback = Mock()
        self.acc.client.transform = lambda response, data: {'Drop': response['Drop']}
        self.assertTrue(self.start()['blocked'])
        self.assertEqual(len(self.acc.client.calls), 1)
        history.assert_not_called()

    def test_unexpected_currency_stops_and_blocks(self):
        def wrong_cost(response, data):
            response['CostItems'][0]['Item']['StaticID'] = '2'
            return response
        self.acc.client.transform = wrong_cost
        self.assertTrue(self.start()['blocked'])
        self.assertEqual(len(self.acc.client.calls), 1)

    def test_explicit_server_failure_stops_without_retry(self):
        self.acc.client.error = GameMessage('Artifact backpack is full')
        result = self.start()
        self.assertEqual(result['state'], 'failed')
        self.assertIn('羁绊背包已满', result['message'])
        self.assertEqual(len(self.acc.client.calls), 1)

    def test_cancel_in_flight_confirms_current_draw_then_stops(self):
        self.acc.client.entered, self.acc.client.release = threading.Event(), threading.Event()
        self.manager.start(self.acc, PARAMS, str(uuid.uuid4()))
        self.assertTrue(self.acc.client.entered.wait(2))
        self.assertEqual(self.manager.cancel(self.acc)['state'], 'stopping')
        self.acc.client.release.set()
        result = self.wait()
        self.assertEqual(result['completed'], 1)
        self.assertEqual(len(self.acc.client.calls), 1)
        self.assertFalse(result['blocked'])

    def test_cancel_while_waiting_for_account_sends_no_request(self):
        with self.acc.lock:
            self.manager.start(self.acc, PARAMS, str(uuid.uuid4()))
            self.manager.cancel(self.acc)
        self.assertEqual(self.wait()['completed'], 0)
        self.assertEqual(self.acc.client.calls, [])

    def test_repeated_start_request_is_idempotent(self):
        request = str(uuid.uuid4())
        self.manager.start(self.acc, {**PARAMS, 'count': 1}, request)
        self.wait()
        self.manager.start(self.acc, {**PARAMS, 'count': 1}, request)
        self.assertEqual(len(self.acc.client.calls), 1)

    def test_second_account_runs_independently(self):
        second = self.account('second')
        with self.acc.lock:
            self.manager.start(self.acc, PARAMS, str(uuid.uuid4()))
            self.assertEqual(self.start(second)['completed'], 3)
            self.manager.cancel(self.acc)
        self.assertEqual(self.wait()['completed'], 0)

    def test_new_login_stops_waiting_job_without_spending(self):
        with self.acc.lock:
            self.manager.start(self.acc, PARAMS, str(uuid.uuid4()))
            self.acc.state_revision += 1
        self.assertEqual(self.wait()['completed'], 0)
        self.assertEqual(self.acc.client.calls, [])

    def test_expired_and_special_pools_are_not_available(self):
        ids = {pool['id'] for pool in gacha.options(self.acc.client.account_state)}
        self.assertIn(POOL, ids)
        self.assertNotIn('SummonNewbie', ids)
        self.assertNotIn('MysticSummonH186', ids)
        self.acc.client.account_state['ActivityDBSettingContainer']['SettingList'][0]['EndTime']['$date'] = (NOW - 1) * 1000
        self.assertNotIn(POOL, {pool['id'] for pool in gacha.options(self.acc.client.account_state)})
        with self.assertRaisesRegex(Exception, '已经结束'):
            self.start()

    def test_options_only_return_pools_open_for_the_account(self):
        def pool(pool_id, category, activities=()):
            return {'id': pool_id, 'category': category, 'name': pool_id,
                    'activities': list(activities), 'prices': [{'item': '5', 'name': '契约', 'count': 5}],
                    'freeCount': 0, 'guarantee': 0, 'roles': [], 'artifacts': []}

        definitions = {
            'pools': {
                'NormalSummon': pool('NormalSummon', 'normal'),
                'GalaxySummon': pool('GalaxySummon', 'galaxy'),
                'MysticCurrent': pool('MysticCurrent', 'mystic', ['MysticCurrent']),
                'MysticEnded': pool('MysticEnded', 'mystic', ['MysticEnded']),
                'FriendSummon2026': pool('FriendSummon2026', 'friend', ['FriendVersion']),
            },
            'activities': {'MysticCurrent': {'IsUnlimitTime': ''},
                           'MysticEnded': {'IsUnlimitTime': ''},
                           'FriendVersion': {'IsUnlimitTime': ''}},
            'freeBonuses': {},
        }
        account = {'ActivityDBSettingContainer': {'SettingList': [
            {'ActivityID': 'MysticCurrent', 'StartTime': {'$date': (NOW - 3600) * 1000},
             'EndTime': {'$date': (NOW + 3600) * 1000}},
            {'ActivityID': 'MysticEnded', 'StartTime': {'$date': (NOW - 7200) * 1000},
             'EndTime': {'$date': (NOW - 3600) * 1000}},
        ]}}
        with patch.object(gacha, 'catalog', return_value=definitions):
            visible = {row['id'] for row in gacha.options(account, now=NOW)}
            self.assertEqual(visible, {'NormalSummon', 'GalaxySummon', 'MysticCurrent'})
            account['ActivityDBSettingContainer']['SettingList'].append(
                {'ActivityID': 'FriendVersion', 'StartTime': {'$date': (NOW - 3600) * 1000},
                 'EndTime': {'$date': (NOW + 3600) * 1000}})
            visible = {row['id'] for row in gacha.options(account, now=NOW)}
        self.assertIn('FriendSummon2026', visible)
        self.assertNotIn('MysticEnded', visible)

    def test_invalid_draw_counts_and_targets_send_no_requests(self):
        for count in [0, -1, True, 1.5, '1e3', 10000]:
            with self.assertRaises(Exception):
                self.start(count=count)
        with self.assertRaises(Exception):
            self.start(poolId='NormalSummon', stopRole=True)
        self.assertEqual(self.acc.client.calls, [])

    def test_stale_counter_and_missing_balance_are_unconfirmed(self):
        pool = gacha.catalog()['pools'][POOL]
        sample = FIXTURE['samples']['ordinary']
        response = deepcopy(sample['response'])
        response['CommodityRecord']['BuyCount'] = sample['before']['BuyCount']
        with self.assertRaises(gacha.Unconfirmed):
            gacha.settle(response, pool, '5', sample['before'], False)
        response = deepcopy(sample['response'])
        response['CostItems'][0].pop('NowItem')
        with self.assertRaises(gacha.Unconfirmed):
            gacha.settle(response, pool, '5', sample['before'], False)

    def test_normal_free_draw_is_followed_by_paid_draws_under_same_lock(self):
        client = self.acc.client
        saved = client.account_state['StoreRecordContainer']['Records'][0]
        saved.update(StaticID='NormalSummon', FreeBuyCount=0)
        def normal(response, data):
            if data['Record']['FreeBuyCount'] == 0:
                response['CommodityRecord']['BuyCount'] = data['Record']['BuyCount']
                response['CommodityRecord']['FreeBuyCount'] = 1
                response['CostItems'] = []
            return response
        client.transform = normal
        result = self.start(poolId='NormalSummon', preferExclusive=False)
        self.assertEqual(result['completed'], 3)
        self.assertEqual(result['spent'], 10)
        self.assertEqual(gacha.balance(client.account_state, '5'), 40)
        self.assertEqual([data['SelcetCostItemID'] for _, data in client.calls], ['', '5', '5'])

    def test_anniversary_bonus_is_shared_with_manual_gacha(self):
        client = self.acc.client
        saved = client.account_state['StoreRecordContainer']['Records'][0]
        saved.update(StaticID='NormalSummon', FreeBuyCount=1)
        client.account_state['StatusContainer'] = {'List': [
            {'StaticID': 'SummonActivity', 'EndTime': {'$date': (NOW + 3600) * 1000}}]}
        def free(response, data):
            response['CommodityRecord'].update(BuyCount=data['Record']['BuyCount'],
                                                FreeBuyCount=data['Record']['FreeBuyCount'] + 1)
            response['CostItems'] = []
            return response
        client.transform = free
        result = self.start(poolId='NormalSummon', preferExclusive=False)
        self.assertEqual((result['completed'], result['spent'], result['freeRemaining']), (3, 0, 6))
        self.assertEqual([data['SelcetCostItemID'] for _, data in client.calls], ['', '', ''])
        self.assertEqual(gacha.balance(client.account_state, '5'), 50)

    def test_maintenance_cancels_and_never_resumes_job(self):
        from backend import maintenance
        service = maintenance.Maintenance()
        with patch.object(maintenance, 'service', service), self.acc.lock:
            self.manager.start(self.acc, PARAMS, str(uuid.uuid4()))
            service.observe_response('Server Maintain')
        self.assertEqual(self.wait()['completed'], 0)
        self.assertEqual(self.acc.client.calls, [])

    def test_api_routes_use_same_job_and_cancel_without_account_lock(self):
        from backend import appcore, server
        self.acc.params, self.acc.toggles = {}, {}
        with patch.object(appcore, '_require', return_value=self.acc), \
                patch.object(appcore, 'gacha_jobs', self.manager), patch.object(config, 'save_account') as save_account:
            options = server._route_api('GET', '/api/gacha/options', {}, {'account': 'first'})
            self.assertIn(POOL, {pool['id'] for pool in options['pools']})
            with self.acc.lock:
                result = server._route_api('POST', '/api/gacha/start',
                                          {'account': 'first', 'params': {**PARAMS, 'preferExclusive': False},
                                           'requestId': str(uuid.uuid4())}, {})
                self.assertTrue(result['job']['running'])
                self.assertFalse(self.acc.params['gacha']['preferExclusive'])
                self.assertFalse(save_account.call_args.kwargs['params']['gacha']['preferExclusive'])
                canceled = server._route_api('POST', '/api/gacha/cancel', {'account': 'first'}, {})
                self.assertEqual(canceled['job']['state'], 'stopping')
            self.assertEqual(self.wait()['completed'], 0)

    def test_saving_draft_preserves_auto_tasks_without_starting_any_draw(self):
        from backend import appcore, server
        self.acc.params = {'arena_npc': {'teamId': '1'}, 'gacha': {'poolId': 'ExpiredPool'}}
        self.acc.toggles = {'arena_npc': True, 'daily_stamina': True}
        self.acc.notify_config_changed = lambda: None
        selected = {**PARAMS, 'preferExclusive': False}
        with patch.object(appcore, '_require', return_value=self.acc), \
                patch.object(appcore, 'gacha_jobs', self.manager), patch.object(config, 'save_account') as save_account:
            server._route_api('POST', '/api/toggles',
                              {'account': 'first', 'toggles': None, 'params': {'gacha': selected}}, {})
            restored = server._route_api('GET', '/api/gacha/options', {}, {'account': 'first'})
            self.assertEqual(selected, restored['config'])
            self.assertEqual({'teamId': '1'}, self.acc.params['arena_npc'])
            self.assertEqual({'arena_npc': True, 'daily_stamina': True}, self.acc.toggles)
            self.assertEqual(selected, save_account.call_args.kwargs['params']['gacha'])
            self.assertFalse(restored['job']['running'])
            self.assertEqual([], self.acc.client.calls)

    def test_new_official_pool_compiles_roles_artifacts_and_contract_prices(self):
        value = gacha.build_catalog([
            {'ID': 'NewPool', 'Name': 'new-name', 'Store': 'Summon', 'ActivityID': 'NewPool',
             'Drops': 'NewDrop', 'GuaranteedRoleIDs': 'H999', 'CostType': 'Select',
             'PriceItemID': 'TH999', 'Price': '5', 'PriceItemID2': '5', 'Price2': '5'}],
            [{'ID': 'NewPool', 'Type': 'SummonPickUp', 'SummonArtifactID': 'A0999'}],
            [{'DropID': 'NewDrop', 'TagString': 'A0999'}],
            {'H999': '新团员', 'A0999': '新羁绊'}, {'H999': 5, 'A0999': 4}, {'new-name': '新卡池'}, 'catalog_999')
        pool = value['pools']['NewPool']
        self.assertEqual(pool['roles'][0]['id'], 'H999')
        self.assertEqual(pool['artifacts'][0]['name'], '新羁绊')
        self.assertEqual(pool['roles'][0]['star'], 5)
        self.assertEqual(pool['artifacts'][0]['star'], 4)
        self.assertEqual([price['item'] for price in pool['prices']], ['TH999', '5'])
        self.assertEqual(value['catalog'], 'catalog_999')

    def test_gacha_catalog_includes_galaxy_mystic_friendship_and_multi_target_pools(self):
        commodities = [
            {'ID': 'GalaxySummon', 'Name': 'galaxy', 'Store': 'Summon', 'Drops': 'GalaxyDrop',
             'PriceItemID': '7', 'Price': '5'},
            {'ID': 'MysticSummonH999', 'Name': 'mystic', 'Store': 'Summon',
             'ActivityID': 'MysticSummonH999', 'Drops': 'MysticDrop',
             'GuaranteedRoleIDs': 'H999', 'GuaranteedCount': '200', 'PriceItemID': '6', 'Price': '50'},
            {'ID': 'FriendSummon2026', 'Name': 'friend', 'Store': 'Summon',
             'ActivityID': 'FriendVersion', 'Drops': 'FriendDrop', 'PriceItemID': '8', 'Price': '5'},
            {'ID': 'ComboPool', 'Name': 'combo', 'Store': 'Summon', 'ActivityID': 'ComboPool',
             'Drops': 'ComboDrop', 'GuaranteedRoleIDs': 'H999~H998',
             'PriceItemID': 'TH999', 'Price': '5', 'PriceItemID2': '5', 'Price2': '5'},
            {'ID': 'MultiSummonNewbie', 'Name': 'newbie', 'Store': 'Summon',
             'ActivityID': 'MultiSummonNewbie', 'Drops': 'NewbieDrop',
             'DynamicField1': 'SummonInfo#{MaxSelectCount:3}', 'PriceItemID': '5', 'Price': '5'},
        ]
        activities = [
            {'ID': 'MysticSummonH999', 'Type': 'SummonMystic'},
            {'ID': 'FriendVersion', 'Type': 'SummonPickUp', 'IsUnlimitTime': '1'},
            {'ID': 'ComboPool', 'Type': 'SummonPickUp', 'SummonArtifactID': 'A0999~A0998'},
            {'ID': 'MultiSummonNewbie', 'Type': 'MultiSummon'},
        ]
        drops = [{'DropID': drop, 'TagString': sid} for drop, sid in [
            ('GalaxyDrop', 'MLStar5'), ('MysticDrop', 'H999'), ('FriendDrop', 'H998'),
            ('ComboDrop', 'A0999'), ('ComboDrop', 'A0998')]]
        value = gacha.build_catalog(commodities, activities, drops,
                                    {'H999': '团员999', 'H998': '团员998', 'A0999': '羁绊999',
                                     'A0998': '羁绊998', '7': '银河契约', '6': '神秘契约', '8': '友情契约'},
                                    {'H999': 5, 'H998': 5, 'A0999': 5, 'A0998': 5}, {}, {})
        self.assertEqual(set(value['pools']), {'GalaxySummon', 'MysticSummonH999',
                                               'FriendSummon2026', 'ComboPool'})
        self.assertEqual(value['pools']['GalaxySummon']['category'], 'galaxy')
        self.assertEqual(value['pools']['MysticSummonH999']['category'], 'mystic')
        self.assertEqual(value['pools']['MysticSummonH999']['roles'][0]['id'], 'H999')
        self.assertEqual(value['pools']['FriendSummon2026']['category'], 'friend')
        self.assertEqual([target['id'] for target in value['pools']['ComboPool']['roles']], ['H999', 'H998'])
        self.assertEqual([target['id'] for target in value['pools']['ComboPool']['artifacts']], ['A0999', 'A0998'])
        self.assertEqual(gacha.contract_prices(value['pools']['GalaxySummon'], prefer_exclusive=False)[0]['item'], '7')

    def test_selectable_mystic_uses_its_drop_and_needs_no_linked_bond(self):
        pool_id = 'NewMystic'
        commodity = {'ID': pool_id, 'Store': 'Summon', 'ActivityID': pool_id, 'PriceItemID': '6',
                     'Price': '50', 'GuaranteedCount': '200',
                     'DynamicField1': 'SummonInfo#{RoleDropID:"EventMystic",MaxSelectCount:1}'}
        roles = [{'ID': 'H101', 'IsHero': '1', 'InitStar': '5', 'Element': 'Light'},
                 {'ID': 'H102', 'IsHero': '1', 'InitStar': '5', 'Element': 'Dark'},
                 {'ID': 'H103', 'IsHero': '1', 'InitStar': '5', 'Element': 'Light'},
                 {'ID': 'H104', 'IsHero': '1', 'InitStar': '4', 'Element': 'Dark'},
                 {'ID': 'NPC', 'IsHero': '0', 'InitStar': '5', 'Element': 'Light'}]
        stars = gacha.build_stars({'Role': {row['ID']: row for row in roles}})
        items = [{'ID': row['ID'], 'Tags': 'OtherRegion' if row['ID'] == 'H103' else 'Featured'}
                 for row in roles]
        value = gacha.build_catalog(
            [commodity, {**commodity, 'ID': 'TestSummon10'},
             {**commodity, 'ID': 'InvalidSlots', 'DynamicField1': 'SummonInfo#{RoleDropID:"EventMystic",MaxSelectCount:2}'},
             {**commodity, 'ID': 'MissingList', 'DynamicField1': ''}],
            [{'ID': pool_id, 'Type': 'MultiSummonMystic'}], [{'DropID': 'EventMystic', 'TagString': 'Featured'}],
            {'H101': '光团员', 'H102': '暗团员'}, stars, {}, items=items, role_rows=roles)
        self.assertEqual(set(value['pools']), {pool_id})
        pool = value['pools'][pool_id]
        self.assertEqual((pool['category'], pool['selectionMode'], pool['slots']), ('mystic', 'mystic', 1))
        self.assertEqual(pool['candidates'], {'H101': '光团员', 'H102': '暗团员'})
        self.assertEqual(pool['candidateElements'], {'H101': 'Light', 'H102': 'Dark'})
        self.assertEqual((pool['roles'], pool['artifacts']), ([], []))

    def test_runtime_catalog_uses_bundled_gacha_for_same_official_catalog(self):
        bundled = json.loads((ROOT / 'assets/game_config.json').read_bytes())['gacha']['catalog']
        snapshot = SimpleNamespace(manifest={'catalog': bundled},
                                   cache={}, lock=threading.RLock())
        old_runtime = {'gacha': {'schema': 1, 'catalog': bundled,
                                 'pools': {'NormalSummon': {'id': 'NormalSummon'}}}}
        with patch.object(runtime_data, 'snapshot', return_value=snapshot), \
                patch.object(runtime_data, 'read_json', return_value=old_runtime):
            definitions = gacha.catalog()
        self.assertIn('GalaxySummon', definitions['pools'])
        self.assertEqual(definitions['pools']['MultiSummonMystic1']['selectionMode'], 'mystic')

        newer = 'catalog_' + str(int(bundled.removeprefix('catalog_')) + 1)
        newer_snapshot = SimpleNamespace(manifest={'catalog': newer},
                                         cache={}, lock=threading.RLock())
        newer_runtime = {'gacha': {'schema': 1, 'catalog': newer,
                                   'pools': {'NewPool': {'id': 'NewPool'}}}}
        with patch.object(runtime_data, 'snapshot', return_value=newer_snapshot), \
                patch.object(runtime_data, 'read_json', return_value=newer_runtime):
            definitions = gacha.catalog()
        self.assertEqual(set(definitions['pools']), {'NewPool'})

    def test_star_compiler_uses_direct_values_and_ignores_nonhero_roles(self):
        tables = {'Role': {'H999': {'IsHero': '1', 'InitStar': '4'}, 'npc': {'IsHero': ''}},
                  'Artifact': {'A0999': {'Star': '3'}}}
        self.assertEqual(gacha.build_stars(tables), {'H999': 4, 'A0999': 3})
        for value in ('', 'bad', '0'):
            tables['Artifact']['A0999']['Star'] = value
            self.assertEqual(gacha.build_stars(tables), {'H999': 4})


if __name__ == '__main__':
    unittest.main()
