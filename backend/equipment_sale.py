"""Equipment sale quotes from official tables and confirmed inventory settlements."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import threading
import uuid

from . import runtime_data
from .chip_craft import reserve_counts
from .game_client import GameError, GameMessage
from .logutil import failure_message

LEVEL_STARTS = (1, 29, 43, 58, 72, 85, 86)
ENHANCE_STARTS = (0, 1, 10, 13)
PRICE_HALVES = (2, 3, 4, 6, 10)
SALE_BATCH_SIZE = 200
POWDER = dict(Weapon='EC14', Head='EC24', Body='EC34', Necklace='EC44', Ring='EC54', Shoes='EC64')
_active_batch = ContextVar('equipment_drop_batch', default=None)
# 只保护批次登记和收集中标记。持有时不等待账号锁，也不进行网络请求。
_batches_lock = threading.Lock()


def build_catalog(equipment, items, costs):
    rows = {}
    for row in costs:
        key = (int(row['MinEquipLV']), int(row['MaxEquipLV']))
        step = int(row['StrengthenLV'])
        steps = rows.setdefault(key, {})
        steps[step] = [int(row[f'ClassLV{i}Exp']) for i in range(5)]
    return {'equips': {sid: [int(row['EquipLV']), int(items[sid]['Gold']), POWDER[row['Part']]]
                       for sid, row in equipment.items() if items.get(sid, {}).get('Gold')},
            'costs': [[lo, hi, [steps[i] for i in range(15)]] for (lo, hi), steps in sorted(rows.items())]}


@runtime_data.cached
def catalog():
    data = runtime_data.read_json('assets/game_config.json', {}).get('equipmentSale')
    if data is None:  # Already-installed game-data snapshots predate the sale tables.
        data = runtime_data.Snapshot().read('assets/game_config.json')['equipmentSale']
    return data


def _indices(values, size):
    if not isinstance(values, list) or any(type(i) is not int or not 0 <= i < size for i in values):
        raise GameError('装备分解规则无效')
    return set(values)


def normalize(rule):
    if not isinstance(rule, dict):
        raise GameError('请选择装备分解规则')
    if 'tiersByLevel' in rule:
        rows = rule['tiersByLevel']
        if not isinstance(rows, list) or len(rows) != len(LEVEL_STARTS):
            raise GameError('装备分解规则无效')
        tiers = [_indices(row, len(PRICE_HALVES)) for row in rows]
    else:
        levels = _indices(rule.get('level'), len(LEVEL_STARTS))
        shared = _indices(rule.get('tier'), len(PRICE_HALVES))
        tiers = [shared if i in levels else set() for i in range(len(LEVEL_STARTS))]
    return {'tiersByLevel': tiers, 'enhance': _indices(rule.get('enhance'), len(ENHANCE_STARTS)),
            'reserveChips': rule.get('reserveChips') is True}


def equipment_id(row):
    if not isinstance(row, dict):
        return None
    value = row.get('_id')
    value = value.get('$oid') if isinstance(value, dict) else value
    return value if isinstance(value, str) and value else None


def merge_settlement(state, settlement, *, changed=None):
    costs = {equipment_id(e.get('Equipment')) for e in settlement.get('CostItems') or [] if isinstance(e, dict)}
    costs.discard(None)
    drops = {equipment_id(e.get('Equipment')): e['Equipment'] for e in
             (settlement.get('Drop') or {}).get('Items') or [] if isinstance(e, dict) and equipment_id(e.get('Equipment'))}
    if not costs and not drops:
        return False
    if changed is not None:
        changed.update(costs)
        changed.update(drops)
    container = state.setdefault('EquipmentContainer', {})
    inventory = [row for row in container.get('Datas') or [] if equipment_id(row) not in costs]
    existing = {equipment_id(row) for row in inventory}
    inventory.extend(row for key, row in drops.items() if key not in existing)
    container['Datas'] = inventory
    return bool(drops)


def quote(row, data):
    sid = row.get('StaticID')
    ref = data['equips'].get(sid)
    tier, enhance, exp = (row.get(k) for k in ('ClassLV', 'LV', 'Exp'))
    if not ref or not all(type(i) is int for i in (tier, enhance, exp)):
        return None
    if not (0 <= tier <= 4 and 0 <= enhance <= 15 and exp >= 0):
        return None
    level, base, powder = ref
    if enhance:
        steps = next((steps for low, high, steps in data['costs'] if low <= level <= high), None)
        if not steps:
            return None
        exp += sum(step[tier] for step in steps[:enhance])
    return {'id': equipment_id(row), 'staticID': sid, 'level': level, 'tier': tier, 'enhance': enhance,
            'gold': base * PRICE_HALVES[tier] // 2, 'powder': powder,
            'count': 1 + sum(level >= threshold for threshold in (28, 42, 56, 85)) + exp // 210}


def candidates(client, groups, only=None):
    if not groups['enhance'] or not any(groups['tiersByLevel']):
        return []
    data = catalog()
    pending = getattr(client, '_equipment_sale_pending', set())
    reserve_chips = groups.get('reserveChips', False)
    stock = Counter()
    reserve = reserve_counts(client.account_state or {}) if reserve_chips else None
    chip_candidates = {2: [], 3: []}
    result = []
    for row in (client.account_state or {}).get('EquipmentContainer', {}).get('Datas', []):
        key = equipment_id(row)
        in_scope = only is None or key in only
        if not key or key in pending or (not in_scope and not reserve_chips):
            continue
        if row.get('IsLock') not in (False, 0) or row.get('EquipRole'):
            continue
        item = quote(row, data)
        if not item:
            continue
        chip_material = reserve_chips and item['level'] == 70 and item['enhance'] == 0 and item['tier'] in chip_candidates
        if chip_material:
            stock[item['tier']] += 1
        if not in_scope:
            continue
        level = sum(item['level'] >= start for start in LEVEL_STARTS) - 1
        enhance = sum(item['enhance'] >= start for start in ENHANCE_STARTS) - 1
        if level >= 0 and item['tier'] in groups['tiersByLevel'][level] and enhance in groups['enhance']:
            if chip_material:
                chip_candidates[item['tier']].append(item)
            else:
                result.append(item)
    for tier, items in chip_candidates.items():
        surplus = max(0, stock[tier] - reserve[tier]) if reserve else 0
        result.extend(sorted(items, key=lambda item: item['id'], reverse=True)[:surplus])
    return sorted(result, key=lambda item: item['id'])


def token(items):
    return hashlib.sha256(runtime_data.encode(items)).hexdigest()


def sell(client, items):
    sold = 0
    pending = getattr(client, '_equipment_sale_pending', None)
    if pending is None:
        pending = client._equipment_sale_pending = set()
    for offset in range(0, len(items), SALE_BATCH_SIZE):
        batch = items[offset:offset + SALE_BATCH_SIZE]
        ids = [item['id'] for item in batch]
        powders = Counter()
        for item in batch:
            powders[item['powder']] += item['count']
        payload = {'IDs': ids, 'Powders': [{'DropID': '', 'DropIndex': 0, 'Item': {'StaticID': key, 'Count': count}}
                                           for key, count in sorted(powders.items())],
                   'SellPrice': sum(item['gold'] for item in batch)}
        pending.update(ids)
        try:
            response = client.call('EquipmentHandler.SellEquips', client._auth_data(payload))
        except GameMessage as error:
            pending.difference_update(ids)
            raise GameError(f'已分解 {sold} 件，本批失败：{error}') from error
        except Exception as error:
            raise GameError(failure_message(f'已分解 {sold} 件，本批结果待登录同步', error)) from error
        confirmed = {equipment_id(e.get('Equipment')) for e in response.get('CostItems') or [] if isinstance(e, dict)}
        confirmed.intersection_update(ids)
        sold += len(confirmed)
        pending.difference_update(confirmed)
        if len(confirmed) != len(ids):
            raise GameError(f'已确认分解 {sold} 件，其余等待登录同步')
    return f'已分解 {sold} 件装备'


class DropBatch:
    def __init__(self, rule, *, revision=None):
        self.groups = normalize(rule)
        self.ids = set()
        self.revision = revision
        self.collecting = False

    def current(self, account):
        return self.revision is None or self.revision == account.state_revision

    def finish(self, account):
        if not self.ids or not self.current(account):
            return
        matches = candidates(account.client, self.groups, self.ids)
        self.ids.clear()
        if not matches:
            return
        try:
            detail = sell(account.client, matches)
            ok = True
        except GameError as error:
            detail = str(error)
            ok = False
        account.push_log({'id': 'equipment_sale', 'name': '装备自动分解', 'ok': ok, 'detail': detail}, '')


def start_batch(account, rule):
    batch = DropBatch(rule, revision=getattr(account, "state_revision", None))
    key = uuid.uuid4().hex
    with _batches_lock:
        account.sale_batches[key] = batch
    return key


def take_batch(account, key):
    """空批次可以立即撤销。若最后一场还在结算，须在账号锁内等待并处理掉落。"""
    with _batches_lock:
        batch = account.sale_batches.pop(key, None)
        if batch and (batch.collecting or batch.ids):
            return batch
    return None


@contextmanager
def capture_drops(batch):
    """只收集当前执行上下文的掉落，批次可跨多次账号锁。"""
    handle = _active_batch.set(batch)
    try:
        yield
    finally:
        _active_batch.reset(handle)


@contextmanager
def collect_drops(account, rule=None, batch_id=None):
    """The caller holds account.lock across collection and final settlement."""
    batch = None
    if batch_id is not None:
        with _batches_lock:
            batch = account.sale_batches.get(batch_id) if isinstance(batch_id, str) else None
            if batch is None or not batch.current(account):
                raise GameError('本轮装备分解已结束，请重新开始任务')
            batch.collecting = True
    elif rule is not None:
        batch = DropBatch(rule)
    try:
        with capture_drops(batch):
            yield
    finally:
        if batch_id is not None:
            with _batches_lock:
                batch.collecting = False
        elif batch is not None:
            batch.finish(account)


def record_drops(entries):
    batch = _active_batch.get()
    if batch is not None:
        for entry in entries:
            key = equipment_id(entry.get('Equipment')) if isinstance(entry, dict) else None
            if key:
                batch.ids.add(key)
