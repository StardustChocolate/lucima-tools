"""Anniversary daily quests and cumulative rewards from official game data."""
from __future__ import annotations

import random
import time

from . import config, game_clock, runtime_data as resources
from .game_client import GameError, GameMessage, TaskDeferred
from .game_data import activity_open, timestamp
from .game_table_dsl import DSLParser
from .logutil import network_error_message


def build_catalog(quests, activities, drops, names, loc, catalog_version=''):
    owners = {row['ID'] for row in activities
              if row.get('Type') == 'Carnival' and row['ID'].startswith('Carnival')}
    by_drop = {}
    for row in drops:
        by_drop.setdefault(row['DropID'], []).append(row)

    def rewards(identifier):
        result = []
        for row in by_drop.get(identifier, []):
            count = int(row.get('MinItemCount') or 0)
            if (float(row.get('Rate') or 0) != 1 or count <= 0
                    or str(count) != row.get('MaxItemCount')
                    or row.get('Group') or row.get('DropFun') or not row.get('TagString')):
                raise ValueError(f'周年挑战掉落 {identifier} 的规则不受支持')
            sid = row['TagString']
            result.append({'item': sid, 'name': names.get(sid, sid), 'count': count})
        if not result:
            raise ValueError(f'周年挑战缺少掉落 {identifier}')
        return result

    result = {}
    for row in quests:
        aid = row.get('ActivityID')
        if aid not in owners or row.get('Group') not in {'CarnivalRewards', 'CarnivalMission'}:
            continue
        event = result.setdefault(aid, {'id': aid, 'quests': [], 'tiers': []})
        guards = list(filter(None, str(row.get('ActivityIDs') or '').split('~')))
        if row['Group'] == 'CarnivalMission':
            target = int(row.get('ConditionCount') or 0)
            if row.get('ResetType') != 'Day' or target <= 0:
                raise ValueError(f'周年每日任务 {row["ID"]} 的规则不受支持')
            event['quests'].append({'id': row['ID'], 'name': loc.get(row['Name'], row['ID']),
                                    'target': target, 'activities': guards, 'rewards': rewards(row['Drops'])})
            continue
        if ('questId' in event or row.get('Condition') != 'GetItemCount'
                or not row.get('ConditionID') or row.get('ResetType')):
            raise ValueError(f'周年累计任务 {row["ID"]} 的规则不受支持')
        entries = DSLParser(row['ConditionJsonString']).parse()['Quests']
        previous = 0
        for index, entry in enumerate(entries):
            target = entry['V']
            if type(target) is not int or target <= previous:
                raise ValueError('周年累计奖励节点无效')
            event['tiers'].append({'index': index, 'target': target, 'rewards': rewards(entry['D'])})
            previous = target
        if not event['tiers'] or previous != int(row['ConditionCount']):
            raise ValueError('周年累计奖励上限无效')
        event.update(questId=row['ID'], pointItem=row['ConditionID'],
                     name=loc.get(row['Name'], '周年挑战'), activities=guards)
    if any(not row['quests'] or not row['tiers'] or 'questId' not in row for row in result.values()):
        raise ValueError('周年挑战配置不完整')
    return {'schema': 1, 'catalog': catalog_version, 'activities': result}


@resources.cached
def catalog():
    value = resources.read_json('assets/game_config.json', {}).get('anniversary') or {}
    return value.get('activities', {}) if value.get('schema') == 1 else {}


def status(state, params=None, runtime=None, *, now_ms=None):
    state, runtime = state or {}, runtime or {}
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    definitions = catalog()
    saved = {row.get('StaticID'): row for row in (state.get('QuestContainer') or {}).get('Quests') or []
             if isinstance(row, dict)}
    settings = {row.get('ActivityID'): row for row in
                (state.get('ActivityDBSettingContainer') or {}).get('SettingList') or [] if isinstance(row, dict)}
    events, upcoming = [], []

    def live(aid):
        return activity_open(aid, state, now=(now_ms + game_clock.TASK_BOUNDARY_GRACE_MS) / 1000)

    for aid, definition in definitions.items():
        setting = settings.get(aid)
        if not setting:
            continue
        if not live(aid):
            start = int(timestamp(setting.get('StartTime')) * 1000)
            if start > now_ms:
                upcoming.append(start)
            continue
        if not all(live(guard) for guard in definition['activities']):
            continue
        waiting = aid in (runtime.get('waitingForLogin') or {})
        quests = []
        for quest in definition['quests']:
            if not all(live(guard) for guard in quest['activities']):
                continue
            record = saved.get(quest['id'], {})
            quests.append({**quest, 'count': record.get('Count'), 'claimed': record.get('IsRewarded') is True,
                           'ready': not waiting and record.get('IsFinish') is True
                                    and record.get('IsRewarded') is False})
        record = saved.get(definition['questId'], {})
        points, received = record.get('Count'), record.get('ReceivedList')
        known = (type(points) is int and points >= 0 and isinstance(received, list)
                 and all(type(i) is int and 0 <= i < len(definition['tiers']) for i in received))
        tiers = [{**tier, 'known': known, 'claimed': known and tier['index'] in received,
                  'ready': known and not waiting and points >= tier['target'] and tier['index'] not in received}
                 for tier in definition['tiers']]
        events.append({'id': aid, 'name': definition['name'], 'pointItem': definition['pointItem'],
                       'questId': definition['questId'], 'points': points if known else None,
                       'total': tiers[-1]['target'], 'quests': quests, 'tiers': tiers, 'waiting': waiting,
                       'endMs': int(timestamp(setting['EndTime']) * 1000) if setting.get('EndTime') else None,
                       'ready': any(row['ready'] for row in [*quests, *tiers])})
    ready = any(row['ready'] for row in events)
    note = ('周年挑战配置待更新' if not definitions else '暂无进行中的周年挑战' if not events
            else '等待登录同步刷新' if any(row['waiting'] for row in events)
            else '有奖励待领取' if ready
            else '累计奖励已领完，等待每日任务更新' if all(all(t['claimed'] for t in a['tiers']) for a in events)
            else '等待任务进度更新')
    return {'activities': events, 'ready': ready, 'note': note,
            'nextMs': min(upcoming) if upcoming else None,
            'serverNowMs': now_ms, 'dataVersion': resources.snapshot().version}


