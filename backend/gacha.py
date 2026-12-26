"""Current summon pools and explicit, cancellable single-draw jobs."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import random
import re
import threading
import time
import uuid

from . import config, runtime_data as resources, game_clock
from . import gacha_milestones, inventory_sale
from .game_client import GameError, GameMessage, TaskDeferred, _instance_id
from .game_data import activity_open
from .logutil import log, network_error_message
from .task_state import account_task, task_step


def build_free_bonuses(statuses):
    bonuses = {}
    for row in statuses:
        if row.get('Type') != 'SummonTimes':
            continue
        value = row.get('Value', '')
        if not re.fullmatch(r'[0-9]+', value) or not row.get('ConditionValue'):
            raise ValueError(f'免费招募加成 {row["ID"]} 配置无效')
        bonuses[row['ID']] = {'pool': row['ConditionValue'], 'count': int(value)}
    return bonuses


def _star(value):
    if isinstance(value, str) and re.fullmatch(r'[1-6]', value):
        return int(value)
    return value if type(value) is int and 1 <= value <= 6 else None


def build_stars(tables):
    """Summon stars are direct values, separate from sd_Item's item rarity."""
    stars = {}
    for kind, field in (('Role', 'InitStar'), ('Artifact', 'Star')):
        for sid, row in tables.get(kind, {}).items():
            if field == 'InitStar' and row.get('IsHero') != '1':
                continue
            value = _star(row.get(field))
            if value is not None:
                stars[sid] = value
    return stars


def build_history_pools(commodities, activities, loc, drop_tags=None):
    """Include ended UP pools; their logs remain queryable after the sale ends."""
    pools, mystic_limits = {}, set()
    for row in commodities:
        if row.get('Store') != 'Summon':
            continue
        sid = row['ID']
        activity = activities.get(row.get('ActivityID'), {})
        category = ('normal' if sid == 'NormalSummon' else
                    'galaxy' if sid == 'GalaxySummon' else
                    'up' if ((activity.get('Type') in {'SummonPickUp', 'MultiSummon'}
                             and not sid.startswith('FriendSummon'))
                             or sid.startswith('AcyivitySummon') and row.get('GuaranteedRoleIDs')) else None)
        if sid.startswith('TestSummon'):
            continue
        if activity.get('Type') in {'SummonMystic', 'MultiSummonMystic'}:
            mystic_limits.add(int(row.get('GuaranteedCount') or 0))
        if category:
            pools[sid] = {'id': sid, 'category': category,
                          'name': re.sub(r'<[^>]*>', '', loc.get(row.get('Name'), sid)),
                          'guarantee': int(row.get('GuaranteedCount') or 0)}
        if category == 'up' and activity.get('Type') != 'MultiSummon':
            roles = list(filter(None, row.get('GuaranteedRoleIDs', '').split('~')))
            artifacts = list(filter(None, activity.get('SummonArtifactID', '').split('~')))
            if not activity and drop_tags:
                artifacts = sorted(tag for tag in drop_tags.get(row.get('Drops'), ())
                                   if re.fullmatch(r'A[0-9]{4}', tag))
            if roles or artifacts:
                pools[sid]['featured'] = {'role': roles, 'artifact': artifacts}
    pools['MysticSummon'] = {'id': 'MysticSummon', 'category': 'mystic', 'name': '神秘招募',
                             'guarantee': next(iter(mystic_limits)) if len(mystic_limits) == 1 else 0}
    return pools


def build_rating_rules(commodities, drops, history, items):
    by_drop = {}
    for row in drops:
        if row.get('GroupWeight'):
            by_drop.setdefault(row['DropID'], []).append(row)
    members = {}
    for item in items:
        for tag in (item.get('Tags') or '').split('~'):
            if tag:
                members.setdefault(tag, set()).add(item['ID'])

    rules, mystic = {}, set()
    for commodity in commodities:
        sid = commodity['ID']
        if commodity.get('Store') != 'Summon':
            continue
        pool = history.get(sid, {})
        category = pool.get('category')
        if not category and sid.startswith(('MysticSummon', 'MultiSummonMystic')):
            category = 'mystic'
        if not category:
            continue
        rows = by_drop.get(commodity.get('Drops'), [])
        selected = dict(re.findall(r'(RoleDropID|ArtifactDropID):"([^"]+)"', commodity.get('DynamicField1') or ''))
        featured = pool.get('featured', {})
        roles = set(featured.get('role') or (commodity.get('GuaranteedRoleIDs') or '').split('~')) - {''}
        artifacts = set(featured.get('artifact', []))
        role_weight = artifact_weight = 0.0
        for row in rows:
            tag = row['TagString']
            weight = float(row['GroupWeight'])
            candidates = members.get(tag, {tag})
            if (category == 'normal' and tag in ('Star5', 'MLStar5')
                    or category == 'galaxy' and tag == 'MLStar5'
                    or category in ('up', 'mystic') and candidates <= roles):
                role_weight += weight
            elif (category == 'normal' and tag == 'Art5'
                  or category == 'up' and candidates <= artifacts):
                artifact_weight += weight
        # Selectable banners inject extra weighted groups. Their five-star roles
        # can only come from the selected group. Shared logs omit the selected bonds.
        extra = {key: sum(float(r['GroupWeight']) for r in by_drop.get(drop_id, []))
                 for key, drop_id in selected.items()}
        role_weight += extra.get('RoleDropID', 0)
        total = sum(float(r['GroupWeight']) for r in rows) + sum(extra.values())
        if not total or not role_weight:
            continue
        rule = {'role': round(role_weight / total, 12), 'artifact': round(artifact_weight / total, 12),
                'guarantee': int(commodity.get('GuaranteedCount') or 0)}
        if category == 'mystic':
            mystic.add((rule['role'], rule['guarantee']))
        else:
            if selected:
                rule['selectedArtifactRate'] = round(extra.get('ArtifactDropID', 0) / total, 12)
            rules[sid] = rule
    # Mystic history is shared across rotations, so its rate must agree.
    if len(mystic) == 1:
        role, guarantee = mystic.pop()
        rules['MysticSummon'] = {'role': role, 'artifact': 0, 'guarantee': guarantee}
    return rules


