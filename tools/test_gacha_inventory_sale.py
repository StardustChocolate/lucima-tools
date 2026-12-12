"""Run complete summon jobs with local draw and inventory-sale settlements."""
from copy import deepcopy

from backend import gacha
from tools.test_gacha import GachaTestCase
from tools.test_inventory_sale_rules import artifact, role


class SummonInventorySaleTests(GachaTestCase):
    def setUp(self):
        super().setUp()
        self.client = self.acc.client
        self.state = self.client.account_state
        self.state.update(RoleDataContainer={'Roles': []}, Artifacts={'Datas': []},
                          EquipmentContainer={'Datas': []})
        self.draw = self.client.call
        self.sale_calls = []

    def install_draw(self, field, obj, *, virtual=False, fail_sale=False):
        draw_count = 0

        def call(route, data):
            nonlocal draw_count
            if route == 'StoreHandler.BuyCommodity':
                response = self.draw(route, data)
                copy = obj(draw_count) if callable(obj) else deepcopy(obj)
                draw_count += 1
                response['Drop']['Items'] = []
                response['VirtualDrop'] = {}
                response['VirtualDrop' if virtual else 'Drop']['Items'] = [{field: copy}]
                return response
            if route == 'RoleHandler.SellRoles':
                ids = data['RoleIDs']
                response = {'RemoveRoleIDs': ids}
            else:
                self.assertEqual(route, 'ArtifactHandler.SellArtifacts')
                ids = [entry['Artifact']['_id'] for entry in data['CostItems']]
                response = {'CostItems': data['CostItems']}
            self.sale_calls.append((route, ids))
            if fail_sale:
                raise TimeoutError('分解超时')
            self.client._apply_now_items(response)
            return response

        self.client.call = call

    def test_role_sale_uses_new_instance_even_with_old_surplus(self):
        self.state['RoleDataContainer']['Roles'] = [role('old-1'), role('old-2'), role('old-3')]
        self.install_draw('RoleData', lambda n: role('new-' + str(n)))
        job = self.start(count=2, autoSellRoles=True,
                         roleSaleRule={'elements': [], 'smartKeepSSS': False})
        self.assertEqual((job['state'], job['completed'], job['spent']), ('done', 2, 10))
        self.assertEqual(self.sale_calls, [('RoleHandler.SellRoles', ['new-0']), ('RoleHandler.SellRoles', ['new-1'])])
        self.assertEqual([gacha.record_id(r) for r in self.state['RoleDataContainer']['Roles']],
                         ['old-1', 'old-2', 'old-3'])

    def test_artifact_sale_keeps_first_draw_and_stops_after_unknown_sale(self):
        self.install_draw('Artifact', lambda n: artifact('a' + str(n)), fail_sale=True)
        job = self.start(count=3, autoSellArtifacts=True, artifactSaleRule={'smartKeepMax': False})
        self.assertEqual((job['state'], job['completed'], job['spent']), ('failed', 2, 10))
        self.assertEqual(self.sale_calls, [('ArtifactHandler.SellArtifacts', ['a1'])])
        self.assertFalse(job['blocked'])
        self.assertIn('第 2 抽已完成', job['message'])
        self.assertEqual(self.client._inventory_sale_pending, {'a1'})

    def test_virtual_existing_and_five_star_results_are_kept(self):
        for sid, virtual, existing in (('A0038', True, False), ('A0038', False, True), ('A0001', False, False)):
            with self.subTest(sid=sid, virtual=virtual, existing=existing):
                obj = artifact('drawn', sid)
                self.state['Artifacts']['Datas'] = [artifact('old', sid)]
                if existing:
                    self.state['Artifacts']['Datas'].append(obj)
                self.install_draw('Artifact', obj, virtual=virtual)
                job = self.start(count=1, autoSellArtifacts=True,
                                 artifactSaleRule={'stars': [3, 4, 5], 'smartKeepMax': False})
                self.assertEqual(job['completed'], 1)
                self.assertEqual(self.sale_calls, [])

    def test_disabled_kind_and_smart_reserve_leave_the_copy_in_inventory(self):
        self.state['RoleDataContainer']['Roles'] = [role('base', ImprintLV=3), role('old-1'), role('old-2')]
        self.install_draw('RoleData', lambda n: role(str(n)))
        self.assertEqual(self.start(count=1, autoSellArtifacts=True, artifactSaleRule={'stars': [3]})['completed'], 1)
        # The next draw is the fourth material the B base still needs; only the one after it is surplus.
        self.assertEqual(self.start(count=2, autoSellRoles=True, roleSaleRule={'stars': [3], 'smartKeepSSS': True})['completed'], 2)
        self.assertEqual(self.sale_calls, [('RoleHandler.SellRoles', ['2'])])
        self.assertEqual(len(self.state['RoleDataContainer']['Roles']), 5)

    def test_invalid_enabled_rule_is_rejected_before_spending(self):
        job = self.start(count=1, autoSellArtifacts=True, artifactSaleRule={'stars': ['3']})
        self.assertEqual(job['completed'], 0)
        self.assertFalse(self.client.calls)

    def test_bond_draw_uses_breakthroughs_from_both_existing_cards(self):
        self.state['Artifacts']['Datas'] = [artifact('old-1', Enhance=2), artifact('old-2', Enhance=1)]
        self.install_draw('Artifact', lambda n: artifact('new-' + str(n)))
        job = self.start(count=2, autoSellArtifacts=True, artifactSaleRule={})
        self.assertEqual((job['state'], job['completed']), ('done', 2))
        self.assertEqual(self.sale_calls, [('ArtifactHandler.SellArtifacts', ['new-1'])])
        self.assertEqual([gacha.record_id(a) for a in self.state['Artifacts']['Datas']], ['old-1', 'old-2', 'new-0'])

    def test_bond_draw_respects_deselection_and_intrinsically_unsellable_cards(self):
        cards = ['A0022', 'A0019', 'Carnival006', 'Carnival012']
        self.state['Artifacts']['Datas'] = [artifact('old-' + sid, sid, Enhance=5) for sid in cards]
        self.install_draw('Artifact', lambda n: artifact('new-' + str(n), cards[n % len(cards)]))
        self.assertEqual(self.start(count=4, autoSellArtifacts=True, artifactSaleRule={})['completed'], 4)
        self.assertEqual(self.sale_calls, [('ArtifactHandler.SellArtifacts', ['new-1'])])
        self.assertEqual(self.start(count=4, autoSellArtifacts=True,
                                    artifactSaleRule={'protectedArtifacts': []})['completed'], 4)
        self.assertEqual(self.sale_calls, [('ArtifactHandler.SellArtifacts', ['new-1']),
                                          ('ArtifactHandler.SellArtifacts', ['new-4']),
                                          ('ArtifactHandler.SellArtifacts', ['new-5'])])
