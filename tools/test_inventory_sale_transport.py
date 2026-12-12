"""Offline regression tests for instance sales and inventory settlements."""
from copy import deepcopy
import unittest
from unittest.mock import Mock

from backend.game_client import GameClient, GameMessage, InventorySaleError


class InventorySaleTransportTests(unittest.TestCase):
    def setUp(self):
        self.client = GameClient.__new__(GameClient)
        self.client.aid, self.client.session_id = 'aid', 'session'
        self.art = {'_id': {'$oid': 'a1'}, 'StaticID': 'A0038', 'Exp': 0, 'LV': 0,
                    'Enhance': 0, 'IsLock': False, 'IsNew': True}
        self.state = {
            'RoleDataContainer': {'Roles': [
                {'_id': {'$oid': key}, 'StaticID': 'H', 'IsLock': False} for key in ('r1', 'r2')]},
            'Artifacts': {'Datas': [deepcopy(self.art)]},
            'CollectBook': {'Datas': []},
        }
        self.client._replace_account_state(self.state)

    def reply(self, result):
        def call(route, payload):
            self.client._apply_now_items(result)
            return result
        self.client.call = Mock(side_effect=call)

    def test_role_and_artifact_sale_apply_confirmed_costs_and_absolute_balances(self):
        self.reply({'RemoveRoleIDs': ['r1', 'r2'], 'Drop': {'Items': [
            {'Item': {'StaticID': '1', 'Count': 960}, 'NowItem': {'StaticID': '1', 'Count': 10000}}]}})
        self.client.sell_roles(['r2', 'r1'])
        self.assertEqual(self.state['RoleDataContainer']['Roles'], [])
        self.client.call.assert_called_once_with('RoleHandler.SellRoles', {
            'AID': 'aid', 'SessionID': 'session', 'RoleIDs': ['r2', 'r1']})
        self.assertEqual(self.state['ItemContainer']['Items'], [{'StaticID': '1', 'Count': 10000}])

        self.reply({'CostItems': [{'DropIndex': 0, 'DropID': '', 'Artifact': self.art}]})
        self.client.sell_artifacts(['a1'])
        self.client.call.assert_called_once_with('ArtifactHandler.SellArtifacts', {
            'AID': 'aid', 'SessionID': 'session', 'CostItems': [{'DropIndex': 0, 'DropID': '',
                'Artifact': {**self.art, '_id': 'a1', 'IsNew': 1, 'IsLock': 0}}]})
        artifact = self.client.call.call_args.args[1]['CostItems'][0]['Artifact']
        self.assertIs(type(artifact['IsNew']), int)
        self.assertEqual(self.state['Artifacts']['Datas'], [])

    def test_real_batch_drops_merge_and_virtual_drops_remain_outside_inventory(self):
        body = {'Results': [
            {'Drop': {'Items': [{'RoleData': {'_id': 'r3', 'StaticID': 'H3'}},
                                {'Artifact': {'_id': 'a2', 'StaticID': 'A2', 'Exp': 0}}]},
             'VirtualDrop': {'Items': [{'RoleData': {'_id': 'r4', 'StaticID': 'H4'}},
                                       {'Artifact': {'_id': 'a3', 'StaticID': 'A3'}}]}},
            {'Roles': [{'_id': {'$oid': 'r1'}, 'IsDispatched': True}],
             'NewArtifact': {'_id': {'$oid': 'a2'}, 'EquipRole': 'r1'},
             'NewEquips': [{'_id': {'$oid': 'e1'}, 'EquipRole': 'r1'}]},
        ]}
        for _ in range(2):
            self.client._apply_now_items(body)
        roles = self.state['RoleDataContainer']['Roles']
        self.assertEqual([r['StaticID'] for r in roles], ['H', 'H', 'H3'])
        self.assertTrue(roles[0]['IsDispatched'])
        self.assertEqual([r['StaticID'] for r in self.state['Artifacts']['Datas']], ['A0038', 'A2'])
        self.assertEqual(self.state['Artifacts']['Datas'][1]['EquipRole'], 'r1')
        self.assertEqual(self.state['EquipmentContainer']['Datas'][0]['EquipRole'], 'r1')
        self.assertIn({'Type': 'Artifact', 'StaticID': 'A3'}, self.state['CollectBook']['Datas'])

    def test_only_unconfirmed_ids_stay_pending_until_next_full_login(self):
        self.reply({'RemoveRoleIDs': ['r1']})
        with self.assertRaises(InventorySaleError) as error:
            self.client.sell_roles(['r1', 'r2'])
        self.assertEqual(error.exception.confirmed_count, 1)
        self.assertEqual(self.client._inventory_sale_pending, {'r2'})
        with self.assertRaises(InventorySaleError):
            self.client.sell_roles(['r2'])
        self.assertEqual(self.client.call.call_count, 1)
        self.client._replace_account_state(deepcopy(self.state))
        self.assertFalse(self.client._inventory_sale_pending)
        self.reply({'RemoveRoleIDs': ['r2']})
        self.client.sell_roles(['r2'])

    def test_explicit_rejection_releases_batch_and_unknown_response_blocks_retry(self):
        self.client.call = Mock(side_effect=GameMessage('Denied'))
        with self.assertRaisesRegex(InventorySaleError, 'Denied'):
            self.client.sell_artifacts(['a1'])
        self.assertFalse(self.client._inventory_sale_pending)
        self.client.call.side_effect = TimeoutError()
        with self.assertRaises(InventorySaleError):
            self.client.sell_artifacts(['a1'])
        self.assertEqual(self.client._inventory_sale_pending, {'a1'})

    def test_missing_or_duplicate_instances_and_oversized_role_batch_never_submit(self):
        self.client.call = Mock()
        for ids in ([], ['r1', 'missing'], ['r1', 'r1'], list(map(str, range(13)))):
            with self.subTest(ids=ids), self.assertRaises(InventorySaleError):
                self.client.sell_roles(ids)
        self.client.call.assert_not_called()
