"""Offline coverage of the single-target mystic recruit and its captured record changes."""
from copy import deepcopy
from unittest.mock import patch

from backend import gacha
from tools.test_gacha import GachaTestCase, NOW, ReplayClient


POOL = 'MultiSummonMystic1'
MILESTONE = 'ActivityMysticSummonUPQuest'
SELECT = 'StoreHandler.ClearAllAndSelectSummonRole'
DRAW = 'StoreHandler.BuyCommodity'


class MysticRecruitTests(GachaTestCase):
    def setUp(self):
        super().setUp()
        self.client = self.acc.client = ReplayClient(currency='6', balance=150)
        self.state = self.client.account_state
        settings = self.state['ActivityDBSettingContainer']['SettingList']
        settings[0]['ActivityID'] = POOL
        settings.append({**settings[0], 'ActivityID': MILESTONE})
        self.state['CollectBook'] = {'Datas': [{'StaticID': 'H124'}]}
        self.quest = {'StaticID': MILESTONE, 'Count': 0, 'ReceivedList': []}
        self.state['QuestContainer'] = {'Quests': [self.quest]}
        self.state['StoreRecordContainer']['Records'][0].update(
            StaticID=POOL, BuyCount=0, FreeBuyCount=0, GuaranteedCount=0, SummonRoleIDs=[])
        pool = {'id': POOL, 'name': '精选神秘招募', 'category': 'mystic', 'selectionMode': 'mystic',
                'activities': [POOL], 'prices': [{'item': '6', 'name': '神秘契约', 'count': 50}],
                'guarantee': 200, 'freeCount': 0, 'slots': 1, 'roles': [], 'artifacts': [],
                'candidates': {'H124': '欧贝恩丝', 'H170': '甜蜜美梦安熙恩'},
                'candidateElements': {'H124': 'Dark', 'H170': 'Light'}}
        self.enterContext(patch.object(gacha, 'catalog', return_value={
            'pools': {POOL: pool}, 'activities': {POOL: {}}, 'connectedArtifacts': {},
            'freeBonuses': {}, 'stars': {'H124': 5, 'H170': 5}}))
        self.enterContext(patch.object(gacha.gacha_milestones, 'catalog', return_value={
            POOL: {MILESTONE: {'questId': MILESTONE, 'guards': [],
                               'tiers': [{'index': 0, 'target': 30, 'rewards': [
                                   {'item': '6', 'name': '神秘契约', 'count': 150}]}]}}}))

    def choose(self, role, expected):
        self.manager.change_selection(self.acc, POOL, role, expected, False)

    def draw(self, selected, count=1, **options):
        return self.start(poolId=POOL, selected=selected, count=count, **options)

    def select_reply(self, route, payload):
        self.assertEqual(route, SELECT)
        self.assertEqual(payload['Record']['StaticID'], POOL)
        return {'CommodityRecord': {**deepcopy(payload['Record']), 'SummonRoleIDs': [payload['SelectRoleID']]}}

    def draw_reply(self, response, payload, reward='H087'):
        selected, = payload['Record']['SummonRoleIDs']
        self.assertEqual(payload['SelectRoleID'], '')
        self.assertEqual(payload['SelcetCostItemID'], '')
        response['CommodityRecord']['GuaranteedCount'] = (
            0 if reward == selected else payload['Record']['GuaranteedCount'] + 1)
        response['CostItems'] = [{'Item': {'StaticID': '6', 'Count': 50},
                                  'NowItem': {'StaticID': '6', 'Count': gacha.balance(self.state, '6') - 50}}]
        response['Quests'] = [{**self.quest, 'Count': self.quest['Count'] + 1}]
        kind = 'RoleData' if reward.startswith('H') else 'Artifact'
        response['Drop'] = {'Items': [{kind: {'StaticID': reward}}]}
        response.pop('VirtualDrop', None)
        return response

    def test_select_draw_replace_and_draw_preserve_progress(self):
        self.state['ItemContainer']['Items'][0]['Count'] = 100
        rewards = iter(['H087', 'A0046'])
        self.client.transform = lambda response, payload: self.draw_reply(response, payload, next(rewards))
        with patch.object(self.client, 'call', side_effect=self.select_reply) as select:
            self.choose('H124', [])
            self.assertEqual(select.call_args.args[1]['Record']['SummonRoleIDs'], [])
        before = self.draw(['H124'])
        self.assertEqual((before['completed'], before['guaranteedCount'], before['spent']), (1, 1, 50))
        with patch.object(self.client, 'call', side_effect=self.select_reply) as select:
            self.choose('H170', ['H124'])
            self.assertEqual(select.call_count, 1)
            self.assertEqual(select.call_args.args[1]['Record']['BuyCount'], 1)
        view, = gacha.options(self.state, now=NOW)
        self.assertEqual(view['selected'], ['H170'])
        self.assertEqual([row['id'] for row in view['roles']], ['H170'])
        self.assertEqual(view['artifacts'], [])
        self.assertEqual(view['candidates']['H124']['element'], 'Dark')
        self.assertTrue(view['candidates']['H124']['roleOwned'])
        self.assertFalse(view['candidates']['H170']['roleOwned'])
        self.assertEqual((view['locked'], view['guaranteedCount'], self.quest['Count']), (False, 1, 1))
        after = self.draw(['H170'])
        self.assertEqual((after['completed'], after['guaranteedCount'], after['balances']['6']), (1, 2, 0))
        self.assertEqual(after['results'][0]['id'], 'A0046')
        self.assertEqual(after['milestones'][0]['count'], 2)
        self.assertEqual([data['Record']['SummonRoleIDs'] for route, data in self.client.calls if route == DRAW],
                         [['H124'], ['H170']])

    def test_no_draw_with_empty_or_stale_target_or_artifact_stop(self):
        with self.assertRaises(gacha.GameError):
            self.draw([])
        gacha.record(self.state, POOL)['SummonRoleIDs'] = ['H170']
        with self.assertRaises(gacha.GameError):
            self.draw(['H124'])
        with self.assertRaises(gacha.GameError):
            self.draw(['H170'], stopArtifact=True)
        self.assertFalse(self.client.calls)

    def test_confirming_current_target_is_idempotent(self):
        gacha.record(self.state, POOL)['SummonRoleIDs'] = ['H170']
        self.choose('H170', ['H170'])
        self.assertFalse(self.client.calls)

    def test_invalid_or_stale_target_change_sends_no_request(self):
        gacha.record(self.state, POOL)['SummonRoleIDs'] = ['H124']
        for role, expected, remove in [('H170', [], False), ('H999', ['H124'], False), ('H124', ['H124'], True)]:
            with self.subTest(role=role, expected=expected, remove=remove), self.assertRaises(gacha.GameError):
                self.manager.change_selection(self.acc, POOL, role, expected, remove)
        self.assertFalse(self.client.calls)

    def test_mismatched_selection_response_blocks_further_spending(self):
        saved = gacha.record(self.state, POOL)
        saved.update(SummonRoleIDs=['H124'], BuyCount=19, GuaranteedCount=3)
        for change in [{'SummonRoleIDs': []}, {'BuyCount': 0}, {'GuaranteedCount': 0}, {'StaticID': 'OtherPool'}]:
            self.acc.state_revision += 1
            response = {'CommodityRecord': {**saved, 'SummonRoleIDs': ['H170'], **change}}
            with self.subTest(change=change), patch.object(self.client, 'call', return_value=response) as select:
                with self.assertRaises(gacha.GameError):
                    self.choose('H170', ['H124'])
                self.assertTrue(self.manager.blocked(self.acc))
                with self.assertRaises(gacha.GameError):
                    self.draw(['H124'])
                self.assertEqual(select.call_count, 1)

    def test_target_disappearing_in_draw_response_pauses_before_second_draw(self):
        gacha.record(self.state, POOL)['SummonRoleIDs'] = ['H124']

        def changed(response, payload):
            response = self.draw_reply(response, payload)
            response['CommodityRecord']['SummonRoleIDs'] = ['H170']
            return response

        self.client.transform = changed
        job = self.draw(['H124'], count=2)
        self.assertEqual((job['state'], job['completed'], job['blocked']), ('uncertain', 0, True))
        self.assertEqual(len(self.client.calls), 1)

    def test_target_changed_between_confirmed_draws_requires_a_new_start(self):
        gacha.record(self.state, POOL)['SummonRoleIDs'] = ['H124']
        self.client.transform = self.draw_reply
        current_log = self.acc.push_log

        def update_target_after_draw(result, prefix=''):
            if result['id'] == 'gacha' and result.get('ok'):
                gacha.record(self.state, POOL)['SummonRoleIDs'] = ['H170']
            current_log(result, prefix)

        with patch.object(self.acc, 'push_log', side_effect=update_target_after_draw):
            job = self.draw(['H124'], count=2)
        self.assertEqual((job['completed'], job['spent'], job['blocked']), (1, 50, False))
        self.assertEqual(len(self.client.calls), 1)

    def test_stop_only_at_selected_role(self):
        gacha.record(self.state, POOL)['SummonRoleIDs'] = ['H170']
        drops = iter(['H124', 'H170'])
        self.client.transform = lambda response, payload: self.draw_reply(response, payload, next(drops))
        job = self.draw(['H170'], count=3, stopRole=True)
        self.assertEqual((job['state'], job['completed'], job['spent']), ('done', 2, 100))
        self.assertEqual([row['id'] for row in job['results']], ['H124', 'H170'])
        self.assertEqual(job['guaranteedCount'], 0)
