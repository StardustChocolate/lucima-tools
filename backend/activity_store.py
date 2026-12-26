"""Limited event-shop goods, inventory-driven purchases and confirmed settlement."""
from __future__ import annotations

from copy import deepcopy
import re
import time

from . import config, game_clock, runtime_data as resources
from .game_client import GameError, GameMessage, TaskDeferred
from .game_data import enabled, timestamp
from .logutil import network_error_message

TASK_ID = 'activity_store'
DAY_MS = 86_400_000
REGULAR_STORES = ('VIPGift', 'Normal', 'OathCertificate', 'FriendShip', 'MedalHonor')
AUTO_STORE_EXTRAS = {
    'VIPGift': ('VIPGIFT_VIP0',),
    'OathCertificate': ('OathCertificate14', 'OathCertificate13', 'OathCertificate4', 'OathCertificate11'),
}


def build_catalog(stores, commodities, activities, names, loc, catalog_version=''):
    """Keep official shelf order and limits; unlimited exchanges are excluded."""
    definitions = {row['ID']: row for row in activities}
    result = {}

    def text(value):
        return re.sub(r'<[^>]*>', '', str(value or '')).strip()

    for store in stores:
        if store['ID'] in REGULAR_STORES:
            result[store['ID']] = _regular_shop(store, commodities, loc, names)
            continue
        if store.get('Type') != 'SideStory':
            continue
        aid = store.get('ActivityID')
        activity = definitions.get(aid)
        if not activity:
            raise ValueError(f'活动商店 {store["ID"]} 缺少活动配置')
        goods = []
        for row in commodities:
            if row.get('Store') != store['ID']:
                continue
            limit = int(row.get('LimitCount') or -1)
            if limit <= 0:
                continue
            item, currency = row.get('ItemID'), row.get('PriceItemID')
            price, amount = int(row.get('Price') or 0), int(row.get('ItemCount') or 1)
            if not item or not currency or price <= 0 or amount <= 0:
                raise ValueError(f'活动商品 {row["ID"]} 的道具或价格无效')
            # Preserve unfamiliar goods on the shelf, but never spend with a
            # partial interpretation of new pricing or purchase conditions.
            unsupported = any(row.get(key) for key in (
                'PriceItemID2', 'Price2', 'Cost', 'Condition', 'AccountLv', 'VIPLV',
                'LifeTime', 'CDTime', 'IsRandomOnce', 'Discount', 'CostType',
                'ResetCountType', 'OutList'))
            guards = list(dict.fromkeys(filter(None, [
                row.get('ActivityID'), *str(row.get('ActivityIDs') or '').split('~'),
                row.get('VersionControl')])))
            goods.append({'id': row['ID'], 'item': item,
                          'name': text(loc.get(row.get('Name')) or names.get(item) or item),
                          'amount': amount, 'currency': currency, 'price': price,
                          'limit': limit, 'activities': guards,
                          'unsupported': unsupported})
        if goods:
            portrait = re.search(r'\[Icon_Head_S_(H\d+)(?:-\d+)?\]', store.get('Icon') or '')
            result[store['ID']] = {'id': store['ID'], 'activity': aid,
                                  'portrait': portrait[1] if portrait else None,
                                  'name': text(loc.get('T_Chapter_Name_' + aid)
                                               or loc.get(activity.get('Name')) or activity.get('Name') or aid),
                                  'remainDays': int(activity.get('RemainDay') or 0),
                                  'goods': goods}
    used = {shop['activity'] for shop in result.values()}
    used.update(aid for shop in result.values() for row in shop['goods'] for aid in row['activities'])
    return {'schema': 1, 'catalog': catalog_version, 'stores': result,
            'activities': {aid: {key: definitions[aid].get(key, '')
                                 for key in ('IsUnlimitTime', 'RemainDay')}
                           for aid in used if aid in definitions}}


