"""Durable summon receipts, official draw history, and idle-time syncing."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import threading
import time

from . import config, gacha, game_clock, runtime_data as resources
from .game_client import GameError
from .game_data import activity_window
from .summon_rating import combined_percentile
from .logutil import log
from .task_state import account_task, task_step

CATEGORIES = {'normal': '常规招募', 'up': 'UP 招募', 'mystic': '神秘招募', 'galaxy': '银河招募'}
PAGE_SIZE = 20

# Percentile deciles, ordered from lowest to highest.
LUCK_TIERS = (
    '万劫不复大非酋', '绝世非酋', '非入骨髓', '面目全非', '脱欧入非',
    '薛定谔的欧洲人', '歪打正着的欧皇', '传说级欧皇', '双层至尊欧皇', '绝世欧皇',
)


def new_sync():
    return {'phase': 'pending', 'revision': 0, 'queue': None, 'done': 0, 'total': 0,
            'added': 0, 'error': ''}


def account_key(acc):
    # A session ID changes at login. The player ID does not.
    value = acc.email.strip().casefold() + '\0' + str(acc.client.aid or '')
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


@resources.cached
def bundled_gacha_catalog():
    return resources.Snapshot().read('assets/game_config.json', {}).get('gacha', {})


def history_pools():
    value = gacha.catalog().get('historyPools')
    if isinstance(value, dict):
        return value
    # Older snapshots of the same official data can use the bundled index.
    bundled = bundled_gacha_catalog()
    if bundled.get('catalog') == gacha.catalog().get('catalog') and bundled.get('historyPools'):
        return bundled['historyPools']
    raise GameError('抽卡记录资料尚未更新，请先更新游戏数据')


@resources.cached
def featured_targets():
    targets = {}
    catalog = gacha.catalog()
    for pools in (bundled_gacha_catalog().get('historyPools', {}), catalog.get('historyPools', {})):
        for sid, pool in pools.items():
            if 'featured' in pool:
                targets[sid] = {kind: frozenset(ids) for kind, ids in pool['featured'].items()}
    for sid, pool in catalog.get('pools', {}).items():
        if pool.get('roles') and sid not in targets:
            targets[sid] = {
                'role': frozenset(row['id'] for row in pool['roles'] if isinstance(row, dict) and row.get('id')),
                'artifact': frozenset(row['id'] for row in pool['artifacts']
                                      if isinstance(row, dict) and row.get('id')),
            }
    return targets


def parse_logs(response):
    if (not isinstance(response, dict) or any(response.get(k) for k in ('Error', 'error', 'Message', 'message'))
            or 'Logs' not in response and not response.get('Utc')):
        raise GameError('抽卡记录响应无效')
    entries = response.get('Logs', [])
    if not isinstance(entries, list):
        raise GameError('抽卡记录列表格式无效')
    rows, seen = [], set()
    # The official list is newest first. Preserve its order within a multi-draw
    # timestamp instead of guessing chronology from a Mongo object ID.
    for entry in reversed(entries):
        if not isinstance(entry, dict):
            raise GameError('抽卡记录条目格式无效')
        oid, stamp, sid = entry.get('_id'), entry.get('Time'), entry.get('StaticID')
        oid = oid.get('$oid') if isinstance(oid, dict) else oid
        stamp = stamp.get('$date') if isinstance(stamp, dict) else stamp
        if (not isinstance(oid, str) or not 0 < len(oid) <= 128
                or not isinstance(sid, str) or not 0 < len(sid) <= 128
                or type(stamp) is not int or not 0 < stamp < 253402300800000):
            raise GameError('抽卡记录缺少有效编号或时间')
        if oid in seen:
            raise GameError('抽卡记录响应包含重复编号')
        seen.add(oid)
        rows.append({'id': oid, 'sid': sid, 'time': stamp})
    return sorted(rows, key=lambda row: row['time'])


def _receipt_times(response):
    # Official history is written during settlement, after LastBuyTime and
    # before the response. Utc on the wire has whole-second precision.
    bought = response['CommodityRecord'].get('LastBuyTime')
    bought = bought.get('$date') if isinstance(bought, dict) else bought
    utc = response.get('Utc')
    second = int(utc) * 1000 if str(utc).isascii() and str(utc).isdigit() else 0
    if not 0 < second < 253402300800000:
        second = 0
    if type(bought) is not int or not 0 < bought < 253402300800000:
        bought = second
    if not bought:
        raise GameError('招募结算缺少服务器时间')
    return bought, second + 999 if second + 999 >= bought else bought + 999


def _match_receipt(pending, official, oldest):
    """Pick a whole batch, or its available suffix at the official history limit."""
    size = len(pending)
    amounts = Counter(row['sid'] for row in pending)
    for start in range(len(official) - size + 1):
        batch = official[start:start + size]
        # Drop and VirtualDrop can split one ten-pull into separate arrays.
        # The official sequence supplies the ordering once their counts agree.
        if Counter(row['sid'] for row in batch) == amounts:
            return batch
    if not official or official[0]['id'] != oldest:
        return []
    suffix = []
    for row in official:
        if not amounts[row['sid']]:
            break
        suffix.append(row)
        amounts[row['sid']] -= 1
    return suffix


class HistoryStore:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else None

    @contextmanager
    def connect(self):
        root = self.root or config.data_dir() / 'gacha-history'
        root.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(root / 'records.sqlite3', timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS pools (
                    account TEXT NOT NULL, id TEXT NOT NULL, category TEXT NOT NULL,
                    name TEXT NOT NULL, guarantee_count INTEGER NOT NULL, synced_at INTEGER NOT NULL,
                    PRIMARY KEY (account, id));
                CREATE TABLE IF NOT EXISTS draws (
                    account TEXT NOT NULL, id TEXT NOT NULL, pool_id TEXT NOT NULL,
                    sid TEXT NOT NULL, time_ms INTEGER NOT NULL, position INTEGER NOT NULL,
                    PRIMARY KEY (account, id));
                CREATE INDEX IF NOT EXISTS draws_pool ON draws(account, pool_id, time_ms, position);
                CREATE TABLE IF NOT EXISTS receipt_draws (
                    account TEXT NOT NULL, batch TEXT NOT NULL, position INTEGER NOT NULL,
                    pool_id TEXT NOT NULL, sid TEXT NOT NULL, time_ms INTEGER NOT NULL,
                    through_ms INTEGER NOT NULL, official_id TEXT, PRIMARY KEY(account, batch, position));
                CREATE INDEX IF NOT EXISTS receipts_pool ON receipt_draws(account, pool_id, time_ms);
                CREATE UNIQUE INDEX IF NOT EXISTS receipts_official ON receipt_draws(account, official_id)
                    WHERE official_id IS NOT NULL;
                CREATE TABLE IF NOT EXISTS syncs (account TEXT PRIMARY KEY, completed_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS selected_bonds (
                    account TEXT NOT NULL, pool_id TEXT NOT NULL, start_ms INTEGER NOT NULL,
                    end_ms INTEGER NOT NULL, bonds TEXT NOT NULL, PRIMARY KEY(account, pool_id, start_ms));
            ''')
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _reconcile(db, key, pool_id, start, end, oldest):
        pending = db.execute('''SELECT rowid, batch, sid, time_ms, through_ms FROM receipt_draws
            WHERE account=? AND pool_id=? AND official_id IS NULL AND time_ms<=? AND through_ms>=?
            ORDER BY time_ms, rowid''', (key, pool_id, end, start))
        batches = defaultdict(list)
        for row in pending:
            batches[row['batch']].append(row)
        matched = 0
        for batch in batches.values():
            bought, through = batch[0]['time_ms'], batch[0]['through_ms']
            # A following purchase may have started in the same Utc second.
            following = db.execute('''SELECT MIN(time_ms) FROM receipt_draws WHERE
                account=? AND pool_id=? AND time_ms>? AND time_ms<=?''',
                (key, pool_id, bought, through)).fetchone()[0]
            if following is not None:
                through = following - 1
            official = db.execute('''SELECT d.id, d.sid FROM draws d WHERE account=? AND pool_id=?
                AND time_ms BETWEEN ? AND ? AND NOT EXISTS (SELECT 1 FROM receipt_draws r
                    WHERE r.account=d.account AND r.official_id=d.id)
                ORDER BY time_ms, position''', (key, pool_id, bought, through)).fetchall()
            matches = _match_receipt(batch, official, oldest)
            slots = defaultdict(list)
            for row in batch:
                slots[row['sid']].append(row['rowid'])
            # When newest-N clips a batch, keep its missing earlier copies local.
            db.executemany('UPDATE receipt_draws SET official_id=? WHERE rowid=?',
                           [(row['id'], slots[row['sid']].pop()) for row in reversed(matches)])
            matched += len(matches)
        return matched

    def record_receipt(self, key, pool, batch, bought, through, sids):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO pools VALUES (?, ?, ?, ?, ?, 0)',
                       (key, pool['id'], pool['category'], pool['name'], pool['guarantee']))
            exists = db.execute('SELECT 1 FROM receipt_draws WHERE account=? AND batch=? LIMIT 1',
                                (key, batch)).fetchone()
            if exists:
                return False
            db.executemany('''INSERT INTO receipt_draws
                (account, batch, position, pool_id, sid, time_ms, through_ms) VALUES (?, ?, ?, ?, ?, ?, ?)''',
                [(key, batch, i, pool['id'], sid, bought, through) for i, sid in enumerate(sids)])
            # Normal live ingestion follows the last official sync. Check the
            # indexed official window before looking through any old receipts.
            if db.execute('''SELECT 1 FROM draws WHERE account=? AND pool_id=?
                    AND time_ms BETWEEN ? AND ? LIMIT 1''', (key, pool['id'], bought, through)).fetchone():
                self._reconcile(db, key, pool['id'], bought, through, None)
        return True

    def merge(self, key, pool, response):
        rows = parse_logs(response)
        added = 0
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO pools VALUES (?, ?, ?, ?, ?, ?)',
                       (key, pool['id'], pool['category'], pool['name'], pool['guarantee'], int(time.time() * 1000)))
            by_time = defaultdict(list)
            for row in rows:
                existing = db.execute('SELECT pool_id, sid, time_ms FROM draws WHERE account=? AND id=?',
                                      (key, row['id'])).fetchone()
                if existing and tuple(existing) != (pool['id'], row['sid'], row['time']):
                    raise GameError('抽卡记录编号与已保存内容冲突')
                by_time[row['time']].append(row)
            for stamp, incoming in by_time.items():
                ids = {row['id'] for row in incoming}
                old = db.execute('SELECT id FROM draws WHERE account=? AND pool_id=? AND time_ms=? ORDER BY position',
                                 (key, pool['id'], stamp)).fetchall()
                # Records outside the server's newest-N window precede this batch.
                prefix = [row['id'] for row in old if row['id'] not in ids]
                for position, row in enumerate(incoming, start=len(prefix)):
                    cursor = db.execute('INSERT OR IGNORE INTO draws VALUES (?, ?, ?, ?, ?, ?)',
                                        (key, row['id'], pool['id'], row['sid'], stamp, position))
                    added += cursor.rowcount
                    db.execute('UPDATE draws SET position=? WHERE account=? AND id=?', (position, key, row['id']))
            if rows:
                added -= self._reconcile(db, key, pool['id'], rows[0]['time'], rows[-1]['time'], rows[0]['id'])
        return max(0, added)

    def complete(self, key, selections=()):
        with self.connect() as db:
            db.executemany('INSERT OR REPLACE INTO selected_bonds VALUES (?, ?, ?, ?, ?)',
                           [(key, sid, start, end, json.dumps(sorted(bonds)))
                            for sid, (start, end, bonds) in selections])
            db.execute('INSERT OR REPLACE INTO syncs VALUES (?, ?)', (key, int(time.time() * 1000)))

    def save_selection(self, key, sid, selection, roles):
        start, end, bonds = selection
        targets = json.dumps({'roles': roles, 'bonds': sorted(bonds)})
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO selected_bonds VALUES (?, ?, ?, ?, ?)',
                       (key, sid, start, end, targets))

    def read(self, key):
        with self.connect() as db:
            db.execute('BEGIN')
            pools = [dict(row) for row in db.execute('SELECT * FROM pools WHERE account=?', (key,))]
            selections = defaultdict(list)
            selected_roles = defaultdict(list)
            for sid, start, end, bonds in db.execute(
                    'SELECT pool_id, start_ms, end_ms, bonds FROM selected_bonds WHERE account=? ORDER BY start_ms DESC',
                    (key,)):
                targets = json.loads(bonds)
                if isinstance(targets, dict):
                    selected_roles[sid].append((start, end, set(targets['roles'])))
                    targets = targets['bonds']
                selections[sid].append((start, end, set(targets)))
            for pool in pools:
                if pool['id'] in selections:
                    pool['selections'] = selections[pool['id']]
                    pool['selectedRoles'] = selected_roles[pool['id']]
            draws = [dict(row) for row in db.execute('''SELECT * FROM draws WHERE account=?
                UNION ALL SELECT account, 'local:' || batch || ':' || position, pool_id, sid, time_ms,
                    rowid FROM receipt_draws WHERE account=? AND official_id IS NULL
                ORDER BY time_ms, position, id''', (key, key))]
            last = db.execute('SELECT completed_at FROM syncs WHERE account=?', (key,)).fetchone()
        return pools, draws, last[0] if last else None


def analyze(pools, draws):
    """Each draw advances both counters; a five-star resets only its own kind."""
    names = resources.read_json('backend/item_names.json', {})
    tables = resources.read_json('assets/abyss_battle_static.json', {}).get('tables', {})
    stars = gacha.star_index()
    pool_targets = featured_targets()
    kinds = {sid: kind for table, kind in (('Role', 'role'), ('Artifact', 'artifact')) for sid in tables.get(table, {})}
    role_elements = {sid: row.get('Element') for sid, row in tables.get('Role', {}).items()
                     if isinstance(row, dict)}
    summary = {key: {'id': key, 'name': name, 'total': 0, 'fiveStars': 0, 'average': None,
                     'roles': 0, 'artifacts': 0} for key, name in CATEGORIES.items()}
    groups, output = defaultdict(list), []
    for row in draws:
        groups[row['pool_id']].append(row)
    for pool in pools:
        category = pool['category']
        if category not in summary:
            continue
        counters = {'role': 0, 'artifact': 0}
        entries = groups[pool['id']]
        targets = pool_targets.get(pool['id'], {}) if category == 'up' else {}
        combination = 'selectedArtifactRate' in gacha.catalog().get('ratingRules', {}).get(pool['id'], {})
        for row in entries:
            summary[category]['total'] += 1
            for kind in counters:
                counters[kind] += 1
            kind = kinds.get(row['sid'])
            if stars.get(row['sid']) != 5 or kind not in counters:
                continue
            summary[category]['fiveStars'] += 1
            summary[category]['roles' if kind == 'role' else 'artifacts'] += 1
            entry = {'id': row['id'], 'poolId': pool['id'], 'poolName': pool['name'],
                     'category': category, 'kind': kind, 'sid': row['sid'],
                     'name': names.get(row['sid'], row['sid']), 'count': counters[kind],
                     'time': row['time_ms'], 'position': row['position'],
                     'guarantee': pool['guarantee_count'], 'pending': False}
            if combination:
                periods = pool.get('selectedRoles' if kind == 'role' else 'selections', [])
                featured = next((ids for start, end, ids in periods if start <= row['time_ms'] <= end), None)
                if featured is not None:
                    entry['offBanner'] = row['sid'] not in featured
                elif kind == 'role':
                    entry['offBanner'] = False
            elif targets.get(kind):
                entry['offBanner'] = row['sid'] not in targets[kind]
            elif category == 'mystic' and kind == 'role' and role_elements.get(row['sid']):
                entry['offBanner'] = role_elements[row['sid']].casefold() not in {'light', 'dark'}
            output.append(entry)
            resets_pity = True
            if category == 'mystic' and kind == 'role':
                element = role_elements.get(row['sid']) or ''
                resets_pity = element.casefold() in {'light', 'dark'}
            if resets_pity:
                counters[kind] = 0
        if entries:
            for kind, count in counters.items():
                if count:
                    output.append({'id': pool['id'] + ':' + kind, 'poolId': pool['id'], 'poolName': pool['name'],
                                   'category': category, 'kind': kind, 'sid': None, 'name': '尚未出五星',
                                   'count': count, 'time': entries[-1]['time_ms'], 'position': entries[-1]['position'],
                                   'guarantee': pool['guarantee_count'], 'pending': True})
    for row in summary.values():
        if row['fiveStars']:
            row['average'] = round(row['total'] / row['fiveStars'], 1)
    output.sort(key=lambda row: (row['time'], row['position'], row['id']), reverse=True)
    return list(summary.values()), output


def _selected_bonds(state, sid, now_ms, links):
    record = gacha.record(state, sid) or {}
    selected = record.get('SummonRoleIDs') or []
    if (not (record.get('BuyCount') or record.get('FreeBuyCount')) or not selected
            or not all(isinstance(role, str) and role in links for role in selected)):
        return None
    for setting in (state.get('ActivityDBSettingContainer') or {}).get('SettingList', []):
        if setting.get('ActivityID') == sid:
            try:
                start, end = activity_window(setting, now_ms / 1000)
            except GameError:
                continue
            bought = record.get('LastBuyTime')
            if isinstance(bought, dict) and isinstance(bought.get('$date'), int):
                if not start * 1000 <= bought['$date'] <= end * 1000:
                    continue
            if start * 1000 <= now_ms <= end * 1000:
                return round(start * 1000), round(end * 1000), {links[role] for role in selected}
    return None


def recent_rating(pools, draws, rows, now_ms, state=None):
    """Rate featured five-stars in the six-week window ending at the current time."""
    week_ms = 7 * 24 * 60 * 60 * 1000
    utc_day = now_ms // (24 * 60 * 60 * 1000)
    # 1970-01-01 was Thursday. Find the latest Wednesday 00:00 UTC.
    days_since_wednesday = (utc_day + 1) % 7
    boundary = (utc_day - days_since_wednesday) * 24 * 60 * 60 * 1000
    start_ms = boundary - 6 * week_ms
    catalog = gacha.catalog()
    rules = catalog.get('ratingRules', {})
    by_pool = defaultdict(list)
    for draw in draws:
        if draw['time_ms'] <= now_ms:
            by_pool[draw['pool_id']].append(draw)
    five_stars = {row['id']: row for row in rows if not row['pending']}
    hits = total = 0
    samples = []
    missing = []
    for pool in pools:
        sid, category = pool['id'], pool['category']
        entries = by_pool[sid]
        if not entries or entries[-1]['time_ms'] < start_ms or category not in CATEGORIES:
            continue
        rule = rules.get(sid)
        if not rule:
            missing.append(sid)
            continue
        # Work in per-pool draw order, including position within a ten-pull.
        # Taking the earliest covered index gives the union of overlapping intervals.
        first = next(i for i, draw in enumerate(entries) if draw['time_ms'] >= start_ms)
        begin = first
        role_resets = []
        selectable = 'selectedArtifactRate' in rule
        selections = pool.get('selections', [])
        if selectable:
            live = _selected_bonds(state or {}, sid, now_ms, catalog.get('connectedArtifacts', {}))
            if live:
                selections = [live, *selections]
        known_draws = []
        for i, draw in enumerate(entries):
            if selectable:
                bonds = next((b for start, end, b in selections if start <= draw['time_ms'] <= end), ())
                known_draws.append(bool(bonds))
            row = five_stars.get(draw['id'])
            if not row:
                continue
            role = row['kind'] == 'role'
            if category == 'mystic':
                hit = role and row.get('offBanner') is False
            elif category == 'up':
                hit = (role or row['sid'] in bonds) if selectable else row.get('offBanner') is False
            else:
                hit = role or category == 'normal'
            if hit and role:
                role_resets.append(i)
            if hit and i >= first:
                hits += 1
                begin = min(begin, i + 1 - row['count'])
        guarantee = rule['guarantee']
        last_reset = next((i for i in reversed(role_resets) if i < begin), -1)
        carry = min(begin - last_reset - 1, guarantee - 1) if guarantee else 0
        count = len(entries) - begin
        if selectable:
            # The unguaranteed combination pool can span known and unknown selections.
            known = sum(known_draws[begin:])
            if known:
                samples.append((known, rule['role'], rule['selectedArtifactRate'], 0, 0))
            if count > known:
                samples.append((count - known, rule['role'], 0, 0, 0))
        else:
            samples.append((count, rule['role'], rule['artifact'], guarantee, carry))
        total += count
    percentile = None
    label = '欧皇未遂'
    if missing:
        label = '概率资料不足'
    elif hits:
        percentile = combined_percentile(samples, hits)
        # Treat roundoff at an exact decile boundary as a tie at that boundary.
        label = LUCK_TIERS[min(9, int(round(percentile, 10) // 10))]
    return {'label': label, 'total': total, 'featuredHits': hits, 'percentile': percentile,
            'start': start_ms, 'end': now_ms}


class HistoryService:
    def __init__(self, store=None):
        self.store = store or HistoryStore()
        self.lock = threading.RLock()

    def _state(self, acc):
        if not hasattr(acc, 'summon_history_sync'):
            acc.summon_history_sync = new_sync()
        return acc.summon_history_sync

    def revision(self, acc):
        with self.lock:
            return getattr(acc, 'summon_history_revision', 0)

    def _changed(self, acc):
        with self.lock:
            acc.summon_history_revision = getattr(acc, 'summon_history_revision', 0) + 1

    def record_confirmed(self, acc, pool, response, found):
        if pool.get('category') not in CATEGORIES:
            return
        sid = 'MysticSummon' if pool['category'] == 'mystic' else pool['id']
        history_pool = history_pools()[sid]
        saved = response['CommodityRecord']
        bought, through = _receipt_times(response)
        # The receipt identifies an entire confirmed purchase. Item instance
        # IDs identify inventory copies and are unrelated to official log IDs.
        identity = [pool['id'], gacha.record_id(saved), bought, saved.get('BuyCount'), saved.get('FreeBuyCount')]
        batch = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        if self.store.record_receipt(account_key(acc), history_pool, batch, bought, through,
                                     [row['id'] for row in found]):
            self._changed(acc)

    def remember_combination(self, acc, sid):
        state = acc.client.account_state or {}
        selection = _selected_bonds(state, sid, game_clock.now_ms(acc.client),
                                    gacha.catalog().get('connectedArtifacts', {}))
        if selection:
            self.store.save_selection(account_key(acc), sid, selection, gacha.record(state, sid)['SummonRoleIDs'])
            self._changed(acc)
            self._changed(acc)

    def request(self, acc, *, login=False):
        with self.lock:
            state = self._state(acc)
            if login or state['phase'] not in {'pending', 'syncing'}:
                acc.summon_history_sync = new_sync()
                self._changed(acc)
            state = self._state(acc)
            acc._wake.set()
            return self._public(state)

    @staticmethod
    def _public(state):
        return {key: deepcopy(state[key]) for key in ('phase', 'done', 'total', 'added', 'error')}

    def delay(self, acc):
        if not getattr(acc, '_startup_done', True):
            return None
        with self.lock:
            state = self._state(acc)
            if state['phase'] not in {'pending', 'syncing'} or not acc.client.is_connected():
                return None
        from .updater import service as updater
        # No interval between queries. Only poll when foreground work owns the
        # account, preventing an empty scheduler loop while history must yield.
        if acc.lock.locked() or gacha.manager.status(acc).get('running') or updater.is_installing():
            return 1.0
        return 0.0

    @staticmethod
    def _open_pool_ids(acc):
        state = acc.client.account_state or {}
        return {pool['id'] for pool in gacha.options(state, now=game_clock.now_ms(acc.client) / 1000)}

    def _queue(self, acc):
        pools = history_pools()
        current = self._open_pool_ids(acc)
        # Every sync has the same scope: permanent pools and current UP pools.
        # Historical pools remain in the store for display, never in this queue.
        wanted = {'NormalSummon', 'GalaxySummon', 'MysticSummon'} | current
        return [deepcopy(pools[sid]) for sid in sorted(wanted & pools.keys(),
                key=lambda sid: (sid not in {'NormalSummon', 'GalaxySummon', 'MysticSummon'}, sid not in current, sid))]

    def step(self, acc):
        """One nonblocking account turn, invoked after the normal scheduler work."""
        from .maintenance import service as maintenance
        from .updater import service as updater
        if (acc._stop.is_set() or maintenance.active or getattr(acc, '_maintenance_pending', False)
                or not getattr(acc, '_startup_done', True)
                or updater.is_installing() or not acc.client.is_connected() or not acc.daily_state_current()
                or gacha.manager.status(acc).get('running')):
            return
        with account_task(acc, "同步抽卡记录", blocking=False) as acquired:
            if not acquired:
                return
            with self.lock:
                sync = self._state(acc)
                if sync['phase'] not in {'pending', 'syncing'}:
                    return
                if sync['revision'] and sync['revision'] != acc.state_revision:
                    acc.summon_history_sync = new_sync()
                    sync = self._state(acc)
                sync['revision'] = acc.state_revision
            try:
                with resources.pin():
                    if sync['queue'] is None:
                        sync['queue'] = self._queue(acc)
                        sync['total'] = len(sync['queue'])
                    sync['phase'] = 'syncing'
                    if sync['queue']:
                        pool = sync['queue'][0]
                        task_step(f'第 {sync["done"] + 1}/{sync["total"]} 个卡池')
                        mystic = pool['id'] == 'MysticSummon'
                        route = 'SummonLogHandler.' + ('QueryMysticSummonLogs' if mystic else 'QuerySummonLogs')
                        payload = {} if mystic else {'CommodityStaticID': pool['id']}
                        response = acc.client.call(route, acc.client._auth_data(payload))
                        if gacha.catalog().get('pools', {}).get(pool['id'], {}).get('slots'):
                            self.remember_combination(acc, pool['id'])
                        sync['added'] += self.store.merge(account_key(acc), pool, response)
                        sync['queue'].pop(0)
                        sync['done'] += 1
                    if not sync['queue']:
                        self.store.complete(account_key(acc))
                        sync['phase'] = 'ready'
            except Exception as error:
                sync.update(phase='failed', error=str(error), queue=None)
                log.warning('[summon-history] sync stopped: %s', error)
            finally:
                self._changed(acc)

    @resources.pinned
    def snapshot(self, acc, category='normal', kind='role', page=1, *,
                 show_historical_pity=False, show_off_banner=True):
        if category not in CATEGORIES or kind not in {'role', 'artifact'}:
            raise GameError('抽卡记录分类无效')
        try:
            page = max(1, int(page))
        except (ValueError, TypeError):
            raise GameError('抽卡记录页码无效') from None
        revision = self.revision(acc)
        pools, draws, last = self.store.read(account_key(acc))
        summary, rows = analyze(pools, draws)
        rating = recent_rating(pools, draws, rows, game_clock.now_ms(acc.client), acc.client.account_state)
        rows = [row for row in rows if row['category'] == category and row['kind'] == kind]
        if category == 'up' and not show_historical_pity and any(row['pending'] for row in rows):
            current = self._open_pool_ids(acc)
            rows = [row for row in rows if not row['pending'] or row['poolId'] in current]
        if category == 'mystic' and kind == 'role' and not show_off_banner:
            rows = [row for row in rows if not row.get('offBanner')]
        pages = max(1, math.ceil(len(rows) / PAGE_SIZE))
        page = min(page, pages)
        with self.lock:
            sync = self._public(self._state(acc))
        return {'summary': summary, 'rating': rating, 'rows': rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE],
                'category': category, 'kind': kind, 'page': page, 'pages': pages, 'rowCount': len(rows),
                'lastSync': last, 'sync': sync, 'gachaHistoryRevision': revision}


service = HistoryService()
