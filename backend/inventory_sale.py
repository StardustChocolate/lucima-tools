"""Preview sales of untrained duplicate heroes and unequipped, untrained bonds."""
from collections import Counter, defaultdict

from . import runtime_data
from .game_client import GameError, _instance_id, _object_id
from .tasks import item_name


ELEMENTS = ('Fire', 'Ice', 'Earth', 'Light', 'Dark')
STARS = (3, 4, 5)
MAX_IMPRINT = 7
MAX_ARTIFACT_ENHANCE = 5
SPECIAL_ARTIFACTS = ('A0022', 'A0019')
LEGACY_SPECIAL_ARTIFACTS = ('Carnival006', 'Carnival012')


def build_catalog(roles, artifacts, items):
    """Only positively identified, client-sellable instances of these kinds are eligible."""
    catalog = {'role': {}, 'artifact': {}}
    for sid, row in roles.items():
        if (row.get('IsHero') == '1' and row.get('CanSell') in ('', 'TRUE')
                and row.get('InitStar') in ('3', '4', '5') and row.get('Element') in ELEMENTS):
            catalog['role'][sid] = {'stars': int(row['InitStar']), 'element': row['Element']}
    for row in artifacts:
        sid = row['ID']
        gold = int(items.get(sid, {}).get('Gold') or 0)
        if (row.get('CanSell') in ('', 'TRUE') and row.get('Star') in ('3', '4', '5')
                and row.get('IsActivity') in ('', 'TRUE', 'FALSE') and gold > 0):
            catalog['artifact'][sid] = {'stars': int(row['Star']), 'gold': gold,
                                        'activity': row['IsActivity'] == 'TRUE'}
    return catalog


@runtime_data.cached
def catalog():
    data = runtime_data.read_json('assets/game_config.json', {}).get('inventorySale')
    if data is None:  # Installed snapshots from before the sale catalog was added.
        data = runtime_data.Snapshot().read('assets/game_config.json')['inventorySale']
    return data


def _selection(values, allowed):
    if not isinstance(values, list) or any(type(v) is not type(allowed[0]) or v not in allowed for v in values):
        raise GameError('分解筛选条件无效')
    return set(values)


def _inventory(state, container, field):
    data = state.get(container)
    if data == {}:  # Login omits Datas on an empty inventory, e.g. a new account's Artifacts.
        return []
    rows = data.get(field) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise GameError('库存资料不完整，请重新登录后再试')
    return rows


def _occupied_roles(state, artifacts):
    equipment = _inventory(state, 'EquipmentContainer', 'Datas')
    occupied = {_object_id(row.get('EquipRole')) for rows in (equipment, artifacts)
                for row in rows if isinstance(row, dict) and row.get('EquipRole')}
    teams = state.get('Teams') or {}
    for team in [*(teams.get('Settings') or []), teams.get('PVPDefendTeam')]:
        if isinstance(team, dict):
            occupied.update((team.get('TeamSetting') or {}).get('RolePosMap') or {})
    return occupied


def _untrained_role(row, stars):
    if (row.get('LV') != 1 or row.get('Star') != stars or row.get('Locks') != []
            or any(row.get(key) not in (0, False) for key in
                   ('IsLock', 'IsFavorite', 'IsDispatched', 'Exp', 'AwakenLV', 'AwakenValue',
                    'ImprintLV', 'IsSelfImprintOpen', 'IsSelfImprint'))):
        return False
    skills = (row.get('Skills') or {}).get('Skills')
    return (isinstance(skills, list) and bool(skills)
            and all(isinstance(skill, dict) and skill.get('Level') == 1 for skill in skills))


def _untrained_artifact(row):
    return (not row.get('EquipRole')
            and all(row.get(key) == 0 for key in ('IsLock', 'LV', 'Exp', 'Enhance')))


def _reward(kind, ref):
    stars = ref['stars']
    if kind == 'artifact':
        result = {'1': ref['gold']}
        if not ref['activity']:
            result['23'] = {3: 1, 4: 8}[stars]
        return result
    # RoleDataHelper.GetSellRoleDatasResult for a base-star level-1 role without imprints.
    return {'1': {3: 480, 4: 1200}[stars], '22': {3: 1, 4: 10}[stars],
            {3: '104', 4: '105'}[stars]: 4}