def _regular_shop(store, commodities, loc, names):
    from .tasks import BUY_STORES, STORE_GOODS
    sid = store['ID']
    rows = {r['ID']: r for r in commodities if r.get('Store') == sid}
    goods = []
    selected_goods = [*STORE_GOODS[sid], *AUTO_STORE_EXTRAS.get(sid, ())]
    for key in selected_goods:
        row = rows.get(key)
        if not row or int(row.get('LimitCount') or 0) <= 0:
            continue
        item = row.get('ItemID')
        if sid == 'VIPGift':
            item = '3' if key == 'VIPGIFT_VIP0' else '110'
        condition = row.get('Condition') or ''
        scene = re.fullmatch(r'\{CheckFun:"PassScene",CheckID:"([\w-]+)"\}', condition)
        unsupported = (not item or not row.get('PriceItemID') or int(row.get('Price') or 0) <= 0
                       or row.get('ResetCountType') not in ('Day', 'Week', 'Month')
                       or bool(condition and not scene) or any(row.get(k) for k in
                       ('PriceItemID2', 'Price2', 'Cost', 'CostType', 'Discount', 'AccountLv', 'LifeTime', 'CDTime')))
        goods.append({'id': key, 'name': loc.get(row.get('Name')) or names.get(item) or key,
                      'item': item, 'amount': int(row.get('ItemCount') or 1),
                      'currency': row.get('PriceItemID'), 'price': int(row.get('Price') or 0),
                      'limit': int(row['LimitCount']), 'reset': row.get('ResetCountType'),
                      'activities': list(filter(None, [row.get('ActivityID'), row.get('VersionControl'),
                                                        *(row.get('ActivityIDs') or '').split('~')])),
                      'vip': int(row.get('VIPLV') or 0), 'scene': scene[1] if scene else None,
                      'unsupported': unsupported})
        if row.get('Icon') == 'Icon/Item[activity_on]':
            goods[-1]['icon'] = 'activity_on'
    icon = re.fullmatch(r'Icon/Item\[(\w+)\]', store.get('Icon') or '')
    return {'id': sid, 'name': next(s['name'] for s in BUY_STORES if s['id'] == sid),
            'regular': True, 'activity': store.get('ActivityID'), 'icon': icon[1] if icon else None,
            'shelfOrder': [key for key in rows if key in selected_goods],
            'goods': goods}


@resources.cached
def catalog():
    data = resources.read_json('assets/game_config.json', {}).get('activityStores')
    if not isinstance(data, dict):
        data = {}
    # 1.3.7 also wrote schema 1, but compiled only event shops. Before the
    # background rebuild finishes, prefer complete data from the same release.
    if not any(sid in data.get('stores', {}) for sid in REGULAR_STORES):
        manifest = resources.snapshot().manifest
        package = resources.Snapshot()
        bundled = package.read('assets/game_config.json', {}).get('activityStores') or {}
        current = manifest.get('catalog') or data.get('catalog')
        if (not current or current == bundled.get('catalog')) and bundled.get('schema') == 1 \
                and all(sid in bundled.get('stores', {}) for sid in REGULAR_STORES) \
                and _same_store_source(package, manifest):
            data = bundled
    return data if data.get('schema') == 1 else {'stores': {}, 'activities': {}}


def _same_store_source(package, manifest):
    # A hotfix may reuse the catalog number with different pricing tables.
    active_hash = manifest.get('sources', {}).get('staticdata', {}).get('hash')
    if not active_hash:
        return True
    source = package.read('assets/ark2_skill_static.json', {}).get('source', {})
    return active_hash == source.get('staticdata_content_hash')


def options(value):
    picked = value.get('items') if isinstance(value, dict) else None
    return list(dict.fromkeys(item for item in picked if isinstance(item, str))) if isinstance(picked, list) else []


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _window(aid, settings, definitions, now_ms):
    definition, setting = definitions.get(aid, {}), settings.get(aid)
    if enabled(definition.get('IsUnlimitTime')):
        return True, None, None
    if not setting:
        return False, None, None
    if enabled(setting.get('IsIgnoreTime')):
        return True, None, None
    start, end = (int(timestamp(setting.get(key)) * 1000) for key in ('StartTime', 'EndTime'))
    off_days = int(setting.get('OffDays') or 0)
    if enabled(setting.get('IsRepeat')) or off_days > 0:
        hours = int((end - start) / 3_600_000)
        period = (hours + off_days * 24) * 3_600_000
        if period <= 0:
            raise GameError('活动商店排期无效，请重新登录')
        start += int((now_ms - start) / period) * period
        end = start + hours * 3_600_000
    close = end + int(definition.get('RemainDay') or 0) * DAY_MS
    return start <= now_ms < close, start, close


def _record_index(state):
    records = (state.get('StoreRecordContainer') or {}).get('Records')
    if not isinstance(records, list):
        return None
    index = {}
    for row in records:
        if isinstance(row, dict):
            index.setdefault((row.get('Store'), row.get('StaticID')), []).append(row)
    return index