def connected_artifacts(roles):
    result = {}
    for row in roles:
        fields = ' '.join(v for k, v in row.items() if k.startswith('DynamicField') and v)
        match = re.search(r'ConnectArtifact#(A\d+)', fields)
        if match:
            result[row['ID']] = match[1]
    return result


def build_catalog(commodities, activities, drops, names, stars, loc, catalog="", *, server_statuses=(),
                  items=(), role_rows=(), stores=()):
    activities = {row['ID']: row for row in activities}
    drops_by_id = {}
    for row in drops:
        drops_by_id.setdefault(row['DropID'], set()).add(row.get('TagString', ''))
    links = connected_artifacts(role_rows)
    mystic_elements = {row['ID']: row['Element'] for row in role_rows
                       if row.get('IsHero') == '1' and stars.get(row['ID']) == 5
                       and row.get('Element') in ('Light', 'Dark')}
    shop_currencies = {shop['ID']: shop.get('CurrencyIDs', '') for shop in stores}
    role_tags = {row['ID']: set((row.get('Tags') or '').split('~')) | {row['ID']}
                 for row in items if row['ID'] in links or row['ID'] in mystic_elements}
    pools = {}
    for row in commodities:
        aid = row.get('ActivityID', '')
        activity = activities.get(aid, {})
        roles = list(filter(None, row.get('GuaranteedRoleIDs', '').split('~')))
        pool_id = row.get('ID', '')
        activity_type = activity.get('Type')
        combination = activity_type == 'MultiSummon' and not pool_id.startswith(('MultiSummonNewbie', 'TestSummon'))
        mystic_selection = activity_type == 'MultiSummonMystic' and not pool_id.startswith('TestSummon')
        supported = (
            combination or mystic_selection or pool_id in {'NormalSummon', 'GalaxySummon'}
            or activity_type == 'SummonPickUp' and (roles or pool_id.startswith('FriendSummon'))
            or activity_type == 'SummonMystic' and len(roles) == 1
            or pool_id.startswith('AcyivitySummon') and len(roles) == 1
        )
        if row.get('Store') != 'Summon' or not supported:
            continue
        if any(row.get(key) for key in ('Condition', 'Cost', 'Discount', 'VersionControl')):
            continue
        if row.get('OutList') in ('1', 'true', 'True'):
            continue
        prices = []
        for suffix in ('', '2'):
            sid, amount = row.get('PriceItemID' + suffix), row.get('Price' + suffix)
            if sid and amount:
                amount = int(amount)
                if amount <= 0:
                    raise ValueError('抽卡价格无效')
                prices.append({'item': sid, 'name': names.get(sid, sid), 'count': amount})
        if not prices:
            continue
        if combination or mystic_selection:
            info = row.get('DynamicField1') or ''
            role_drop = re.search(r'RoleDropID:"([^"]+)"', info)
            slots = re.search(r'MaxSelectCount:(\d+)', info)
            if not slots or not role_drop:
                continue
            slot_count = int(slots[1])
            tags = drops_by_id.get(role_drop[1], set())
            eligible = mystic_elements if mystic_selection else links
            candidates = {sid: names.get(sid, sid) for sid, member_tags in role_tags.items()
                          if sid in eligible and member_tags & tags}
            if not 0 < slot_count <= len(candidates) or (mystic_selection and slot_count != 1):
                continue
        artifacts = list(filter(None, activity.get('SummonArtifactID', '').split('~')))
        if not activity and drops_by_id:
            artifacts = sorted(tag for tag in drops_by_id.get(row.get('Drops'), ())
                               if re.fullmatch(r'A[0-9]{4}', tag))
        drop_tags = drops_by_id.get(row.get('Drops'), set())
        if any(artifact not in names and artifact not in drop_tags for artifact in artifacts):
            raise ValueError(f'卡池 {pool_id} 的 UP 羁绊配置不一致')
        pools[row['ID']] = {
            'id': pool_id, 'name': loc.get(row.get('Name'), pool_id),
            'category': ('mystic' if mystic_selection or activity_type == 'SummonMystic' else
                         'galaxy' if pool_id == 'GalaxySummon' else
                         'friend' if pool_id.startswith('FriendSummon') else
                         'normal' if pool_id == 'NormalSummon' else 'up'),
            'activities': list(dict.fromkeys(filter(None, [aid, *row.get('ActivityIDs', '').split('~')]))),
            'prices': prices, 'freeCount': int(row.get('FreeCount') or 0),
            'guarantee': int(row.get('GuaranteedCount') or 0),
            'roles': [{'id': sid, 'name': names.get(sid, sid), 'star': stars.get(sid),
                       'image': f'/assets/avatars/{sid}.png'} for sid in roles],
            'artifacts': [{'id': artifact, 'name': names.get(artifact, artifact),
                           'star': stars.get(artifact),
                           'image': f'/assets/gacha/artifacts/{artifact}.webp'} for artifact in artifacts],
        }
        if combination or mystic_selection:
            pools[pool_id].update(candidates=candidates, slots=slot_count)
        if mystic_selection:
            pools[pool_id].update(selectionMode='mystic', candidateElements={sid: mystic_elements[sid]
                                                                            for sid in candidates})
        elif combination:
            token = shop_currencies.get(pool_id)
            if token and token in names:
                pools[pool_id]['token'] = {'item': token, 'name': names[token]}
    used = {aid for pool in pools.values() for aid in pool['activities']}
    history = build_history_pools(commodities, activities, loc, drops_by_id)
    return {'schema': 1, 'catalog': catalog, 'pools': pools, 'stars': stars,
            'historyPools': history, 'ratingRules': build_rating_rules(commodities, drops, history, items),
            'connectedArtifacts': links,
            'freeBonuses': build_free_bonuses(server_statuses),
            'activities': {aid: {'IsUnlimitTime': activities.get(aid, {}).get('IsUnlimitTime', '')}
                           for aid in used}}