def preview(client, kind, rule, *, only=None):
    """Plan from all owned copies; only restricts which instances may be sold."""
    if kind not in ('role', 'artifact') or not isinstance(rule, dict):
        raise GameError('分解规则无效')
    role = kind == 'role'
    smart = rule.get('smartKeepSSS' if role else 'smartKeepMax', True)
    if type(smart) is not bool:
        raise GameError('智能保留设置无效')
    # Old rules can still include five stars. Never admit them to either sale path.
    stars = _selection(rule.get('stars', [3, 4]), STARS) - {5}
    protected = set()
    if not role:
        protected = _selection(rule.get('protectedArtifacts', ['A0022']),
                               SPECIAL_ARTIFACTS + LEGACY_SPECIAL_ARTIFACTS)
        protected.difference_update(LEGACY_SPECIAL_ARTIFACTS)
    state = client.account_state or {}
    artifacts = _inventory(state, 'Artifacts', 'Datas')
    if role:
        rows = _inventory(state, 'RoleDataContainer', 'Roles')
        occupied = _occupied_roles(state, artifacts)
    else:
        rows = artifacts
        occupied = set()
    refs = catalog()[kind]
    pending = getattr(client, '_inventory_sale_pending', set())
    ids = Counter(_instance_id(row) for row in rows)
    owned = Counter()
    spares = defaultdict(list)
    best_protected = {}
    bond_materials = Counter()
    bond_targets = Counter()
    for row in rows:
        key = _instance_id(row)
        if not key or ids[key] != 1 or key in pending:
            continue
        sid = row.get('StaticID')
        ref = refs.get(sid)
        if not ref or ref['stars'] not in stars or sid in protected:
            continue
        owned[sid] += 1
        if role:
            eligible = key not in occupied and _untrained_role(row, ref['stars'])
            imprint = row.get('ImprintLV')
            if smart and not eligible and type(imprint) is int and 0 <= imprint <= MAX_IMPRINT:
                best_protected[sid] = max(best_protected.get(sid, 0), imprint)
        else:
            eligible = _untrained_artifact(row)
            if smart and not eligible:
                enhance = row.get('Enhance')
                if type(enhance) is int and 0 <= enhance <= MAX_ARTIFACT_ENHANCE:
                    # A duplicate material transfers its own copy and all inherited breakthroughs.
                    copies = enhance + 1
                    if row.get('IsLock') == 0 and not row.get('EquipRole'):
                        bond_materials[sid] += copies
                    else:
                        # A locked or equipped bond can be the target; other such bonds stay in use.
                        bond_targets[sid] = max(bond_targets[sid], copies)
        if eligible:
            spares[sid].append(key)

    selected, groups, rewards = [], [], Counter()
    for sid in sorted(spares, key=lambda sid: (refs[sid]['stars'], sid)):
        available = spares[sid]
        if not smart:
            surplus = owned[sid] - 1
        elif role:
            # AddImprintLV starts at max(ImprintLV, initial stars - 3) before adding copies.
            # Protected copies can be the target, but are never counted as consumable materials.
            level = max(best_protected.get(sid, 0), refs[sid]['stars'] - 3)
            reserve = MAX_IMPRINT - level + int(sid not in best_protected)
            surplus = len(available) - reserve
        else:
            reserve = max(0, 1 + MAX_ARTIFACT_ENHANCE - bond_materials[sid] - bond_targets[sid])
            surplus = len(available) - reserve
        if surplus <= 0:
            continue
        eligible_ids = (key for key in available if only is None or key in only)
        sell = sorted(eligible_ids, reverse=True)[:surplus]
        count = len(sell)
        if not count:
            continue
        selected.extend(sell)
        groups.append({'staticID': sid, 'name': item_name(sid), 'stars': refs[sid]['stars'],
                       'owned': owned[sid], 'kept': owned[sid] - count, 'count': count})
        for item, amount in _reward(kind, refs[sid]).items():
            rewards[item] += amount * count
    return {'ids': selected, 'count': len(selected), 'groups': groups,
            'rewards': [{'staticID': sid, 'name': item_name(sid), 'count': n}
                        for sid, n in sorted(rewards.items(), key=lambda pair: int(pair[0]))]}