def _record(records, sid, store, reset=None, now_ms=None):
    from .tasks import _synth_record
    if records is None:
        raise GameError('购买记录缺失，等待登录同步刷新')
    found = records.get((store, sid), [])
    if len(found) > 1 or found and _count(found[0].get('BuyCount')) is None:
        raise GameError('购买记录异常，等待登录同步刷新')
    record = deepcopy(found[0]) if found else _synth_record(sid, store)
    if reset in ('Day', 'Week', 'Month'):
        from .guild_store import cycle, record_stamp
        try:
            stamp = record_stamp(record.get('LastResetTime'))
            if record['BuyCount']:
                stamp = max(stamp, record_stamp(record.get('LastBuyTime')))
            if stamp >= 0 and cycle(stamp, reset) > cycle(now_ms, reset):
                raise ValueError('future cycle')
            if stamp < 0 or cycle(stamp, reset) != cycle(now_ms, reset):
                record.update(BuyCount=0, FreeBuyCount=0, LastResetTime={'$date': now_ms})
        except (GameError, ValueError, OverflowError, OSError) as exc:
            raise GameError('商品周期记录异常，等待登录同步刷新') from exc
    return record


def status(state, params=None, runtime=None, *, now_ms=None):
    state = state or {}
    runtime = runtime if runtime is not None else {}
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    data, selected = catalog(), set(options(params))
    periods = (params.get('periods') or {}) if isinstance(params, dict) else {}
    settings = {row.get('ActivityID'): row for row in
                (state.get('ActivityDBSettingContainer') or {}).get('SettingList') or [] if isinstance(row, dict)}
    inventory = (state.get('ItemContainer') or {}).get('Items')
    balances = {row.get('StaticID'): _count(row.get('Count')) for row in inventory or [] if isinstance(row, dict)}
    pending, insufficient = runtime.get('waitingForLogin') or {}, runtime.get('waitingForBalance') or {}
    held = {value.get('currency') for value in pending.values() if value.get('hold')}
    stores, deadlines = [], []
    from .guild_store import reset_at
    scenes = {r.get('StaticID') for r in (state.get('SceneDataContainer') or {}).get('Scenes') or []
              if r.get('PassCount', 0) > 0 or any(r.get('Stars') or [])}
    vip_level = _count((state.get('VIPInfo') or {}).get('LV')) or 0
    records = _record_index(state)
    for catalog_index, shop in enumerate(data['stores'].values()):
        live, start, close = (_window(shop['activity'], settings, data['activities'], now_ms)
                              if shop['activity'] else (True, None, None))
        if not live:
            if start is not None and start > now_ms:
                deadlines.append(start)
            continue
        if close is not None:
            deadlines.append(close)
        goods = []
        for meta in shop['goods']:
            if meta['limit'] <= 0:
                continue
            available = all(_window(aid, settings, data['activities'], now_ms)[0]
                            for aid in meta['activities'])
            requirement = None
            if vip_level < meta.get('vip', 0):
                requirement = f'需 VIP {meta["vip"]}'
            elif meta.get('scene') and meta['scene'] not in scenes:
                requirement = '需通关 ' + meta['scene'].replace('_', '-')
            available = available and not requirement
            error, bought = None, None
            try:
                bought = _record(records, meta['id'], shop['id'], meta.get('reset'), now_ms)['BuyCount']
            except GameError as exc:
                error = str(exc)
            balance = balances.get(meta['currency'], 0) if isinstance(inventory, list) else None
            remaining = max(0, meta['limit'] - bought) if bought is not None else None
            waiting = meta['id'] in pending or meta['currency'] in held
            short = meta['id'] in insufficient and (balance is None or balance <= insufficient[meta['id']])
            buyable = min(remaining, balance // meta['price']) if remaining is not None and balance is not None and meta['price'] > 0 else 0
            if waiting or short or error or not available or meta['unsupported']:
                buyable = 0
            picked = meta['id'] in selected and (shop.get('regular') or shop['id'] not in periods or periods[shop['id']] == start)
            if picked and meta.get('reset') in ('Day', 'Week', 'Month') and not remaining and not error:
                deadlines.append(reset_at(now_ms, meta['reset']) + 5000)
            goods.append({**meta, 'selected': picked, 'bought': bought,
                          'remaining': remaining, 'balance': balance, 'buyable': buyable,
                          'waiting': waiting, 'error': error, 'available': available,
                          'insufficient': short, 'requirement': requirement})
        currencies = list(dict.fromkeys(row['currency'] for row in goods))
        stores.append({key: value for key, value in shop.items() if key != 'goods'} | {
            'goods': goods, 'catalogIndex': catalog_index, 'startMs': start, 'endMs': close,
            'wallet': {key: balances.get(key, 0) if isinstance(inventory, list) else None for key in currencies}})
    stores.sort(key=lambda shop: (bool(shop.get('regular')), shop['endMs'] is None, -(shop['endMs'] or 0),
                                  REGULAR_STORES.index(shop['id']) if shop.get('regular') else shop['id']))
    targets = [row for shop in stores for row in shop['goods'] if row['selected']]
    unfinished = [row for row in targets if row['remaining'] is None or row['remaining'] > 0]
    ready = any(row['buyable'] for row in targets)
    watched = {row['currency'] for row in unfinished if row['available'] and not row['waiting']
               and not row['error'] and not row['unsupported']}
    if not data['stores']:
        note = '活动商店配置待更新'
    elif not stores:
        note = '暂无开放的活动商店'
    elif not targets:
        note = '请选择购买目标'
    elif not unfinished:
        note = '所选商品已全部买完'
    elif ready:
        note = '有商品可购买'
    elif any(row['waiting'] or row['error'] or row['balance'] is None for row in unfinished):
        note = '等待登录同步刷新'
    elif any(row['unsupported'] for row in unfinished):
        note = '商品购买规则暂不支持'
    elif not any(row['available'] for row in unfinished):
        note = '所选商品暂未开放'
    else:
        note = '货币不足' if any(row.get('reset') for row in unfinished) else '活动道具不足'
    return {'stores': stores, 'ready': ready, 'note': note,
            'nextMs': min(deadlines) if deadlines else None, 'watchCurrencies': sorted(watched),
            'serverNowMs': now_ms, 'localNowMs': int(time.time() * 1000),
            'dataVersion': resources.snapshot().version}


def _purchase(client, shop, row, count, runtime, now_ms):
    from . import gacha
    from .tasks import _buy_payload, _collect_items, _fmt_items
    sid, currency = row['id'], row['currency']
    saved = _record(_record_index(client.account_state), sid, shop['id'], row.get('reset'), now_ms)
    pending = runtime.setdefault('waitingForLogin', {})
    pending[sid] = {'currency': currency, 'hold': True}
    try:
        try:
            response = client.call('StoreHandler.BuyCommodity', _buy_payload(client, saved, count))
        except (GameMessage, TaskDeferred):
            pending.pop(sid, None)
            raise
        costs = response.get('CostItems') or []
        if not any(isinstance(entry, dict) and isinstance(entry.get('NowItem'), dict)
                   and entry['NowItem'].get('StaticID') == currency
                   and _count(entry['NowItem'].get('Count')) is not None for entry in costs):
            raise GameError('购买后的货币余额未确认')
        client._apply_now_items(response)
        pending[sid]['hold'] = False
        record = response.get('CommodityRecord') or {}
        if (record.get('StaticID') != sid or record.get('Store') != shop['id']
                or not record.get('_id')
                or _count(record.get('BuyCount')) != saved['BuyCount'] + count):
            raise GameError('商品购买结果未确认')
        client._apply_commodity_record(response)
        if _record(_record_index(client.account_state), sid, shop['id'])['BuyCount'] != record['BuyCount']:
            raise GameError('商品购买记录未同步')
        pending.pop(sid, None)
        runtime.setdefault('waitingForBalance', {}).pop(sid, None)
    except TaskDeferred:
        raise
    except Exception as exc:
        if isinstance(exc, GameMessage) and 'item not enough' in str(exc).lower():
            runtime.setdefault('waitingForBalance', {})[sid] = row['balance']
            return False, f'{row["name"]}：货币不足（{exc}）'
        pending.setdefault(sid, {'currency': currency, 'hold': False})
        detail = network_error_message(exc, '购买结果未确认') or str(exc)
        return False, f'{row["name"]}：{detail}，等待登录同步刷新'

    quantity = count if shop.get('regular') else count * row['amount']
    line = f'{shop["name"]}：已购买{row["name"]} ×{quantity}'
    # Stock and balance are already confirmed, independently of the reward description.
    rewards = []
    try:
        gains = {}
        _collect_items((response.get('Drop') or {}).get('Items') or [], gains)
        if gains:
            rewards.append(_fmt_items(gains))
        rewards.extend(gacha.result_label(entry) for entry in gacha.results(response))
    except (GameError, TypeError, ValueError, AttributeError):
        line += '，掉落明细未能完整解析'
    if rewards:
        line += '，获得：' + '、'.join(rewards)
    return True, line


def buy_one(client, store_id, item_id, count, start_ms, *, params, runtime, cap_to_remaining=False):
    """Buy one shelf entry at the requested count under the caller's account lock."""
    snapshot = status(client.account_state, params, runtime, now_ms=game_clock.now_ms(client))
    shop = next((shop for shop in snapshot['stores'] if shop['id'] == store_id), None)
    row = next((row for row in shop['goods'] if row['id'] == item_id), None) if shop else None
    if not row or shop['startMs'] != start_ms:
        return {'ok': False, 'detail': '商品所在的商店或兑换期已变更'}
    if cap_to_remaining and row['remaining'] == 0:
        return {'ok': True, 'skipped': True, 'detail': f'{row["name"]}：已售罄，已跳过'}
    if row['waiting'] or row['error'] or row['balance'] is None:
        return {'ok': False, 'detail': '等待登录同步刷新'}
    if row['unsupported'] or not row['available']:
        detail = '购买规则暂不支持' if row['unsupported'] else row['requirement'] or '商品暂未开放'
        return {'ok': False, 'detail': detail}
    if type(count) is not int or count < 1:
        return {'ok': False, 'detail': '购买次数必须为正整数'}
    if row['remaining'] is not None and count > row['remaining']:
        if not cap_to_remaining:
            return {'ok': False, 'detail': '商品已售罄' if not row['remaining'] else '购买次数超过剩余限购次数'}
        count = row['remaining']
    if count > row['buyable']:
        return {'ok': False, 'detail': '货币不足'}
    ok, detail = _purchase(client, shop, row, count, runtime, snapshot['serverNowMs'])
    return {'ok': ok, 'detail': detail}


def buy_batch(client, picks, *, params, runtime):
    if not isinstance(picks, list) or not picks:
        raise GameError('请先勾选商品')
    targets = []
    for pick in picks:
        if not isinstance(pick, dict):
            raise GameError('购买选项无效')
        store_id, item_id, count, start_ms = (pick.get(key) for key in ('storeId', 'itemId', 'count', 'startMs'))
        if (not isinstance(store_id, str) or not store_id or not isinstance(item_id, str) or not item_id
                or type(count) is not int or count < 1 or (start_ms is not None and type(start_ms) is not int)):
            raise GameError('购买选项无效')
        targets.append((store_id, item_id, count, start_ms))
    if len({(store_id, item_id) for store_id, item_id, _, _ in targets}) != len(targets):
        raise GameError('购买选项包含重复商品')

    purchased, lines = [], []
    skipped, failed, deferred = 0, 0, None
    for index, target in enumerate(targets):
        try:
            result = buy_one(client, *target, params=params, runtime=runtime, cap_to_remaining=True)
        except TaskDeferred as error:
            deferred = str(error)
            break
        except GameError as error:
            result = {'ok': False, 'detail': str(error)}
        if result.get('skipped'):
            skipped += 1
        elif result['ok']:
            purchased.append(index)
        else:
            failed += 1
        lines.append(result['detail'])
    summary = [f'已购买 {len(purchased)} 项']
    if skipped:
        summary.append(f'售罄跳过 {skipped} 项')
    if failed:
        summary.append(f'失败 {failed} 项')
    if deferred:
        summary.append(deferred)
    return {'ok': bool(purchased) or not (failed or deferred), 'skipped': skipped == len(targets),
            'detail': ' · '.join(summary), 'lines': lines, 'purchased': purchased}


def task(client, params=None, runtime=None, on_partial=None):
    runtime = runtime if runtime is not None else {}
    lines, errors, sent = [], [], False

    def snapshot():
        is_enabled = getattr(client, 'activity_store_enabled', None)
        if callable(is_enabled) and not is_enabled():
            raise TaskDeferred('商店购买已停止')
        current = getattr(client, 'activity_store_params', None)
        return status(client.account_state, current() if callable(current) else params,
                      runtime, now_ms=game_clock.now_ms(client))

    while True:
        current = snapshot()
        target = next(((shop, row) for shop in current['stores'] for row in shop['goods']
                       if row['selected'] and row['buyable']), None)
        if target is None:
            break
        if sent:
            delay = config.get_request_delay_config()
            seconds = max(0, delay['ms'] / 1000) if delay['enabled'] else 0
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                snapshot()
                time.sleep(max(0, min(.1, until - time.monotonic())))
            current = snapshot()
            target = next(((shop, row) for shop in current['stores'] for row in shop['goods']
                           if row['selected'] and row['buyable']), None)
            if target is None:
                break
        shop, row = target
        ok, detail = _purchase(client, shop, row, row['buyable'], runtime, current['serverNowMs'])
        (lines if ok else errors).append(detail)
        if on_partial:
            on_partial({'ok': ok, 'detail': detail})
        sent = True
    return {'ok': not errors, 'skipped': not lines and not errors, 'retryManaged': True,
            'detail': '；'.join(lines + errors) if not on_partial and (lines or errors) else current['note'],
            'liveLogged': bool(on_partial and (lines or errors))}