@resources.cached
def catalog():
    value = resources.read_json('assets/game_config.json', {}).get('gacha')
    root = Path(os.environ.get('ARK_ASSET_ROOT') or Path(__file__).resolve().parents[1])
    bundled = json.loads((root / 'assets/game_config.json').read_text(encoding='utf-8')).get('gacha', {})
    current = resources.snapshot().manifest.get('catalog', '')
    bundled_catalog = bundled.get('catalog', '')
    current_revision = re.fullmatch(r'catalog_(\d+)', current)
    bundled_revision = re.fullmatch(r'catalog_(\d+)', bundled_catalog)
    use_bundled = value is None or not current or not bundled_catalog
    if value is not None and current and bundled_catalog:
        use_bundled = current == bundled_catalog or bool(
            current_revision and bundled_revision
            and int(current_revision.group(1)) <= int(bundled_revision.group(1)))
    if use_bundled:
        # A runtime snapshot may have been compiled before this gacha catalog was complete.
        value = bundled
    return value if isinstance(value, dict) and value.get('schema') == 1 else {}


@resources.cached
def star_index():
    value = catalog().get('stars')
    if isinstance(value, dict):
        return value
    # Older compiled snapshots already contain these official fields in battle
    # tables, so they can supply correct stars before the next data rebuild.
    return build_stars(resources.read_json('assets/abyss_battle_static.json', {}).get('tables', {}))


def balance(state, sid):
    return next((max(0, int(row.get('Count') or 0)) for row in
                 (state.get('ItemContainer') or {}).get('Items', []) if row.get('StaticID') == sid), 0)


def contract_prices(pool, prefer_exclusive=True):
    """Optionally keep pool-specific contracts ahead of the ordinary contract."""
    if not prefer_exclusive:
        ordinary = [price for price in pool['prices'] if price['item'] == '5']
        return ordinary or list(pool['prices'])
    return sorted(pool['prices'], key=lambda price: price['item'] == '5')


def record(state, pool_id):
    return next((row for row in (state.get('StoreRecordContainer') or {}).get('Records', [])
                 if row.get('Store') == 'Summon' and row.get('StaticID') == pool_id), None)


def record_id(row):
    value = row.get('_id')
    return value.get('$oid') if isinstance(value, dict) else value