def task(client, params=None, runtime=None, on_partial=None):
    from . import gacha
    from .tasks import _format_drop_items
    runtime = runtime if runtime is not None else {}
    lines, details, errors = [], [], []
    sent = False

    def snapshot(aid):
        enabled = getattr(client, 'anniversary_enabled', None)
        if callable(enabled) and not enabled():
            raise TaskDeferred('周年挑战已停止')
        return next((row for row in status(client.account_state, params, runtime,
                     now_ms=game_clock.now_ms(client))['activities'] if row['id'] == aid), None)

    for initial in status(client.account_state, params, runtime,
                          now_ms=game_clock.now_ms(client))['activities']:
        aid, attempted = initial['id'], set()
        if initial['waiting']:
            continue
        try:
            while True:
                current = snapshot(aid)
                if current is None or not current['ready']:
                    break
                # Re-evaluate after every claim: daily rewards can unlock a tier.
                actions = [(q['id'], 0, q['name']) for q in current['quests'] if q['ready']]
                actions += [(current['questId'], t['index'], f"累计 {t['target']} 积分")
                            for t in current['tiers'] if t['ready']]
                action = next((a for a in actions if a[:2] not in attempted), None)
                if action is None:
                    break
                if sent:
                    delay = config.get_request_delay_config()
                    seconds = (delay['ms'] / 1000 * random.uniform(1 - delay['jitter'] / 100, 1 + delay['jitter'] / 100)
                               if delay['enabled'] else 0)
                    deadline = time.monotonic() + seconds
                    while time.monotonic() < deadline:
                        if snapshot(aid) is None:
                            break
                        time.sleep(max(0, min(.2, deadline - time.monotonic())))
                current = snapshot(aid)
                if current is None:
                    break
                sid, index, label = action
                rows = current['quests'] if sid != current['questId'] else current['tiers']
                if not any(row['ready'] and (row.get('id') == sid if sid != current['questId']
                           else row['index'] == index) for row in rows):
                    continue
                attempted.add((sid, index))
                payload = client._auth_data({'RewardQuestInfos': [{'ID': sid, 'Index': index}], 'CommodityID': ''})
                runtime.setdefault('waitingForLogin', {})[aid] = {'id': sid, 'index': index}
                sent = True
                try:
                    response = client.call('QuestHandler.RewardQuest', payload)
                except (TaskDeferred, GameMessage):
                    runtime['waitingForLogin'].pop(aid, None)
                    raise
                results = response.get('Results') or []
                def confirmed_record(row):
                    if not isinstance(row, dict) or row.get('StaticID') != sid:
                        return False
                    if sid != current['questId']:
                        return row.get('IsRewarded') is True
                    received, points = row.get('ReceivedList'), row.get('Count')
                    previously = {t['index'] for t in current['tiers'] if t['claimed']}
                    return (isinstance(received, list) and type(points) is int and points >= current['points']
                            and all(type(i) is int and 0 <= i < len(current['tiers']) for i in received)
                            and index in received and previously <= set(received))

                confirmed = any(confirmed_record(row) for result in results if isinstance(result, dict)
                                for row in result.get('Quests') or [])
                if not confirmed:
                    raise GameError('领奖结果未确认')
                client._apply_quest_updates(response)
                runtime['waitingForLogin'].pop(aid, None)
                prefix = f'领取{label}奖励：'
                drops = (item for result in results for item in (result.get('Drop') or {}).get('Items') or [])
                summons = [gacha.result_label(row) for result in results for row in gacha.results(result)]
                reward = _format_drop_items(drops, prefix, extra_labels=summons) or {'detail': prefix + '无产出'}
                details.append(reward['detail'])
                if on_partial:
                    on_partial({'ok': True, **reward})
                else:
                    lines.extend(reward.get('lines') or [reward['detail']])
        except TaskDeferred:
            raise
        except Exception as error:
            waiting = aid in runtime.get('waitingForLogin', {})
            detail = network_error_message(error, '请求失败') or str(error)
            errors.append(f'{detail}，等待登录同步刷新' if waiting else detail)
    return {'ok': not errors, 'skipped': not details and not errors,
            'lines': lines + errors,
            'detail': '；'.join(([] if on_partial else details) + errors) or status(
                client.account_state, params, runtime, now_ms=game_clock.now_ms(client))['note'],
            'retryManaged': bool(errors and runtime.get('waitingForLogin')),
            'liveLogged': bool(on_partial and details and not errors)}
