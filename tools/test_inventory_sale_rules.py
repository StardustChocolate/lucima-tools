"""Regression coverage for inventory previews and duplicate reserves."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import inventory_sale
from backend.game_client import GameError


def role(key, sid='H068', **overrides):
    return {'_id': {'$oid': key}, 'StaticID': sid, 'Exp': 0, 'LV': 1, 'Star': 3,
            'AwakenLV': 0, 'AwakenValue': 0, 'ImprintLV': 0, 'Locks': [], 'IsLock': False,
            'IsFavorite': False, 'IsDispatched': False, 'IsSelfImprint': False, 'IsSelfImprintOpen': False,
            'Skills': {'Skills': [{'Level': 1}]}, **overrides}


def artifact(key, sid='A0038', **overrides):
    return {'_id': key, 'StaticID': sid, 'Exp': 0, 'LV': 0, 'Enhance': 0, 'IsLock': False, **overrides}


class InventorySaleRulesTests(unittest.TestCase):
    def setUp(self):
        self.state = {'Artifacts': {'Datas': []}, 'EquipmentContainer': {'Datas': []},
                      'RoleDataContainer': {'Roles': []}}
        self.client = SimpleNamespace(account_state=self.state, _inventory_sale_pending=set())
        self.roles = self.state['RoleDataContainer']['Roles']
        self.artifacts = self.state['Artifacts']['Datas']

    def preview(self, kind, **rule):
        return inventory_sale.preview(self.client, kind, {'stars': [3, 4, 5], **rule})

    def test_all_protected_roles_count_toward_reserve(self):
        cases = ({'IsFavorite': True}, {'IsDispatched': True}, {'Locks': ['Leader']}, {'IsLock': True},
                 {'LV': 2}, {'Exp': 1}, {'AwakenLV': 1}, {'AwakenValue': 1}, {'ImprintLV': 1},
                 {'Star': 4}, {'IsSelfImprintOpen': True}, {'IsSelfImprint': True},
                 {'Skills': {'Skills': [{'Level': 2}]}}, {'Skills': {}})
        for case in cases:
            with self.subTest(case=case):
                self.roles[:] = [role('r1'), role('r2', **case)]
                result = self.preview('role', smartKeepSSS=False)
                self.assertEqual(result['ids'], ['r1'])
                self.assertEqual(result['groups'][0]['kept'], 1)

    def test_occupied_roles_protected_separately_from_lock_flags(self):
        self.roles.extend(role(f'r{i}') for i in range(6))
        self.artifacts.append(artifact('a', EquipRole={'$oid': 'r4'}))
        self.state['EquipmentContainer']['Datas'].append({'EquipRole': 'r1'})
        self.state['Teams'] = {'Settings': [{'TeamSetting': {'RolePosMap': {'r2': 0}}}],
                               'PVPDefendTeam': {'TeamSetting': {'RolePosMap': {'r3': 1}}}}
        for old_selection in (['Ice'], ['Fire'], []):
            self.assertEqual(self.preview('role', elements=old_selection, smartKeepSSS=False)['ids'], ['r5', 'r0'])

    def test_unknown_blocked_and_wrong_star_instances_are_not_sold(self):
        for sid in ('H036', 'Unknown'):
            self.roles.extend((role(f'{sid}1', sid, Star=5), role(f'{sid}2', sid, Star=5)))
        self.roles.extend((role('r1', 'H032', Star=4), role('r2', 'H032', Star=4)))
        self.assertEqual(self.preview('role', stars=[3])['count'], 0)
        self.assertEqual(self.preview('role', smartKeepSSS=False)['ids'], ['r2'])
        self.artifacts.extend((artifact('a1', 'A0037'), artifact('a2', 'A0037')))
        self.assertEqual(self.preview('artifact')['count'], 0)

    def test_settled_trades_agree_with_native_quotes(self):
        self.roles.extend(role(str(key).zfill(2)) for key in range(11))
        self.artifacts.extend(artifact(str(key)) for key in range(5))
        self.assertEqual([(r['staticID'], r['count']) for r in self.preview('role', smartKeepSSS=False)['rewards']],
                         [('1', 4800), ('22', 10), ('104', 40)])
        self.assertEqual([(r['staticID'], r['count']) for r in self.preview('artifact', smartKeepMax=False)['rewards']],
                         [('1', 8400), ('23', 4)])

    def test_five_stars_always_excluded_and_event_bonds_return_only_gold(self):
        for sid in ('H001', 'H019'):
            self.roles.extend(role(f'{sid}{n}', sid, Star=5) for n in range(2))
        self.artifacts.extend(artifact(str(n), 'A0001') for n in range(2))
        self.assertEqual(self.preview('role', smartKeepSSS=False)['count'], 0)
        self.assertEqual(self.preview('artifact')['count'], 0)
        refs = deepcopy(inventory_sale.catalog())
        refs['artifact']['A0038']['activity'] = True
        self.artifacts.extend(artifact(f'b{n}') for n in range(2))
        with patch.object(inventory_sale, 'catalog', return_value=refs):
            self.assertEqual([(r['staticID'], r['count']) for r in self.preview('artifact', smartKeepMax=False)['rewards']],
                             [('1', 2100)])

    def test_smart_sss_reserves_enough_donors_for_the_best_owned_role(self):
        # D/C/B/A/S/SS/SSS = levels 1–7. B requires four more ordinary copies.
        for sid, star, imprint, donors, expected in (
                ('H068', 3, 3, 5, 1), ('H032', 4, 3, 5, 1),
                ('H068', 3, 7, 4, 4), ('H032', 4, 6, 2, 1),
                ('H068', 3, 2, 3, 0)):
            with self.subTest(star=star, imprint=imprint):
                self.roles[:] = [role('base', sid, Star=star, ImprintLV=imprint, IsLock=True),
                                 *(role(f'r{n}', sid, Star=star) for n in range(donors))]
                result = self.preview('role')
                self.assertEqual(result['count'], expected)
                self.assertNotIn('base', result['ids'])

    def test_untrained_sss_targets_reserve_base_and_use_the_original_star_floor(self):
        for sid, star, keep in (('H068', 3, 8), ('H032', 4, 7)):
            with self.subTest(star=star):
                self.roles[:] = [role(f'r{n}', sid, Star=star) for n in range(9)]
                self.assertEqual(self.preview('role')['count'], 9 - keep)
                self.assertEqual(self.preview('role', smartKeepSSS=False, keep=99)['count'], 8)

    def test_promoted_role_is_an_sss_target_and_protected_roles_never_count_as_donors(self):
        self.roles.extend((role('B', Star=6, LV=60, ImprintLV=3), role('D', ImprintLV=1),
                           role('locked', IsLock=True), role('in-team', Locks=['Support'])))
        self.roles.extend(role(f'r{n}') for n in range(5))
        self.assertEqual(self.preview('role')['ids'], ['r4'])
        self.client._inventory_sale_pending.add('B')
        self.assertEqual(self.preview('role')['count'], 0)

    def test_drop_scope_uses_full_stock_but_can_only_sell_new_instances(self):
        self.roles.extend((role('B', ImprintLV=3), *(role(f'r{n}') for n in range(5))))
        self.artifacts.extend(artifact(f'a{n}') for n in range(7))
        for kind, rule, new_id in (('role', {'stars': [3]}, 'r0'), ('artifact', {'stars': [3]}, 'a0')):
            with self.subTest(kind=kind):
                result = inventory_sale.preview(self.client, kind, rule, only={new_id, 'missing'})
                self.assertEqual(result['ids'], [new_id])
                self.assertEqual(inventory_sale.preview(self.client, kind, rule, only=set())['count'], 0)

    def test_pending_or_duplicate_ids_do_not_count_as_reserves(self):
        self.artifacts.extend((artifact('a1'), artifact('a2'), artifact('a3'), artifact('a3'), artifact('a4')))
        self.client._inventory_sale_pending.add('a1')
        result = self.preview('artifact', smartKeepMax=False)
        self.assertEqual(result['ids'], ['a4'])
        self.assertEqual(result['groups'][0]['owned'], 2)
        self.assertEqual(self.preview('artifact')['count'], 0)

    def test_protected_bonds_never_enter_sale_list(self):
        self.artifacts.extend((artifact('a0'), artifact('a1', EquipRole='r'), artifact('a2', IsLock=True),
                               artifact('a3', LV=1), artifact('a4', Exp=10), artifact('a5', Enhance=1)))
        self.assertEqual(self.preview('artifact', smartKeepMax=False, keep=50)['ids'], ['a0'])
        self.assertEqual(inventory_sale.preview(self.client, 'artifact', {})['count'], 0)
        for invalid in ({'smartKeepMax': 0}, {'protectedArtifacts': None}, {'protectedArtifacts': ['unlisted']}):
            with self.subTest(invalid=invalid), self.assertRaises(GameError):
                self.preview('artifact', **invalid)
        for rule in ({'smartKeepSSS': 'false'}, {'stars': [True]}, {'stars': ['3']}):
            with self.subTest(rule=rule), self.assertRaises(GameError):
                self.preview('role', **rule)

    def test_default_stars_and_explicit_empty_selection(self):
        for sid, star in [('H068', 3), ('H032', 4), ('H001', 5)]:
            self.roles.extend(role(f'{sid}{i}', sid, Star=star, ImprintLV=7 if i == 0 else 0) for i in range(2))
        for sid in ['A0038', 'A0022', 'A0001']:
            self.artifacts.extend(artifact(f'{sid}{i}', sid, Enhance=5 if i == 0 else 0) for i in range(2))
        for kind, rule, ids in (('role', {}, ['H0681', 'H0321']),
                                ('artifact', {'protectedArtifacts': []}, ['A00381', 'A00221'])):
            self.assertEqual(inventory_sale.preview(self.client, kind, rule)['ids'], ids)
            self.assertEqual(inventory_sale.preview(self.client, kind, {**rule, 'stars': []})['ids'], [])

    def test_smart_bond_reserve_counts_all_inherited_copies(self):
        for upgraded, ordinary, expected in (([], 8, 2), ([2], 4, 1), ([1, 2], 3, 2),
                                             ([2, 2], 2, 2), ([5], 3, 3), ([1, 1], 1, 0)):
            with self.subTest(upgraded=upgraded, ordinary=ordinary):
                self.artifacts[:] = [artifact(f'up{i}', Enhance=n) for i, n in enumerate(upgraded)]
                self.artifacts.extend(artifact(f'copy{i}') for i in range(ordinary))
                result = self.preview('artifact')
                self.assertEqual(result['count'], expected)
                self.assertTrue(all(key.startswith('copy') for key in result['ids']))

    def test_locked_and_worn_bonds_can_be_base_but_cannot_both_be_materials(self):
        self.artifacts.extend((artifact('worn', EquipRole='owner', Enhance=1),
                               artifact('locked', IsLock=True, Enhance=2),
                               artifact('up1', Enhance=1), artifact('fresh1'), artifact('fresh2')))
        self.assertEqual(self.preview('artifact')['ids'], ['fresh2'])
        self.client._inventory_sale_pending = {'up1'}
        self.assertEqual(self.preview('artifact')['count'], 0)

    def test_special_bonds_are_excluded_even_with_full_breakthrough(self):
        for sid in ('A0022', 'A0019', 'Carnival006', 'Carnival012'):
            self.artifacts.extend((artifact(sid + 'base', sid, Enhance=5), artifact(sid + 'new', sid)))
        self.assertEqual(self.preview('artifact')['ids'], ['A0019new'])
        self.assertEqual(self.preview('artifact', smartKeepMax=False)['ids'], ['A0019new'])
        for selected, expected in [
            ([], ['A0019new', 'A0022new']),
            (['A0022'], ['A0019new']),
            (['A0019'], ['A0022new']),
            (['A0022', 'A0019'], []),
            (['A0022', 'Carnival006', 'Carnival012'], ['A0019new']),
            (['Carnival012'], ['A0019new', 'A0022new']),
        ]:
            with self.subTest(selected=selected):
                self.assertEqual(self.preview('artifact', protectedArtifacts=selected)['ids'], expected)

    def test_empty_bond_container_on_a_new_account(self):
        self.state['Artifacts'] = {}
        self.roles.extend([role('r1'), role('r2')])
        self.assertEqual(self.preview('artifact')['count'], 0)
        self.assertEqual(self.preview('role', smartKeepSSS=False)['ids'], ['r2'])
        del self.state['Artifacts']
        with self.assertRaises(GameError):
            self.preview('role')


if __name__ == '__main__':
    unittest.main()
