"""Local replays only: no login, purchase, or remote game requests."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import patch

from backend import runtime_data, summon_history as history
from backend.game_client import GameError

POOLS = {
    'NormalSummon': {'id': 'NormalSummon', 'category': 'normal', 'name': '常规招募', 'guarantee': 180},
    'GalaxySummon': {'id': 'GalaxySummon', 'category': 'galaxy', 'name': '银河招募', 'guarantee': 0},
    'MysticSummon': {'id': 'MysticSummon', 'category': 'mystic', 'name': '神秘招募', 'guarantee': 200},
    'UpOld': {'id': 'UpOld', 'category': 'up', 'name': '往期 UP', 'guarantee': 120},
    'UpCurrent': {'id': 'UpCurrent', 'category': 'up', 'name': '当期 UP', 'guarantee': 120},
    'UpUnused': {'id': 'UpUnused', 'category': 'up', 'name': '未参与', 'guarantee': 120},
}


def response(sids, *, start=0, stamp=1700000000000, prefix=''):
    # Some multi-draw rows share a timestamp. IDs intentionally do not encode order.
    rows = [{'_id': {'$oid': prefix + str(start + i)}, 'StaticID': sid,
             'Time': {'$date': stamp}} for i, sid in enumerate(sids)]
    return {'Logs': list(reversed(rows)), 'Utc': '1700000000'}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = history.HistoryStore(self.root)
        self.service = history.HistoryService(self.store)
        self.enterContext(patch.object(history, 'history_pools', return_value=deepcopy(POOLS)))
        self.enterContext(patch.object(history.gacha, 'options', return_value=[POOLS['UpCurrent']]))
        self.enterContext(patch.object(history.gacha.manager, 'status', return_value={'running': False}))
        self.enterContext(patch('backend.updater.service.is_installing', return_value=False))
        self.enterContext(patch('backend.maintenance.service.active', False))
        self.enterContext(patch.object(history.gacha, 'star_index', return_value={'H1': 5, 'H3': 3, 'A1': 5, 'A3': 3}))
        original = history.resources.read_json
        self.enterContext(patch.object(history.resources, 'read_json', side_effect=lambda path, default=None:
            {'tables': {'Role': {'H1': {}, 'H3': {}}, 'Artifact': {'A1': {}, 'A3': {}}}}
            if path == 'assets/abyss_battle_static.json' else
            {'H1': '角色一', 'A1': '羁绊一'} if path == 'backend/item_names.json' else original(path, default)))
        self.acc = self.account()

    def account(self, email='first', aid='player'):
        client = SimpleNamespace(aid=aid, account_state={'StoreRecordContainer': {'Records': [
            {'Store': 'Summon', 'StaticID': 'UpOld'}]}}, is_connected=lambda: True)
        client._auth_data = lambda data: {'AID': aid, 'SessionID': 'test-session', **data}
        client.calls, client.error = [], None
        def call(route, data):
            client.calls.append((route, data))
            if client.error:
                raise client.error
            return {'Utc': '1700000000'}
        client.call = call
        return SimpleNamespace(email=email, client=client, state_revision=1, lock=threading.Lock(),
                               _stop=threading.Event(), _wake=threading.Event(),
                               daily_state_current=lambda: True, summon_history_sync=history.new_sync())

    def finish(self, acc=None):
        acc = acc or self.acc
        for _ in range(20):
            self.service.step(acc)
            if acc.summon_history_sync['phase'] not in {'pending', 'syncing'}:
                return
        self.fail('history failed to finish')

    def record_batch(self, sids, stamp, *, pool=None, count=None):
        pool = pool or POOLS['NormalSummon']
        count = len(sids) if count is None else count
        record = {'_id': {'$oid': 'summon-record'}, 'Store': 'Summon', 'StaticID': pool['id'],
                  'BuyCount': 0, 'FreeBuyCount': count, 'LastBuyTime': {'$date': stamp}}
        items = [{'RoleData' if sid.startswith('H') else 'Artifact': {
            'StaticID': sid, '_id': {'$oid': f'instance-{stamp}-{index}'}}} for index, sid in enumerate(sids)]
        found = [{'id': sid, 'kind': 'role' if sid.startswith('H') else 'artifact'} for sid in sids]
        self.service.record_confirmed(self.acc, pool, {'CommodityRecord': record, 'Drop': {'Items': items}}, found)

    def test_confirmed_ten_pull_survives_restart_and_replay_before_and_after_official_sync(self):
        stamp = 1700000000000
        sids = ['H3', 'H3', 'A1', 'A3', 'A3', 'H1', 'H3', 'A3', 'A3', 'H3']
        key = history.account_key(self.acc)
        initial_revision = self.service.revision(self.acc)
        self.record_batch(sids, stamp)
        local = self.service.snapshot(self.acc)
        self.assertEqual(local['summary'][0]['total'], 10)
        self.assertIsNone(local['lastSync'])
        self.assertGreater(local['gachaHistoryRevision'], initial_revision)
        self.service = history.HistoryService(history.HistoryStore(self.root))
        self.record_batch(sids, stamp)
        self.assertEqual([row['sid'] for row in self.store.read(key)[1]], sids)
        # The two drop lists can present the ten results in a different order.
        official = sids[:2] + sids[4:7] + sids[2:4] + sids[7:]
        packet = response(official, stamp=stamp + 86, prefix='server')
        # An identical card drawn outside the app follows this batch.
        packet['Logs'][:0] = response(['H3'], stamp=stamp + 650, prefix='outside')['Logs']
        self.store.merge(key, POOLS['NormalSummon'], packet)
        self.record_batch(sids, stamp)
        self.store.merge(key, POOLS['NormalSummon'], packet)
        draws = self.store.read(key)[1]
        self.assertEqual([row['id'] for row in draws], [f'server{i}' for i in range(10)] + ['outside0'])
        self.assertEqual([row['sid'] for row in draws], official + ['H3'])
        self.assertEqual(self.acc.client.calls, [])

    def test_official_window_ending_inside_ten_pull_preserves_unreturned_draws(self):
        stamp = 1700000000000
        pool = POOLS['NormalSummon']
        sids = ['H1', 'H3', 'A3', 'A1', 'H3', 'A3', 'A1', 'A3', 'H3', 'H3']
        self.record_batch(sids, stamp)
        key = history.account_key(self.acc)
        partial = response(sids[-3:], start=7, stamp=stamp + 55, prefix='official')
        self.store.merge(key, pool, partial)
        self.store.merge(key, pool, partial)
        draws = self.store.read(key)[1]
        self.assertCountEqual([row['sid'] for row in draws], sids)
        self.assertTrue({'official7', 'official8', 'official9'} <= {row['id'] for row in draws})
        self.store.merge(key, pool, response(sids, stamp=stamp + 55, prefix='official'))
        self.assertEqual([row['id'] for row in self.store.read(key)[1]], [f'official{i}' for i in range(10)])

    def test_two_fast_identical_draws_do_not_consume_an_external_draw(self):
        stamp = 1700000000120
        for i in range(2):
            self.record_batch(['H3'], stamp + 325 * i, count=i + 1)
        # All three copies arrived in the same second. The first was drawn outside the app.
        packet = response(['H3'], stamp=stamp + 401, prefix='second')
        packet['Logs'] += response(['H3'], stamp=stamp + 61, prefix='first')['Logs']
        packet['Logs'] += response(['H3'], stamp=stamp - 45, prefix='external')['Logs']
        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['NormalSummon'], packet)
        self.assertEqual([row['id'] for row in self.store.read(key)[1]], ['external0', 'first0', 'second0'])

    def test_selected_mystic_draw_joins_shared_history_and_is_isolated_by_account(self):
        stamp = 1700000000000
        pool = {'id': 'RotatingMystic', 'selectionMode': 'mystic', 'category': 'mystic'}
        self.record_batch(['H1'], stamp, pool=pool)
        snapshot = self.service.snapshot(self.acc, 'mystic')
        self.assertEqual({row['poolId'] for row in snapshot['rows']}, {'MysticSummon'})
        self.assertEqual(self.service.snapshot(self.account(aid='other'), 'mystic')['rowCount'], 0)
        self.store.merge(history.account_key(self.acc), POOLS['MysticSummon'], response(['H1'], stamp=stamp + 48))
        self.assertEqual([row['id'] for row in self.service.snapshot(self.acc, 'mystic')['rows']
                          if not row['pending']], ['0'])

    def test_sync_revision_advances_on_progress_failure_and_relogin(self):
        def revision():
            return self.service.snapshot(self.acc)['gachaHistoryRevision']
        before = revision()
        self.service.step(self.acc)
        progress = revision()
        self.assertGreater(progress, before)
        self.acc.client.error = TimeoutError('offline')
        self.service.step(self.acc)
        failed = revision()
        self.assertGreater(failed, progress)
        self.assertEqual(revision(), failed)
        self.service.request(self.acc, login=True)
        self.assertGreater(revision(), failed)

    def test_dedup_and_restart_keep_all_old_records_including_same_timestamp(self):
        key = history.account_key(self.acc)
        self.assertEqual(self.store.merge(key, POOLS['NormalSummon'], response(['H3', 'A1', 'H1'])), 3)
        self.assertEqual(self.store.merge(key, POOLS['NormalSummon'], response(['H3', 'A1', 'H1'])), 0)
        self.assertEqual(self.store.merge(key, POOLS['NormalSummon'], response(['A1', 'H1', 'A3'], start=1)), 1)
        reloaded = history.HistoryStore(self.root)
        _, draws, _ = reloaded.read(key)
        self.assertEqual([r['id'] for r in draws], ['0', '1', '2', '3'])
        self.store.merge(key, POOLS['NormalSummon'], {'Utc': '1700000000'})
        self.assertEqual(len(reloaded.read(key)[1]), 4)

    def test_server_order_is_preserved_instead_of_sorting_ids(self):
        sample = response(['H1', 'A1', 'H3'])
        for row, oid in zip(sample['Logs'], ['a', 'z', 'b']):
            row['_id']['$oid'] = oid
        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['NormalSummon'], sample)
        self.assertEqual([r['id'] for r in self.store.read(key)[1]], ['b', 'z', 'a'])

    def test_role_and_artifact_intervals_reset_independently(self):
        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['NormalSummon'], response(['H3', 'A1', 'H3', 'H1', 'A3', 'H1', 'A1', 'H3']))
        roles = self.service.snapshot(self.acc)
        self.assertEqual([(r['pending'], r['count']) for r in roles['rows']], [(True, 2), (False, 2), (False, 4)])
        artifacts = self.service.snapshot(self.acc, kind='artifact')
        self.assertEqual([(r['pending'], r['count']) for r in artifacts['rows']], [(True, 1), (False, 5), (False, 2)])
        self.assertEqual(roles['summary'][0], {'id': 'normal', 'name': '常规招募', 'total': 8, 'fiveStars': 4,
                                             'average': 2.0, 'roles': 2, 'artifacts': 2})

    def test_recent_rating_across_mystic_and_galaxy(self):
        now = 1700000000000
        key = history.account_key(self.acc)
        with patch.object(history.resources, 'read_json', return_value={'tables': {
                'Role': {'H1': {'Element': 'Dark'}, 'H3': {}}, 'Artifact': {'A1': {}}}}):
            for sid in ('GalaxySummon', 'MysticSummon'):
                draws = ['H3'] * 98 + ['H1'] * 2
                if sid == 'MysticSummon':
                    draws[0] = 'A1'
                self.store.merge(key, POOLS[sid], response(draws, stamp=now, prefix=sid))
            with patch.object(history.game_clock, 'now_ms', return_value=now):
                data = self.service.snapshot(self.acc, 'mystic', 'artifact')
        self.assertEqual(data['rating']['featuredHits'], 4)
        self.assertEqual(data['rating']['total'], 200)
        self.assertAlmostEqual(data['rating']['percentile'], 70.72308126)
        self.assertEqual(data['rating']['label'], '传说级欧皇')
        self.assertTrue(any(row['sid'] == 'A1' for row in data['rows']))

    def test_forced_role_replaces_bond_chance_and_resets_pity(self):
        from backend.summon_rating import pool_distribution
        # One guaranteed role, then one ordinary draw. A bond on that draw
        # consumes the second pull without resetting role pity.
        probabilities = pool_distribution(3, .1, .2, 2, 1, 3)
        # At least two roles: either draw 2 is a role, or draw 3 is forced.
        self.assertAlmostEqual(probabilities[0] + probabilities[1], 0)
        self.assertAlmostEqual(probabilities[3], .1 * .3 + .2)
        self.assertAlmostEqual(sum(probabilities), 1)

    def test_overlap_across_wednesday_counts_each_draw_once(self):
        now = 1700000000000
        boundary = history.recent_rating([], [], [], now)['start']
        key = history.account_key(self.acc)
        pool = POOLS['NormalSummon']
        self.store.merge(key, pool, response(['H3'] * 40, stamp=boundary - 1))
        self.store.merge(key, pool, response(['H1', 'A1', 'H1', 'H3'], prefix='w', stamp=boundary))
        with patch.object(history.game_clock, 'now_ms', return_value=now):
            rating = self.service.snapshot(self.acc)['rating']
        self.assertEqual((rating['total'], rating['featuredHits']), (44, 3))

    def test_expired_selected_bonds_survive_store_reopen(self):
        now = 1700000000000
        pool = {'id': 'MultiSummon1st', 'name': '组合', 'category': 'up', 'guarantee': 0}
        key = history.account_key(self.acc)
        self.store.merge(key, pool, response(['A1', 'A1'], stamp=now))
        self.store.merge(key, pool, response(['A1'], prefix='older', stamp=now - 2000))
        self.store.complete(key, [(pool['id'], (now - 1000, now, {'A1'}))])
        pools, draws, _ = history.HistoryStore(self.root).read(key)
        _, rows = history.analyze(pools, draws)
        rating = history.recent_rating(pools, draws, rows, now + 2000)
        self.assertEqual((rating['total'], rating['featuredHits']), (3, 2))

    def test_up_summary_combines_but_intervals_never_cross_pools(self):
        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['UpOld'], response(['H3', 'H3', 'H1', 'H3'], prefix='old'))
        self.store.merge(key, POOLS['UpCurrent'], response(['H3', 'H1', 'A1'], stamp=1700000001000, prefix='new'))
        data = self.service.snapshot(self.acc, 'up', show_historical_pity=True)
        self.assertEqual(next(r['total'] for r in data['summary'] if r['id'] == 'up'), 7)
        self.assertEqual([(row['poolId'], row['pending'], row['count']) for row in data['rows']], [
            ('UpCurrent', True, 1), ('UpCurrent', False, 2),
            ('UpOld', True, 1), ('UpOld', False, 3),
        ])

    def test_off_banner_uses_the_recorded_up_pool_and_result_kind(self):
        key = history.account_key(self.acc)
        for pool_id in ('UpOld', 'UpCurrent', 'UpUnused', 'MysticSummon', 'NormalSummon', 'GalaxySummon'):
            self.store.merge(key, POOLS[pool_id], response(['H1', 'A1', 'H3'], prefix=pool_id))
        with patch.object(history, 'featured_targets', return_value={
            'UpOld': {'role': {'H1', 'H2'}, 'artifact': {'A2'}},
            'UpCurrent': {'role': {'H2'}, 'artifact': {'A1', 'A2'}},
            'MysticSummon': {'role': {'H2'}, 'artifact': {'A2'}},
        }):
            for kind in ('role', 'artifact'):
                rows = self.service.snapshot(self.acc, 'up', kind, show_historical_pity=True)['rows']
                self.assertEqual({row['poolId']: row.get('offBanner') for row in rows if not row['pending']},
                                 {'UpOld': kind == 'artifact', 'UpCurrent': kind == 'role', 'UpUnused': None})
                self.assertTrue(all('offBanner' not in row for row in rows if row['pending']))
            for category in ('mystic', 'normal', 'galaxy'):
                rows = self.service.snapshot(self.acc, category)['rows']
                self.assertTrue(rows)
                self.assertTrue(all('offBanner' not in row for row in rows))

    def test_mystic_off_banner_uses_light_dark_element_and_ignores_artifacts(self):
        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['MysticSummon'], response(['H1', 'H3', 'A1'], prefix='mystic-'))
        original = history.resources.read_json
        with patch.object(history.gacha, 'star_index', return_value={'H1': 5, 'H3': 5, 'A1': 5}), \
                patch.object(history.resources, 'read_json', side_effect=lambda path, default=None:
                    {'tables': {'Role': {'H1': {'Element': 'Fire'}, 'H3': {'Element': 'Dark'}},
                                'Artifact': {'A1': {}}}}
                    if path == 'assets/abyss_battle_static.json' else original(path, default)):
            roles = self.service.snapshot(self.acc, 'mystic', 'role')['rows']
            self.assertEqual(
                {(row['sid'], row.get('offBanner')) for row in roles if not row['pending']},
                {('H1', True), ('H3', False)},
            )
            artifacts = self.service.snapshot(self.acc, 'mystic', 'artifact')['rows']
            self.assertTrue(all('offBanner' not in row for row in artifacts))

    def test_mystic_three_element_roles_do_not_reset_role_pity(self):
        from backend import appcore, server

        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['MysticSummon'], response(['H1', 'H1', 'H3', 'H1'], prefix='pity-'))
        original = history.resources.read_json
        with patch.object(history.gacha, 'star_index', return_value={'H1': 5, 'H3': 5}), \
                patch.object(history.resources, 'read_json', side_effect=lambda path, default=None:
                    {'tables': {'Role': {'H1': {'Element': 'Fire'}, 'H3': {'Element': 'Dark'}},
                                'Artifact': {}}}
                    if path == 'assets/abyss_battle_static.json' else original(path, default)):
            rows = self.service.snapshot(self.acc, 'mystic', 'role')['rows']
            with patch.object(history, 'service', self.service), patch.object(history, 'PAGE_SIZE', 2), \
                    patch.object(appcore, '_require', return_value=self.acc):
                filtered = server._route_api('GET', '/api/gacha/history', {}, {
                    'account': 'first', 'category': 'mystic', 'showOffBanner': '0',
                })
        self.assertEqual([(row['sid'], row['count']) for row in rows if not row['pending']],
                         [('H1', 1), ('H3', 3), ('H1', 2), ('H1', 1)])
        self.assertEqual((filtered['rowCount'], filtered['pages']), (2, 1))
        self.assertEqual([(row['sid'], row['count']) for row in filtered['rows']], [(None, 1), ('H3', 3)])
        self.assertEqual(next(row['roles'] for row in filtered['summary'] if row['id'] == 'mystic'), 4)

    def test_up_history_pity_toggle_hides_only_pending_rows_from_old_pools(self):
        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['UpOld'], response(['H3', 'H3', 'H1', 'H3'], prefix='old'))
        self.store.merge(key, POOLS['UpCurrent'], response(['H3', 'H1', 'A1'], stamp=1700000001000, prefix='new'))

        current_only = self.service.snapshot(self.acc, 'up')
        self.assertEqual([(row['poolId'], row['pending']) for row in current_only['rows']], [
            ('UpCurrent', True), ('UpCurrent', False), ('UpOld', False),
        ])

        all_history = self.service.snapshot(self.acc, 'up', show_historical_pity=True)
        self.assertEqual([(row['poolId'], row['pending']) for row in all_history['rows']], [
            ('UpCurrent', True), ('UpCurrent', False), ('UpOld', True), ('UpOld', False),
        ])
        self.assertEqual(
            [row['id'] for row in current_only['rows'] if not row['pending']],
            [row['id'] for row in all_history['rows'] if not row['pending']],
        )

    def test_up_history_pity_toggle_filters_before_pagination(self):
        key = history.account_key(self.acc)
        old_pools = {
            f'UpOld{index}': {**POOLS['UpOld'], 'id': f'UpOld{index}'}
            for index in range(18)
        }
        pool_definitions = {**POOLS, **old_pools}
        with patch.object(history, 'history_pools', return_value=pool_definitions):
            for index, pool in enumerate(old_pools.values()):
                self.store.merge(key, pool, response(
                    ['H1', 'H3'], stamp=1700000000000 + index, prefix=f'{pool["id"]}-'))
        self.store.merge(key, POOLS['UpCurrent'], response(
            ['H3'] * 24 + ['H1'] + ['H3'] * 4, stamp=1700000002000, prefix='current-'))

        first = self.service.snapshot(self.acc, 'up', page=1)
        all_history = self.service.snapshot(self.acc, 'up', page=1, show_historical_pity=True)
        all_history_page_two = self.service.snapshot(
            self.acc, 'up', page=2, show_historical_pity=True)
        self.assertEqual((first['rowCount'], first['pages']), (20, 1))
        self.assertEqual((all_history['rowCount'], all_history['pages']), (38, 2))
        visible_hits = {row['id'] for row in first['rows'] if not row['pending']}
        every_hit = {row['id'] for row in all_history['rows'] + all_history_page_two['rows']
                     if not row['pending']}
        self.assertTrue(visible_hits <= every_hit)

    def test_no_extra_pending_row_after_a_five_star_of_that_kind(self):
        self.store.merge(history.account_key(self.acc), POOLS['NormalSummon'], response(['H3', 'H1']))
        self.assertFalse(any(r['pending'] for r in self.service.snapshot(self.acc)['rows']))
        self.assertEqual(self.service.snapshot(self.acc, kind='artifact')['rows'][0]['count'], 2)

    def test_accounts_and_player_ids_are_isolated_and_sessions_are_not_keys(self):
        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['NormalSummon'], response(['H1']))
        for acc in (self.account('second'), self.account(aid='other-player')):
            self.assertEqual(self.service.snapshot(acc)['summary'][0]['total'], 0)
        self.assertEqual(self.service.snapshot(self.account())['summary'][0]['total'], 1)

    def test_malformed_response_rolls_back_instead_of_erasing_saved_data(self):
        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['NormalSummon'], response(['H1']))
        for bad in ({}, {'Error': 'no auth', 'Utc': '1'}, {'Logs': None}, {'Logs': [{}]},
                    response(['A1'])):
            with self.assertRaises(GameError):
                self.store.merge(key, POOLS['NormalSummon'], bad)
        self.assertEqual(self.store.read(key)[1][0]['sid'], 'H1')

    def test_galaxy_and_empty_average_and_pagination(self):
        self.store.merge(history.account_key(self.acc), POOLS['GalaxySummon'], response(['H1'] * 47))
        data = self.service.snapshot(self.acc, 'galaxy', page=99)
        self.assertEqual((data['page'], data['pages'], len(data['rows'])), (3, 3, 7))
        self.assertTrue(all(row['guarantee'] == 0 for row in data['rows']))
        self.assertIsNone(data['summary'][0]['average'])

    def test_queue_only_includes_current_and_permanent_pools_and_mystic_once(self):
        self.finish()
        calls = self.acc.client.calls
        self.assertEqual(len(calls), 4)
        self.assertEqual(sum('QueryMysticSummonLogs' in route for route, _ in calls), 1)
        ids = {data.get('CommodityStaticID') for _, data in calls}
        self.assertNotIn('UpOld', ids)
        self.assertIn('UpCurrent', ids)
        self.assertNotIn('UpUnused', ids)
        self.assertNotIn('CommodityStaticID', next(data for route, data in calls if 'Mystic' in route))
        self.assertEqual(self.service.snapshot(self.acc)['sync']['phase'], 'ready')
        self.assertIsNotNone(self.service.snapshot(self.acc)['lastSync'])
        self.assertIsNone(self.service.delay(self.acc))

    def test_one_request_per_turn_and_requests_during_sync_are_coalesced(self):
        self.service.step(self.acc)
        current = self.acc.summon_history_sync
        self.assertEqual(len(self.acc.client.calls), 1)
        self.service.request(self.acc)
        self.assertIs(self.acc.summon_history_sync, current)
        self.service.step(self.acc)
        self.assertEqual(len(self.acc.client.calls), 2)
        self.finish()
        self.assertEqual(len(self.acc.client.calls), 4)

    def test_first_and_later_syncs_keep_old_records_without_querying_old_pools(self):
        key = history.account_key(self.acc)
        expected = [pool['id'] for pool in self.service._queue(self.acc)]
        self.store.merge(key, POOLS['UpOld'], response(['H3', 'H1'], prefix='old'))
        self.store.merge(key, POOLS['UpUnused'], response(['A1'], prefix='stored'))
        self.assertEqual([pool['id'] for pool in self.service._queue(self.acc)], expected)
        original_call = self.acc.client.call
        def call(route, data):
            original_call(route, data)
            return response(['H1', 'A1'], prefix='new') if data.get('CommodityStaticID') == 'UpCurrent' else {'Utc': '1'}
        self.acc.client.call = call
        for _ in range(2):
            self.service.request(self.acc)
            self.finish()
        self.assertEqual(len(self.acc.client.calls), 8)
        self.assertTrue(all(data.get('CommodityStaticID') not in {'UpOld', 'UpUnused'}
                            for _, data in self.acc.client.calls))
        _, draws, _ = self.store.read(key)
        self.assertEqual(len(draws), 5)
        self.assertEqual({row['pool_id'] for row in draws}, {'UpOld', 'UpUnused', 'UpCurrent'})
        up = next(row for row in self.service.snapshot(self.acc)['summary'] if row['id'] == 'up')
        self.assertEqual((up['total'], up['fiveStars']), (5, 4))

    def test_sync_delay_is_zero_but_busy_accounts_do_not_spin(self):
        self.assertEqual(self.service.delay(self.acc), 0)
        self.service.step(self.acc)
        self.assertEqual(self.service.delay(self.acc), 0)
        with self.acc.lock:
            self.assertGreater(self.service.delay(self.acc), 0)
        with patch.object(history.gacha.manager, 'status', return_value={'running': True}):
            self.assertGreater(self.service.delay(self.acc), 0)
        self.finish()
        self.assertIsNone(self.service.delay(self.acc))

    def test_failure_is_not_retried_until_explicit_request_or_login(self):
        self.acc.client.error = TimeoutError('test timeout')
        self.service.step(self.acc)
        self.assertEqual(self.acc.summon_history_sync['phase'], 'failed')
        for _ in range(4):
            self.service.step(self.acc)
        self.assertEqual(len(self.acc.client.calls), 1)
        self.assertIsNone(self.service.delay(self.acc))
        self.acc.client.error = None
        self.service.request(self.acc)
        self.finish()
        self.assertEqual(len(self.acc.client.calls), 5)
        self.service.request(self.acc, login=True)
        self.assertEqual(self.acc.summon_history_sync['phase'], 'pending')

    def test_busy_account_running_gacha_offline_and_maintenance_do_not_query(self):
        with self.acc.lock:
            self.service.step(self.acc)
        with patch.object(history.gacha.manager, 'status', return_value={'running': True}):
            self.service.step(self.acc)
        with patch('backend.maintenance.service.active', True):
            self.service.step(self.acc)
        self.acc.client.is_connected = lambda: False
        self.service.step(self.acc)
        self.assertEqual(self.acc.client.calls, [])
        self.assertIsNone(self.service.delay(self.acc))

    def test_page_reads_never_start_network_sync_and_do_not_retry_failed_sync(self):
        self.acc.summon_history_sync.update(phase='failed', error='previous failure')
        for _ in range(4):
            self.service.snapshot(self.acc)
        self.assertEqual(self.acc.client.calls, [])
        self.assertEqual(self.acc.summon_history_sync['phase'], 'failed')

    def test_scheduler_runs_history_after_login_guild_startup_and_normal_tasks(self):
        from backend import accounts, config
        with patch.object(config, 'load_accounts', return_value={}):
            acc = accounts.Account('scheduler', self.acc.client, None)
        self.addCleanup(acc.stop_scheduler)
        trace = []
        original_call = acc.client.call
        def call(route, data):
            trace.append('history')
            return original_call(route, data)
        acc.client.call = call
        def stop_after_work():
            acc._stop.set()
            return 0
        with (patch.object(accounts, 'summon_history', self.service),
              patch.object(acc, '_maintenance_relogin_if_due'),
              patch.object(acc, '_auto_relogin_if_due'),
              patch.object(acc, '_refresh_state_if_due'),
              patch.object(acc, 'daily_state_current', return_value=True),
              patch.object(acc, 'automation_wait_reason', return_value=None),
              patch.object(accounts.redeem_codes, 'refresh_if_due'),
              patch.object(accounts.redeem_codes, 'revision', return_value=0),
              patch.object(acc, 'run_due', side_effect=lambda prefix, login_only: trace.append('login' if login_only else 'tasks')),
              patch.object(acc, '_run_guild_if_due', side_effect=lambda: trace.append('guild')),
              patch.object(acc, '_run_startup_tasks', side_effect=lambda: trace.append('startup')),
              patch.object(acc, '_next_wake_delay', side_effect=stop_after_work)):
            acc._run_loop()
        self.assertEqual(trace, ['login', 'guild', 'startup', 'tasks', 'history'])
        self.assertEqual(len(acc.client.calls), 1)

    def test_fresh_login_queues_history_again_after_previous_failure(self):
        from backend import accounts, config
        with patch.object(config, 'load_accounts', return_value={}):
            acc = accounts.Account('relogin', self.acc.client, None)
        self.addCleanup(acc.stop_scheduler)
        acc.summon_history_sync.update(phase='failed', error='previous timeout')
        acc.note_state_refreshed()
        self.assertEqual(acc.summon_history_sync['phase'], 'pending')
        self.assertEqual(acc.summon_history_sync['error'], '')
        self.assertTrue(acc._wake.is_set())

    def test_scheduler_continues_without_delay_and_checks_normal_tasks_between_queries(self):
        from backend import accounts, config
        with patch.object(config, 'load_accounts', return_value={}):
            acc = accounts.Account('scheduler', self.acc.client, None)
        self.addCleanup(acc.stop_scheduler)
        acc._startup_done = True
        trace, waits = [], []
        original_call = acc.client.call
        def call(route, data):
            trace.append('history')
            result = original_call(route, data)
            if len(acc.client.calls) == 4:
                acc._stop.set()
            return result
        acc.client.call = call
        def wait(delay):
            waits.append(delay)
            if len(waits) > 4:
                acc._stop.set()
                self.fail('history did not complete')
            self.assertEqual(delay, 0)
            return False
        with (patch.object(accounts, 'summon_history', self.service),
              patch.object(acc, '_maintenance_relogin_if_due'),
              patch.object(acc, '_auto_relogin_if_due'),
              patch.object(acc, '_auto_relogin_delay', return_value=None),
              patch.object(acc, '_refresh_state_if_due'),
              patch.object(acc, 'daily_state_current', return_value=True),
              patch.object(acc, 'next_claims', return_value={}),
              patch.object(accounts.redeem_codes, 'refresh_if_due'),
              patch.object(accounts.redeem_codes, 'revision', return_value=0),
              patch.object(acc, 'run_due', side_effect=lambda prefix, login_only: trace.append('login' if login_only else 'tasks')),
              patch.object(acc, '_run_guild_if_due', side_effect=lambda: trace.append('guild')),
              patch.object(acc._wake, 'wait', side_effect=wait)):
            acc._run_loop()
        self.assertEqual(trace, ['login', 'guild', 'tasks', 'history'] * 4)
        self.assertEqual(waits, [0, 0, 0])
        self.assertEqual(acc.summon_history_sync['phase'], 'ready')

    def test_api_read_and_sync_routes_share_local_data_without_inline_game_requests(self):
        from backend import appcore, server
        self.store.merge(history.account_key(self.acc), POOLS['NormalSummon'], response(['H1']))
        key = history.account_key(self.acc)
        self.store.merge(key, POOLS['UpOld'], response(['H1', 'H3'], prefix='old-'))
        with patch.object(history, 'service', self.service), patch.object(appcore, '_require', return_value=self.acc):
            data = server._route_api('GET', '/api/gacha/history', {}, {'account': 'first'})
            self.assertEqual(data['summary'][0]['total'], 1)
            default_up = server._route_api(
                'GET', '/api/gacha/history', {},
                {'account': 'first', 'category': 'up', 'kind': 'role'})
            historical_up = server._route_api(
                'GET', '/api/gacha/history', {},
                {'account': 'first', 'category': 'up', 'kind': 'role', 'showHistoricalPity': '1'})
            self.assertEqual([row['id'] for row in default_up['rows']], ['old-0'])
            self.assertEqual({row['id'] for row in historical_up['rows']}, {'old-0', 'UpOld:role'})
            self.acc.summon_history_sync.update(phase='failed', error='timeout')
            data = server._route_api('POST', '/api/gacha/history/sync', {'account': 'first'}, {})
            self.assertEqual(data['sync']['phase'], 'pending')
            self.assertTrue(self.acc._wake.is_set())
        self.assertEqual(self.acc.client.calls, [])

    def test_official_index_includes_past_up_without_activity_and_combination_pools(self):
        rows = [
            {'ID': 'AcyivitySummonH607', 'Store': 'Summon', 'GuaranteedRoleIDs': 'H607', 'GuaranteedCount': '120',
             'Drops': 'LegacyDrop'},
            {'ID': 'Combo', 'Store': 'Summon', 'ActivityID': 'Combo', 'GuaranteedRoleIDs': 'H1~H2'},
            {'ID': 'Selective', 'Store': 'Summon', 'ActivityID': 'Selective', 'GuaranteedRoleIDs': 'H1~H2'},
            {'ID': 'Mystic', 'Store': 'Summon', 'ActivityID': 'Mystic', 'GuaranteedCount': '200'},
            {'ID': 'TestSummon9', 'Store': 'Summon', 'ActivityID': 'Combo'},
        ]
        pools = history.gacha.build_history_pools(rows, {
            'Combo': {'Type': 'SummonPickUp', 'SummonArtifactID': 'A0001~A0002'},
            'Selective': {'Type': 'MultiSummon'},
            'Mystic': {'Type': 'SummonMystic'}}, {}, {'LegacyDrop': {'A0395', 'Art5'}})
        self.assertEqual(pools['AcyivitySummonH607']['category'], 'up')
        self.assertEqual(pools['AcyivitySummonH607']['featured'], {'role': ['H607'], 'artifact': ['A0395']})
        self.assertEqual(pools['Combo']['category'], 'up')
        self.assertEqual(pools['Combo']['featured'], {'role': ['H1', 'H2'], 'artifact': ['A0001', 'A0002']})
        self.assertNotIn('featured', pools['Selective'])
        self.assertEqual(pools['MysticSummon']['guarantee'], 200)
        self.assertNotIn('Mystic', pools)
        self.assertNotIn('TestSummon9', pools)


class HistoryCatalogFallbackTests(unittest.TestCase):
    def test_older_runtime_snapshot_uses_bundled_history_index(self):
        snapshot = SimpleNamespace(manifest={'catalog': 'catalog_115942'},
                                   cache={}, lock=threading.RLock())
        old_runtime = {'gacha': {'schema': 1, 'catalog': 'catalog_115942',
                                 'pools': {}, 'historyPools': {}}}
        with patch.object(runtime_data, 'snapshot', return_value=snapshot), \
                patch.object(runtime_data, 'read_json', return_value=old_runtime):
            pools = history.history_pools()
        self.assertIn('NormalSummon', pools)
        self.assertIn('GalaxySummon', pools)
        self.assertIn('MysticSummon', pools)


if __name__ == '__main__':
    unittest.main()
