"""Weekly reinforcement chip recipes and the equipment reserved for them."""
from .game_client import GameError, GameMessage, TaskDeferred


# Each pair is the number of +0 level-70 rare and epic materials respectively.
RECIPES = {
    'RandomEquipment': ('装备芯片', 1500, 50000, ((7, 3), (6, 3), (7, 2), (9, 0))),
    'RandomAccessory': ('饰品芯片', 1700, 80000, ((1, 9), (5, 5), (7, 3), (9, 1))),
}
WEEKLY_LIMIT = 2
BONUS_PERCENT = (0, 10, 15, 20)
DISCOUNT_PERCENT = (0, 5, 10, 20)


def building_level(state, field):
    level = (state.get('ArkScienceParkData') or {}).get(field)
    return level if type(level) is int and 0 <= level <= 3 else None


def reserve_counts(state):
    level = building_level(state, 'IngredientStorageBuildingLV')
    if level is None:
        return None
    return {tier: WEEKLY_LIMIT * sum(plans[level][tier - 2] for _, _, _, plans in RECIPES.values())
            for tier in (2, 3)}


def _materials(client):
    from .equipment_sale import catalog, equipment_id
    equips = catalog()['equips']
    seen = set(getattr(client, '_equipment_sale_pending', ()))
    stock = {2: [], 3: []}
    for row in (client.account_state.get('EquipmentContainer') or {}).get('Datas') or []:
        key = equipment_id(row)
        if not key or key in seen or row.get('IsLock') not in (False, 0) or row.get('EquipRole'):
            continue
        tier = row.get('ClassLV')
        if row.get('LV') != 0 or tier not in stock or equips.get(row.get('StaticID'), (0,))[0] != 70:
            continue
        stock[tier].append(row)
        seen.add(key)
    return stock


def _plan(client, runtime):
    from .equipment_sale import equipment_id
    from .tasks import _item_count
    state = client.account_state or {}
    if runtime.get('unconfirmed'):
        return None, '炼制结果待重登确认'
    level = building_level(state, 'IngredientStorageBuildingLV')
    academy = building_level(state, 'TechnologyAcademyBuildingLV')
    lab = building_level(state, 'LaboratoryBuildingLV')
    if None in (level, academy, lab):
        return None, '等待基地等级同步'
    if lab == 0:
        return None, '实验室 1 级解锁'
    store_records = (state.get('StoreRecordContainer') or {}).get('Records')
    if not isinstance(store_records, list):
        return None, '等待配方记录同步'
    records = {r.get('StaticID'): r for r in store_records if r.get('Store') == 'CraftCharm'}
    reasons = []
    stock = None
    for sid, (name, threshold, cost, plans) in RECIPES.items():
        record = records.get(sid)
        # The server assigns a record ID on the first successful craft.
        record_id, count = '', 0
        if record is not None:
            record_id, count = equipment_id(record), record.get('BuyCount')
            if not record_id or type(count) is not int or count < 0:
                reasons.append(name + '配方记录不完整')
                continue
        if count >= WEEKLY_LIMIT:
            reasons.append(name + '次数已用完')
            continue
        if _item_count(state, '1') < cost * (100 - DISCOUNT_PERCENT[academy]) // 100:
            reasons.append(name + '金币不足')
            continue
        if stock is None:
            stock = _materials(client)
        rare, epic = plans[level]
        rows = stock[2][:rare] + stock[3][:epic]
        base = sum(140 if row['ClassLV'] == 2 else 175 for row in rows)
        if len(rows) != rare + epic or (base * (100 + BONUS_PERCENT[level]) + 99) // 100 < threshold:
            reasons.append(name + '材料不足')
            continue
        return (sid, record_id, count, rows), name + '可炼制'
    return None, ' · '.join(reasons)


def status(client, runtime):
    plan, note = _plan(client, runtime)
    return {'ready': plan is not None, 'nextMs': None, 'note': note}


def task(client, params, runtime):
    from .equipment_sale import equipment_id
    from .tasks import _collect_items, _fmt_items, _to_send_format
    plan, note = _plan(client, runtime)
    if not plan:
        return {'ok': True, 'skipped': True, 'detail': note}
    sid, record_id, used, rows = plan
    payload = client._auth_data({'CommodityID': sid, 'RecordID': record_id, 'CostMaterials': [
        {'DropID': '', 'DropIndex': 0, 'Equipment': _to_send_format(row)} for row in rows]})
    keys = {equipment_id(row) for row in rows}
    pending = client._equipment_sale_pending
    pending.update(keys)
    runtime['unconfirmed'] = True
    try:
        response = client.call('StoreHandler.Craft', payload)
    except (TaskDeferred, GameMessage):
        runtime.pop('unconfirmed')
        pending.difference_update(keys)
        raise
    record = response.get('CommodityRecord') if isinstance(response, dict) else None
    confirmed_id = equipment_id(record)
    if (not confirmed_id or (record_id and confirmed_id != record_id) or record.get('StaticID') != sid
            or record.get('Store') != 'CraftCharm' or record.get('BuyCount') != used + 1
            or {equipment_id(x.get('Equipment')) for x in response.get('CostItems') or []
                if isinstance(x, dict) and x.get('Equipment')} != keys):
        raise GameError('炼制结果待重登确认')
    runtime.pop('unconfirmed')
    pending.difference_update(keys)
    items = {}
    _collect_items((response.get('Drop') or {}).get('Items') or [], items)
    return {'ok': True, 'detail': f'{RECIPES[sid][0]}（本周 {used + 1}/{WEEKLY_LIMIT}）· {_fmt_items(items)}'}