def free_quota(state, pool, *, now_ms=None):
    """Match CommodityRecord.GetAllFreeBuyCount using live server-status bonuses."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    total = pool['freeCount']
    saved = record(state, pool['id']) or {}
    used = saved.get('FreeBuyCount', 0)
    if any(type(value) is not int or value < 0 for value in (total, used)):
        raise GameError('免费招募次数无效，请重新登录同步')
    bonuses = catalog().get('freeBonuses')
    if not isinstance(bonuses, dict):
        raise GameError('免费招募加成资料尚未更新，请等待游戏数据更新')
    statuses = (state.get('StatusContainer') or {}).get('List') or []
    if not isinstance(statuses, list):
        raise GameError('免费招募加成状态无效，请重新登录同步')
    for status in statuses:
        if not isinstance(status, dict):
            raise GameError('免费招募加成状态无效，请重新登录同步')
        bonus = bonuses.get(status.get('StaticID'))
        if not bonus or bonus['pool'] != pool['id']:
            continue
        end = status.get('EndTime')
        end = end.get('$date') if isinstance(end, dict) else end
        if type(end) is not int or end < 0:
            raise GameError('免费招募加成到期时间未确认，请重新登录同步')
        # Do not start a request with a bonus about to expire in transit.
        if end > now_ms + game_clock.TASK_BOUNDARY_GRACE_MS:
            total += bonus['count']
    return {'total': total, 'used': used, 'remaining': max(0, total - used)}


def pool_open(pool, state, now=None):
    if pool.get('slots') and not any(row.get('ActivityID') == pool['activities'][0] for row in
            (state.get('ActivityDBSettingContainer') or {}).get('SettingList', [])):
        return False
    return all(activity_open(aid, state, now=time.time() if now is None else now,
                             tables={'Activity': catalog().get('activities', {})})
               for aid in pool['activities'])


def selected_targets(pool, saved):
    selected = saved.get('SummonRoleIDs') or []
    if pool.get('selectionMode') == 'mystic':
        if (not isinstance(selected, list) or len(selected) != 1 or not isinstance(selected[0], str)
                or selected[0] not in pool['candidates']):
            return [], []
        sid = selected[0]
        return [{'id': sid, 'name': pool['candidates'][sid], 'image': f'/assets/avatars/{sid}.png'}], []
    names = resources.read_json('backend/item_names.json', {})
    links = catalog()['connectedArtifacts']
    roles, artifacts = [], []
    for sid in selected:
        if sid not in pool['candidates'] or sid not in links:
            continue
        aid = links[sid]
        roles.append({'id': sid, 'name': pool['candidates'][sid], 'image': f'/assets/avatars/{sid}.png'})
        artifacts.append({'id': aid, 'name': names.get(aid, aid), 'image': f'/assets/gacha/artifacts/{aid}.webp'})
    return roles, artifacts


def options(state, *, now=None):
    result = []
    settings = {row.get('ActivityID'): row for row in
                (state.get('ActivityDBSettingContainer') or {}).get('SettingList', [])}
    for definition in catalog().get('pools', {}).values():
        if not pool_open(definition, state, now=now):
            continue
        row = deepcopy(definition)
        saved = record(state, row['id']) or {}
        if row.get('slots'):
            row['roles'], row['artifacts'] = selected_targets(row, saved)
            book = (state.get('CollectBook') or {}).get('Datas')
            known = {entry.get('StaticID') for entry in book or []}
            row['collectionKnown'] = isinstance(book, list)
            row['selected'] = saved.get('SummonRoleIDs') or []
            if row.get('selectionMode') == 'mystic':
                elements = row.pop('candidateElements')
                row['candidates'] = {sid: {'name': name, 'element': elements[sid], 'roleOwned': sid in known}
                                     for sid, name in row['candidates'].items()}
                row['locked'] = False
            else:
                links = catalog()['connectedArtifacts']
                names = resources.read_json('backend/item_names.json', {})
                row['candidates'] = {
                    sid: {'name': name, 'bond': links[sid], 'bondName': names.get(links[sid], links[sid]),
                          'roleOwned': sid in known, 'bondOwned': links[sid] in known}
                    for sid, name in row['candidates'].items()}
                row['locked'] = bool(saved.get('BuyCount') or saved.get('FreeBuyCount'))
            if row.get('token'):
                row['token']['balance'] = balance(state, row['token']['item'])
        for target in (*row['roles'], *row['artifacts']):
            target['star'] = _star(star_index().get(target['id']))
        row['prices'] = [{**price, 'balance': balance(state, price['item'])} for price in contract_prices(row)]
        try:
            quota = free_quota(state, row, now_ms=None if now is None else int(now * 1000))
            row.update(freeCount=quota['total'], freeRemaining=quota['remaining'])
        except GameError as error:
            row.update(freeRemaining=0, freeError=str(error))
        row['guaranteedCount'] = int(saved.get('GuaranteedCount') or 0)
        row['order'] = min((int(settings.get(aid, {}).get('Order') or 0) for aid in row['activities']), default=999)
        result.append(row)
    return sorted(result, key=lambda row: (row['order'], row['id']))


def normalize(value):
    if not isinstance(value, dict):
        raise GameError('抽卡设置无效')
    count = value.get('count')
    if isinstance(count, bool) or not re.fullmatch(r'[1-9][0-9]{0,3}', str(count)):
        raise GameError('抽取次数须为 1–9999 的整数')
    pool_id = value.get('poolId')
    pool = catalog().get('pools', {}).get(pool_id) if isinstance(pool_id, str) else None
    if not pool or not pool['prices']:
        raise GameError('请选择有效的卡池')
    role, artifact = value.get('stopRole') is True, value.get('stopArtifact') is True
    if pool.get('selectionMode') == 'mystic' and artifact:
        raise GameError('精选神秘招募只能设置团员保证目标')
    if not pool.get('slots') and (role and not pool['roles'] or artifact and not pool['artifacts']):
        raise GameError('该卡池没有所选的 UP 目标')
    return {'poolId': pool_id, 'count': int(count),
            'stopRole': role, 'stopArtifact': artifact,
            'preferExclusive': value.get('preferExclusive', True) is True,
            'autoMilestones': value.get('autoMilestones') is True,
            'autoSellRoles': value.get('autoSellRoles') is True,
            'autoSellArtifacts': value.get('autoSellArtifacts') is True}


class Unconfirmed(GameError):
    pass


def results(response):
    """VirtualDrop can contain the only copy of a successfully summoned hero."""
    output, seen = [], set()
    for field in ('Drop', 'VirtualDrop'):
        value = response.get(field) or {}
        if not isinstance(value, dict) or not isinstance(value.get('Items', []), list):
            raise Unconfirmed('抽卡结果格式异常')
        for entry in value.get('Items', []):
            if not isinstance(entry, dict):
                raise Unconfirmed('抽卡结果格式异常')
            for key, kind in (('RoleData', 'role'), ('Artifact', 'artifact')):
                obj = entry.get(key)
                if not isinstance(obj, dict):
                    continue
                sid = obj.get('StaticID')
                if not isinstance(sid, str) or not sid:
                    raise Unconfirmed('抽卡结果缺少编号')
                oid = obj.get('_id')
                oid = oid.get('$oid') if isinstance(oid, dict) else oid
                identity = (kind, str(oid)) if oid else (kind, json.dumps(obj, sort_keys=True))
                if identity in seen:
                    continue
                seen.add(identity)
                names = resources.read_json('backend/item_names.json', {})
                output.append({'kind': kind, 'id': sid, 'name': names.get(sid, sid),
                               'star': _star(obj.get('Star')) or _star(star_index().get(sid)),
                               'virtual': field == 'VirtualDrop'})
    return output


def result_label(row):
    star = f"{row['star']}★ " if row['star'] else ''
    kind = '团员' if row['kind'] == 'role' else '羁绊'
    return f"{star}{kind}·{row['name']}"


def record_confirmed_draws(client, pool, response, found):
    callback = getattr(client, 'summon_result_callback', None)
    if callback:
        try:
            callback(pool, response, found)
        except Exception:
            # A local history failure must never retry or invalidate a settled purchase.
            log.exception('[summon-history] could not save confirmed draws for %s', pool['id'])


def _sell_drawn_copy(client, result, response, rule, owned_before):
    """Apply the toolbox reserve to the confirmed new instance from this draw."""
    if result['virtual'] or result['star'] not in (3, 4):
        return False
    role = result['kind'] == 'role'
    field = 'RoleData' if role else 'Artifact'
    entries = (response.get('Drop') or {}).get('Items') or []
    ids = {_instance_id(row) for row in (entry.get(field) for entry in entries)
           if isinstance(row, dict) and row.get('StaticID') == result['id']}
    ids.discard(None)
    ids.difference_update(owned_before)
    if len(ids) != 1:
        return False
    client._ensure_request_transport()
    with client._call_serial_lock:
        matches = inventory_sale.preview(client, result['kind'], rule, only=ids)['ids']
        if len(matches) != 1 or matches[0] not in ids:
            return False
        if role:
            client.sell_roles(matches)
        else:
            client.sell_artifacts(matches)
    return True


def settle(response, pool, currency, previous, free):
    if free:
        return settle_free(response, pool, previous, 1)[0], 0
    if not isinstance(response, dict):
        raise Unconfirmed('未收到有效的抽卡响应')
    found = results(response)
    saved = response.get('CommodityRecord') or {}
    if len(found) != 1 or not isinstance(saved, dict) or saved.get('StaticID') != pool['id'] or saved.get('Store') != 'Summon':
        raise Unconfirmed('抽卡结果或卡池记录不完整')
    if saved.get('BuyCount') != int(previous.get('BuyCount') or 0) + 1:
        raise Unconfirmed('抽卡计数未能确认')
    costs = response.get('CostItems') or []
    if not isinstance(costs, list):
        raise Unconfirmed('抽卡消耗未能确认')
    spent = {}
    for entry in costs:
        item = entry.get('Item') if isinstance(entry, dict) else None
        if not isinstance(item, dict) or not isinstance(item.get('Count'), int) or isinstance(item['Count'], bool):
            raise Unconfirmed('抽卡消耗未能确认')
        sid = item.get('StaticID')
        spent[sid] = spent.get(sid, 0) + item['Count']
    price = next(price['count'] for price in pool['prices'] if price['item'] == currency)
    if spent != {currency: price}:
        raise Unconfirmed('实际抽卡消耗与所选契约不一致')
    now_item = next((entry.get('NowItem') for entry in costs
                     if (entry.get('NowItem') or {}).get('StaticID') == currency), None)
    if not now_item or not isinstance(now_item.get('Count'), int) or now_item['Count'] < 0:
        raise Unconfirmed('抽后契约余额未能确认')
    return found[0], price


def settle_free(response, pool, previous, count):
    """Confirm the entire free batch before allowing another request."""
    if not isinstance(response, dict):
        raise Unconfirmed('未收到有效的免费招募响应')
    costs = response.get('CostItems')
    if costs is not None and (not isinstance(costs, list) or costs):
        raise Unconfirmed('本次并非免费或消耗未确认，已暂停免费招募')
    saved = response.get('CommodityRecord')
    if (not isinstance(saved, dict) or saved.get('StaticID') != pool['id']
            or saved.get('Store') != 'Summon'):
        raise Unconfirmed('免费招募卡池记录不完整')
    saved_id, previous_id = record_id(saved), record_id(previous)
    if not isinstance(saved_id, str) or not saved_id or previous_id and saved_id != previous_id:
        raise Unconfirmed('免费招募卡池记录标识未能确认')
    used = saved.get('FreeBuyCount')
    if type(used) is not int or used != previous['FreeBuyCount'] + count:
        raise Unconfirmed('免费招募计数未能确认')
    try:
        found = results(response)
    except (TypeError, ValueError, KeyError) as error:
        raise Unconfirmed('免费招募掉落格式无效') from error
    if len(found) != count:
        raise Unconfirmed('免费招募掉落数量未能确认')
    return found


class JobManager:
    def __init__(self, account_lookup=None):
        self._lookup = account_lookup
        self._lock = threading.RLock()
        self._jobs, self._latest, self._events, self._uncertain = {}, {}, {}, {}
        self._sequence = 0

    def _current(self, acc):
        if self._lookup:
            return self._lookup(acc.email) is acc
        from . import accounts
        return accounts.get(acc.email) is acc

    def blocked(self, acc):
        with self._lock:
            return self._uncertain.get(acc.email) == (acc, acc.state_revision)

    def change_selection(self, acc, pool_id, role, expected, remove):
        from .tasks import _buy_payload, _synth_record
        with account_task(acc, "设置招募目标"), resources.pin():
            if not self._current(acc) or not acc.client.is_connected():
                raise GameError('账号会话已变化，请重新打开抽卡页')
            if self.status(acc)['running'] or self.blocked(acc):
                raise GameError('当前抽卡状态不允许更换招募目标')
            state = acc.client.account_state or {}
            pool = catalog()['pools'].get(pool_id) if isinstance(pool_id, str) else None
            if not pool or not pool.get('slots') or not pool_open(pool, state, now=game_clock.now_ms(acc.client) / 1000):
                raise GameError('该自选卡池未开放')
            mystic = pool.get('selectionMode') == 'mystic'
            saved = record(state, pool_id)
            if saved is None:
                saved = _synth_record(pool_id, 'Summon')
                saved['LastResetTime'] = {'$date': game_clock.now_ms(acc.client)}
            selected = saved.get('SummonRoleIDs') or []
            if not mystic and (saved.get('BuyCount') or saved.get('FreeBuyCount')):
                raise GameError('已进行首次招募，组合已锁定')
            if expected != selected:
                raise GameError('招募目标已变化，请核对后再选择')
            if not isinstance(role, str) or role not in pool['candidates'] or type(remove) is not bool:
                raise GameError('请选择该卡池的候选团员')
            payload = _buy_payload(acc.client, saved, extra={'SelectRoleID': role})
            if mystic:
                if remove:
                    raise GameError('请选择新的保证目标')
                wanted = [role]
                if selected == wanted:
                    return
                profile = getattr(acc.client, '_login_common', config.LOGIN_COMMON_WEBGL)
                payload.update(Platform=profile['Platform'], LoginType=profile['LoginType'])
                route = 'StoreHandler.ClearAllAndSelectSummonRole'
            else:
                if remove != (role in selected) or not remove and len(selected) >= pool['slots']:
                    raise GameError('当前组合无法进行此操作')
                wanted = [sid for sid in selected if sid != role] if remove else [*selected, role]
                route = 'StoreHandler.' + ('DeleteSelectSummonRole' if remove else 'SelectSummonRole')
            revision = acc.state_revision
            try:
                response = acc.client.call(route, payload)
                updated = response.get('CommodityRecord') or {}
                if (updated.get('Store') != 'Summon' or updated.get('StaticID') != pool_id or
                        updated.get('SummonRoleIDs', []) != wanted or not record_id(updated)):
                    raise Unconfirmed('招募目标响应不完整')
                if mystic:
                    existing_id = record_id(saved)
                    if response.get('CostItems') or (existing_id and record_id(updated) != existing_id):
                        raise Unconfirmed('更换保证目标后的卡池记录异常')
                    for key in ('BuyCount', 'FreeBuyCount', 'GuaranteedCount'):
                        count = updated.get(key)
                        if type(count) is not int or count < 0 or (existing_id and count != saved.get(key, 0)):
                            raise Unconfirmed('更换保证目标后的卡池计数异常')
                acc.client._apply_commodity_record(response)
                if record(state, pool_id) != updated:
                    raise Unconfirmed('招募目标记录未同步')
            except (GameMessage, TaskDeferred):
                raise
            except Exception as error:
                with self._lock:
                    self._uncertain[acc.email] = (acc, revision)
                detail = network_error_message(error, '招募目标变更结果未确认') or '招募目标变更结果未确认'
                raise GameError(detail + '，请重新登录同步') from error

    def status(self, acc):
        with self._lock:
            job = self._jobs.get((acc.email, self._latest.get(acc.email)))
            if job is None or job['_account'] is not acc:
                return {'state': 'idle', 'running': False, 'completed': 0, 'requested': 0,
                        'message': '等待开始', 'results': [], 'blocked': self.blocked(acc)}
            value = {**deepcopy({k: v for k, v in job.items() if not k.startswith('_') and k != 'results'}),
                     'results': deepcopy(job['results'][-10:]), 'blocked': self.blocked(acc)}
            value['balances'] = {price['item']: balance(acc.client.account_state or {}, price['item'])
                                 for price in job['_pool']['prices']}
            token = job['_pool'].get('token')
            if token:
                value['balances'][token['item']] = balance(acc.client.account_state or {}, token['item'])
            saved = record(acc.client.account_state or {}, job['params']['poolId']) or {}
            value['guaranteedCount'] = int(saved.get('GuaranteedCount') or 0)
            value['milestones'] = gacha_milestones.tracks(
                acc.client.account_state or {}, job['_pool'], game_clock.now_ms(acc.client) / 1000,
                gacha_milestones.pending_claims(acc))
            if value['state'] == 'uncertain' and not value['blocked']:
                value.update(state='stopped', message='登录同步已完成，可重新设置抽数后开始')
            return value

    def claim_milestones(self, acc, pool_id):
        with account_task(acc, "领取累计招募奖励"), resources.pin():
            if not self._current(acc) or not acc.client.is_connected():
                raise GameError('账号已断联，请先重新登录')
            if self.status(acc)['running'] or self.blocked(acc):
                raise GameError('请等待本轮抽卡结束或同步后再领取')
            pool = catalog().get('pools', {}).get(pool_id) if isinstance(pool_id, str) else None
            if not pool or not pool_open(pool, acc.client.account_state or {},
                                         now=game_clock.now_ms(acc.client) / 1000):
                raise GameError('该卡池尚未开放或已经结束')
            with acc._request_scope():
                return gacha_milestones.claim(acc, pool)

    def start(self, acc, value, request_id):
        if not isinstance(request_id, str):
            raise GameError('缺少抽卡请求标识，请重新打开页面')
        try:
            request_id = str(uuid.UUID(request_id))
        except ValueError:
            raise GameError('抽卡请求标识无效') from None
        with self._lock:
            prior = self._jobs.get((acc.email, request_id))
            if prior:
                if prior['_account'] is not acc:
                    raise GameError('登录会话已变更，请重新开始')
                if self._latest.get(acc.email) == request_id:
                    return self.status(acc)
                return {**deepcopy({k: v for k, v in prior.items() if not k.startswith('_')}),
                        'blocked': self.blocked(acc)}
            if self.status(acc)['running']:
                raise GameError('当前账号已有抽卡任务正在运行')
            if not self._current(acc) or not acc.client.is_connected():
                raise GameError('账号已断联，请先重新登录')
            if self.blocked(acc):
                raise GameError('上次抽卡结果未确认，等待登录同步刷新')
            params = normalize(value)
            sale_rules = {}
            for key, kind in (('autoSellRoles', 'role'), ('autoSellArtifacts', 'artifact')):
                if params[key]:
                    rule = value.get(kind + 'SaleRule')
                    if not isinstance(rule, dict):
                        raise GameError('缺少自动分解规则，请重新打开招募页')
                    sale_rules[kind] = deepcopy(rule)
            pool = catalog()['pools'][params['poolId']]
            selected = None
            if pool.get('slots'):
                saved = record(acc.client.account_state or {}, pool['id']) or {}
                selected = saved.get('SummonRoleIDs') or []
                mystic = pool.get('selectionMode') == 'mystic'
                if (not isinstance(selected, list) or len(selected) != pool['slots']
                        or not all(isinstance(sid, str) and sid in pool['candidates'] for sid in selected)
                        or len(set(selected)) != len(selected)):
                    if mystic:
                        raise GameError('请先选择一名保证目标')
                    raise GameError(f'请先选满 {pool["slots"]} 名组合团员')
                if selected != value.get('selected'):
                    if mystic:
                        raise GameError('保证目标已变化，请核对后再开始')
                    raise GameError('组合已变化，请核对后再开始')
                selected = selected.copy()
            if not pool_open(pool, acc.client.account_state or {},
                             now=game_clock.now_ms(acc.client) / 1000):
                raise GameError('该卡池尚未开放或已经结束，请重新选择')
            event = threading.Event()
            from .maintenance import service as maintenance_service
            maintenance_service.track_event(event)
            self._sequence += 1
            job = {'id': request_id, 'sequence': self._sequence, 'revision': 1,
                   'state': 'running', 'running': True, 'completed': 0,
                   'requested': params['count'], 'params': params, 'poolName': pool['name'],
                   'spent': 0, 'results': [], 'message': '等待账号空闲',
                   '_account': acc, '_revision': acc.state_revision, '_pool': deepcopy(pool), '_selected': selected,
                   '_saleRules': sale_rules}
            self._jobs[(acc.email, request_id)] = job
            self._latest[acc.email] = request_id
            self._events[(acc.email, request_id)] = event
            try:
                threading.Thread(target=self._run, args=(acc, job, event),
                                 name=f'gacha-{request_id[:8]}', daemon=True).start()
            except RuntimeError:
                job.update(state='failed', running=False, message='任务未能启动，请重试')
                self._events.pop((acc.email, request_id), None)
                raise GameError(job['message']) from None
            return self.status(acc)

    def cancel(self, acc, request_id=None):
        with self._lock:
            request_id = request_id or self._latest.get(acc.email)
            job = self._jobs.get((acc.email, request_id))
            event = self._events.get((acc.email, request_id))
            if job and job['_account'] is acc and event and job['running']:
                event.set()
                job.update(state='stopping', message='正在停止，等待当前抽取结果')
                job['revision'] += 1
            return self.status(acc)

    def _check(self, acc, job, event):
        from .updater import service as update_service
        if event.is_set():
            raise GameError('已停止抽卡')
        if not self._current(acc) or acc._stop.is_set() or acc.state_revision != job['_revision']:
            raise GameError('账号会话已变化，抽卡已停止')
        if update_service.is_installing():
            raise GameError('正在更新软件，抽卡已停止')
        if not acc.client.is_connected():
            raise GameError('账号已断联，抽卡已停止')

    def _finish(self, acc, job, message, state='done'):
        with self._lock:
            job.update(state=state, running=False, message=message)
            job['revision'] += 1
        acc.push_log({'id': 'gacha', 'name': '自动抽卡', 'ok': state != 'failed' and state != 'uncertain',
                      'detail': f'{message}（已抽 {job["completed"]}/{job["requested"]}）'}, '')

    def _run(self, acc, job, event):
        from .tasks import _buy_payload, _synth_record
        params = job['params']
        pending = False
        auto_milestones = params.get('autoMilestones', False)

        def claim_milestones(pool):
            nonlocal auto_milestones
            if not auto_milestones or event.is_set():
                return
            try:
                with acc._request_scope():
                    task_step("领取累计招募奖励")
                    result = gacha_milestones.claim(acc, pool, continue_claiming=lambda: not event.is_set())
            except TaskDeferred:
                return
            if error := result.get('error'):
                auto_milestones = False
                acc.push_log({'id': 'gacha_milestones', 'name': '累计招募奖励', 'ok': False, 'detail': error}, '')

        try:
            while job['completed'] < job['requested']:
                self._check(acc, job, event)
                with account_task(acc, "自动抽卡", f'第 {job["completed"] + 1} 抽',
                                  check=lambda: self._check(acc, job, event)):
                    with resources.pin():
                        pool = catalog().get('pools', {}).get(params['poolId'])
                        if not pool or not pool_open(pool, acc.client.account_state or {},
                                                     now=game_clock.now_ms(acc.client) / 1000):
                            raise GameError('卡池已结束或资料已变化，抽卡已停止')
                        if pool != job['_pool']:
                            raise GameError('卡池资料已变化，抽卡已停止，请重新确认设置')
                        if job['completed'] == 0:
                            for kind, rule in job['_saleRules'].items():
                                inventory_sale.preview(acc.client, kind, rule, only=set())
                            claim_milestones(pool)
                            self._check(acc, job, event)
                        state = acc.client.account_state or {}
                        saved = deepcopy(record(state, pool['id']) or _synth_record(pool['id'], 'Summon'))
                        mystic = pool.get('selectionMode') == 'mystic'
                        if pool.get('slots'):
                            if self.blocked(acc) or saved.get('SummonRoleIDs') != job['_selected']:
                                raise GameError('招募目标已变化，请重新确认后开始')
                            roles, artifacts = selected_targets(pool, saved)
                        else:
                            roles, artifacts = pool['roles'], pool['artifacts']
                        free = free_quota(state, pool, now_ms=game_clock.now_ms(acc.client))['remaining'] > 0
                        price = contract_prices(pool)[0] if free else next(
                            (p for p in contract_prices(pool, params['preferExclusive'])
                             if balance(state, p['item']) >= p['count']), None)
                        if price is None:
                            self._finish(acc, job, '契约不足，抽卡已停止')
                            return
                        currency = price['item']
                        with self._lock:
                            job['message'] = f'正在抽取第 {job["completed"] + 1} 次'
                            job['revision'] += 1
                        payload = _buy_payload(acc.client, saved, 1,
                                               {'SelcetCostItemID': '' if free or mystic else currency})
                        owned_before = set()
                        if 'role' in job['_saleRules']:
                            owned_before.update(_instance_id(row) for row in state['RoleDataContainer'].get('Roles', []))
                        if 'artifact' in job['_saleRules']:
                            owned_before.update(_instance_id(row) for row in state['Artifacts'].get('Datas', []))
                        pending = True
                        response = acc.client.call('StoreHandler.BuyCommodity', payload)
                        result, spent = settle(response, pool, currency, saved, free)
                        if pool.get('slots') and response['CommodityRecord'].get('SummonRoleIDs') != job['_selected']:
                            raise Unconfirmed('抽卡后的招募目标未能确认')
                        if mystic:
                            updated = response['CommodityRecord']
                            pity = updated.get('GuaranteedCount')
                            if (type(pity) is not int or not 0 <= pity <= pool['guarantee']
                                    or not record_id(updated) or record_id(updated) != record_id(saved)):
                                raise Unconfirmed('抽卡后的保证招募记录未能确认')
                        pending = False
                        record_confirmed_draws(acc.client, pool, response, [result])
                        # Keep confirmed balances and records even for lightweight clients.
                        acc.client._apply_now_items(response)
                        acc.client._apply_commodity_record(response)
                        acc.client._apply_quest_updates(response)
                        with self._lock:
                            job['completed'] += 1
                            job['revision'] += 1
                            job['spent'] += spent
                            job['guaranteedCount'] = int(response['CommodityRecord'].get('GuaranteedCount') or 0)
                            job['freeRemaining'] = free_quota(
                                state, pool, now_ms=game_clock.now_ms(acc.client))['remaining']
                            result.update(number=job['completed'], cost=spent, currency='' if free else currency)
                            job['results'].append(result)
                            del job['results'][:-100]
                        label = '角色' if result['kind'] == 'role' else '羁绊'
                        star = f'{result["star"]}★ ' if result['star'] else ''
                        line = f'第 {job["completed"]} 抽：{star}{label}·{result["name"]}'
                        line += f'，消耗 {spent} {price["name"]}' if spent else '（免费）'
                        acc.push_log({'id': 'gacha', 'name': '自动抽卡', 'ok': True, 'detail': line}, '')
                        if pool.get('slots') and not mystic and job['completed'] == 1:
                            from .summon_history import service
                            service.remember_combination(acc, pool['id'])
                        sale_rule = job['_saleRules'].get(result['kind'])
                        if sale_rule is not None and not event.is_set():
                            try:
                                task_step("自动分解")
                                sold = _sell_drawn_copy(acc.client, result, response, sale_rule, owned_before)
                            except (GameMessage, GameError) as error:
                                self._finish(acc, job, f'第 {job["completed"]} 抽已完成，自动分解未完成：{error}', 'failed')
                                return
                            if sold:
                                action = '已传送团员' if result['kind'] == 'role' else '已分解羁绊'
                                acc.push_log({'id': 'gacha', 'name': '自动抽卡', 'ok': True,
                                              'detail': f'{action}·{result["name"]}'}, '')
                        claim_milestones(pool)
                        role_hit = params['stopRole'] and result['kind'] == 'role' and result['id'] in [r['id'] for r in roles]
                        artifact_hit = params['stopArtifact'] and result['kind'] == 'artifact' and result['id'] in [r['id'] for r in artifacts]
                        if role_hit or artifact_hit:
                            message = '已抽到保证目标' if mystic else f'已抽到 UP {label}'
                            self._finish(acc, job, f'{message}·{result["name"]}')
                            return
                if job['completed'] < job['requested']:
                    delay = config.get_request_delay_config()
                    seconds = delay.get('ms', 0) / 1000 if delay.get('enabled') else 0
                    seconds *= random.uniform(1 - delay.get('jitter', 0) / 100, 1 + delay.get('jitter', 0) / 100)
                    event.wait(max(.1, seconds))
            self._finish(acc, job, '已达到设定抽数')
        except (GameMessage, TaskDeferred) as error:
            # Explicit server refusals and pre-request scheduling deferrals are not retried.
            from .tasks import _scene_failure_detail
            detail = (_scene_failure_detail(error.msg, '抽卡').replace('挑战失败：', '抽卡失败：', 1)
                      if isinstance(error, GameMessage) else str(error))
            self._finish(acc, job, detail, 'failed')
        except Exception as error:
            if pending:
                log.warning('[gacha] pool=%s result unconfirmed: %s', params['poolId'], error)
                with self._lock:
                    self._uncertain[acc.email] = (acc, job['_revision'])
                detail = network_error_message(error, '本次抽卡结果未确认') or '本次抽卡结果未确认'
                self._finish(acc, job, detail + '，等待登录同步刷新', 'uncertain')
            else:
                if not isinstance(error, GameError):
                    log.exception('[gacha] job failed before request')
                detail = network_error_message(error, '抽卡执行失败') or '抽卡执行失败'
                self._finish(acc, job, str(error) if isinstance(error, GameError) else detail + '，已停止',
                             'stopped' if isinstance(error, GameError) else 'failed')
        finally:
            with self._lock:
                self._events.pop((acc.email, job['id']), None)


manager = JobManager()
