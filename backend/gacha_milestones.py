"""Pool-specific cumulative summon rewards."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

from . import game_clock, runtime_data as resources
from .game_client import GameError, GameMessage, TaskDeferred
from .game_data import activity_open
from .game_table_dsl import DSLParser
from .logutil import network_error_message


def build_catalog(quests, activities, drops, names, version=''):
    quest_by_activity = {row['ActivityID']: row for row in quests if row.get('Group') == 'SummonCount'}
    drops_by_id = {}
    for row in drops:
        drops_by_id.setdefault(row['DropID'], []).append(row)
    pools = {}
    for activity in activities:
        match = re.search(r'(?:^|[;|])SummonQuestActivityIDs#([^;|]+)', activity.get('DynamicField1') or '')
        if not match:
            continue
        tracks = pools.setdefault(activity['ID'], {})
        for aid in filter(None, match[1].split('~')):
            row = quest_by_activity.get(aid)
            if (not row or row.get('Condition') != 'BuyCommodity' or row.get('ResetType')
                    or row.get('ConditionID') != activity['ID']):
                tracks[aid] = None
                continue
            tiers = []
            for index, entry in enumerate(DSLParser(row['ConditionJsonString']).parse()['Quests']):
                target = entry['V']
                if type(target) is not int or target <= (tiers[-1]['target'] if tiers else 0):
                    raise ValueError(f'招募任务 {row["ID"]} 档位顺序无效')
                rewards = []
                for drop in drops_by_id.get(entry['D'], []):
                    item = drop.get('TagString')
                    count = int(drop.get('MinItemCount') or 0)
                    if (not item or drop.get('Rate') != '1' or count <= 0
                            or str(count) != drop.get('MaxItemCount') or drop.get('Group') or drop.get('DropFun')):
                        raise ValueError(f'招募任务 {row["ID"]} 奖励资料无法确认')
                    rewards.append({'item': item, 'name': names.get(item, item), 'count': count})
                if not rewards:
                    raise ValueError(f'招募任务 {row["ID"]} 缺少奖励')
                tiers.append({'index': index, 'target': target, 'rewards': rewards})
            if not tiers or tiers[-1]['target'] != int(row['ConditionCount']):
                raise ValueError(f'招募任务 {row["ID"]} 档位上限无效')
            tracks[aid] = {'questId': row['ID'], 'tiers': tiers,
                           'guards': list(filter(None, (row.get('ActivityIDs') or '').split('~')))}
    return {'schema': 1, 'catalog': version, 'pools': pools}


@resources.cached
def catalog():
    key = 'gachaMilestones'
    data = resources.read_json('assets/game_config.json', {}).get(key) or {}
    if data.get('schema') != 1:
        root = Path(os.environ.get('ARK_ASSET_ROOT') or Path(__file__).resolve().parents[1])
        bundled = json.loads((root / 'assets/game_config.json').read_text(encoding='utf-8')).get(key, {})
        current = resources.snapshot().manifest.get('catalog', '')
        if not current or current == bundled.get('catalog'):
            data = bundled
    return data.get('pools', {}) if data.get('schema') == 1 else {}


def tracks(state, pool, now, pending=None):
    from .tasks import _daily_quest_list

    settings = (state.get('ActivityDBSettingContainer') or {}).get('SettingList') or []
    configured = catalog()
    definitions = {}
    for aid in (pool['id'], *pool.get('activities', [])):
        definitions.update(configured.get(aid, {}))
    # Surface a data gap for a live recruit quest whose pool suffix is known,
    # without using the name heuristic to authorize a claim.
    for aid in (pool['id'], *pool.get('activities', [])):
        match = re.fullmatch(r'AcyivitySummon(H\d+)', aid)
        if match:
            for prefix in ('ActivitySummonQuest', 'ActivitySummonUPQuest'):
                definitions.setdefault(prefix + match[1], None)
    records = {row.get('StaticID'): row for row in _daily_quest_list(state) if isinstance(row, dict)}
    result = []
    for aid in sorted({row.get('ActivityID') for row in settings if row.get('ActivityID') in definitions}):
        if not activity_open(aid, state, now=now, tables={'Activity': {}}):
            continue
        definition = definitions[aid]
        if definition is None:
            result.append({'id': aid, 'note': '奖励资料待同步', 'tiers': []})
            continue
        if not all(activity_open(guard, state, now=now) for guard in definition['guards']):
            continue
        qid = definition['questId']
        record = records.get(qid, {})
        count, received = record.get('Count'), record.get('ReceivedList')
        tiers = definition['tiers']
        known = (type(count) is int and count >= 0 and isinstance(received, list)
                 and all(type(i) is int and 0 <= i < len(tiers) for i in received))
        uncertain = (pending or {}).get(qid)
        rows = []
        for tier in tiers:
            index = tier['index']
            status = ('uncertain' if index == uncertain else
                      'unknown' if not known else 'claimed' if index in received else
                      'ready' if count >= tier['target'] and uncertain is None else
                      'uncertain' if count >= tier['target'] else 'progress')
            rows.append({**tier, 'state': status})
        result.append({'id': aid, 'questId': qid, 'count': count if known else None, 'tiers': rows,
                       'note': '领取结果待确认，重新登录后同步' if uncertain is not None else ''})
    return result


def pending_claims(acc):
    return (getattr(acc, 'task_runtime', {}).get('gacha_milestones') or {}).get(acc.state_revision, {})


def claim(acc, pool, *, continue_claiming=lambda: True):
    """Run under the account lock and confirm each index before continuing."""
    from .gacha import results, result_label
    from .tasks import _format_drop_items

    client = acc.client
    state = client.account_state or {}
    pending = pending_claims(acc)
    claimed = 0
    attempted = set()
    while continue_claiming():
        now = (game_clock.now_ms(client) + game_clock.TASK_BOUNDARY_GRACE_MS) / 1000
        active = tracks(state, pool, now, pending)
        candidate = next(((track, tier) for track in active for tier in track['tiers']
                          if tier['state'] == 'ready' and (track['questId'], tier['index']) not in attempted), None)
        if candidate is None:
            break
        track, tier = candidate
        qid, index = track['questId'], tier['index']
        attempted.add((qid, index))
        previous = {row['index'] for row in track['tiers'] if row['state'] == 'claimed'}
        payload = client._auth_data({'RewardQuestInfos': [{'ID': qid, 'Index': index}], 'CommodityID': ''})
        acc.task_runtime['gacha_milestones'] = {acc.state_revision: pending}
        pending[qid] = index
        try:
            response = client.call('QuestHandler.RewardQuest', payload)
            settlements = response.get('Results') if isinstance(response, dict) else None
            settlements = [row for row in settlements if isinstance(row, dict)] if isinstance(settlements, list) else []
            confirmed = any(
                isinstance(row, dict) and row.get('StaticID') == qid
                and isinstance(received := row.get('ReceivedList'), list)
                and all(type(i) is int and 0 <= i < len(track['tiers']) for i in received)
                and (previous | {index}) <= set(received)
                and type(row.get('Count')) is int and row['Count'] >= track['count']
                for settlement in settlements for row in settlement.get('Quests') or [])
            if not confirmed:
                raise GameError('领取回包未确认档位')
        except TaskDeferred:
            pending.pop(qid, None)
            raise
        except GameMessage as error:
            pending.pop(qid, None)
            return {'claimed': claimed, 'error': f'领取失败：{error.msg}'}
        except Exception as error:
            detail = network_error_message(error, '领取结果待确认') or '领取结果待确认'
            return {'claimed': claimed, 'error': detail + '，重新登录后同步'}
        client._apply_quest_updates(response)
        pending.pop(qid, None)
        claimed += 1
        prefix = f'{pool["name"]} · {tier["target"]} 抽：'
        try:
            drops = (item for settlement in settlements for item in (settlement.get('Drop') or {}).get('Items') or [])
            summons = [result_label(row) for settlement in settlements for row in results(settlement)]
            reward = _format_drop_items(drops, prefix, extra_labels=summons)
        except (GameError, TypeError, ValueError, AttributeError):
            reward = {}
        reward = reward or {'detail': prefix + '奖励已领取'}
        acc.push_log({'id': 'gacha_milestones', 'name': '累计招募奖励', 'ok': True, **reward}, '')
    return {'claimed': claimed}
