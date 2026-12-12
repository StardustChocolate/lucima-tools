/* Summon jobs live in Python; navigating or switching accounts only changes the view. */
function gachaState(email = activeAccount) {
  const ui = accountUiState(email);
  return ui ? (ui.gacha ||= { draft: null, data: null, job: null, starting: false, stopping: false, pendingId: null, load: 0, saving: null }) : null;
}

function gachaVisible() {
  return currentSection === 'toolbox' && !$('gachaPage')?.classList.contains('hidden');
}

function applyGachaJob(email, job) {
  const state = gachaState(email);
  if (!state || !job) return;
  const previous = state.job;
  if (previous && (Number(job.sequence || 0) < Number(previous.sequence || 0)
    || job.id === previous.id && Number(job.revision || 0) < Number(previous.revision || 0))) return;
  state.job = job;
  if (job.params) {
    const pool = state.data?.pools.find(entry => entry.id === job.params.poolId);
    for (const entry of state.data?.pools || []) {
      for (const price of gachaDisplayItems(entry)) {
        if (Number.isFinite(job.balances?.[price.item])) price.balance = job.balances[price.item];
      }
    }
    if (pool && Number.isFinite(job.guaranteedCount)) pool.guaranteedCount = job.guaranteedCount;
    if (pool && Number.isFinite(job.freeRemaining)) pool.freeRemaining = job.freeRemaining;
  }
  if (job.running) state.draft = { ...job.params };
  if (activeAccount !== email || !gachaVisible()) return;
  renderGachaProgress();
  if (!!previous?.running !== !!job.running) {
    renderGachaSettings();
    if (!job.running) void loadGachaOptions(email);
  }
}

async function loadGachaOptions(email = activeAccount) {
  const state = gachaState(email);
  if (!state) return;
  const request = ++state.load;
  try {
    const data = await api('/api/gacha/options?account=' + encodeURIComponent(email));
    if (gachaState(email) !== state || request !== state.load) return;
    state.data = data;
    if (!state.draft) state.draft = { count: 100, stopRole: false, stopArtifact: false, preferExclusive: true, ...data.config };
    applyGachaJob(email, data.job);
    const pools = data.pools || [], draft = state.draft;
    if (!state.starting && !state.job?.running && pools.length && !pools.some(pool => pool.id === draft.poolId)) {
      const replacing = !!draft.poolId;
      selectGachaPool(draft, pools[0], replacing ? draft.stopRole : true);
      if (replacing) void saveGachaSettings(email);
    }
    if (activeAccount === email && gachaVisible()) {
      renderGachaSettings();
      renderGachaProgress();
    }
  } catch (error) {
    if (activeAccount === email && gachaVisible()) {
      $('gachaSettings').textContent = `卡池加载失败：${error.message}`;
    }
  }
}

function enterGachaPage() {
  const state = gachaState();
  if (!state) return;
  renderGachaTab();
  if (state.tab === 'history') {
    enterGachaHistory();
    return;
  }
  renderGachaSettings();
  renderGachaProgress();
  void loadGachaOptions();
}

function saveGachaSettings(email) {
  const state = gachaState(email), account = ACCOUNTS[email];
  if (!state?.draft || !account) return;
  const params = { ...state.draft, count: Number(state.draft.count) };
  if (!params.poolId || !Number.isInteger(params.count) || params.count < 1 || params.count > 9999) return;
  account.params = { ...account.params, gacha: params };
  // Serialize changes per account so a slower old save cannot restore old choices.
  state.saving = (state.saving || Promise.resolve()).then(async () => {
    try {
      await api('/api/toggles', { account: email, toggles: null, params: { gacha: params } });
    } catch (error) {
      logTo(email, `保存抽卡设置失败：${error.message}`, 'err');
    }
  });
  return state.saving;
}

function selectGachaPool(draft, pool, stopRole = draft.stopRole) {
  draft.poolId = pool.id;
  draft.stopRole = !!(pool.slots || pool.roles?.length) && !!stopRole;
  draft.stopArtifact = !!(pool.slots || pool.artifacts?.length) && !!draft.stopArtifact;
}

function openCombinationPicker(state, pool, email) {
  const dialog = document.createElement('dialog');
  dialog.className = 'gacha-combination-dialog';
  dialog.setAttribute('aria-labelledby', 'combinationTitle');
  dialog.innerHTML = `<header><strong id="combinationTitle">选择组合</strong>
    <button type="button" class="scheme-import-close" aria-label="关闭">×</button></header>
    <div class="combination-slots" aria-label="已选组合"></div>
    <div class="combination-switches">${gachaToggleHTML('comboMissingRoles', '显示未获得的团员', state.highlightRoles, !pool.collectionKnown)}
      ${gachaToggleHTML('comboMissingBonds', '显示未获得的羁绊', state.highlightBonds, !pool.collectionKnown)}</div>
    <div class="combination-candidates" aria-label="候选组合"></div>`;
  document.body.append(dialog);
  const grid = dialog.querySelector('.combination-candidates');
  const slots = dialog.querySelector('.combination-slots');
  const close = () => dialog.close();
  const sync = () => {
    pool = state.data?.pools.find(p => p.id === pool.id);
    if (!pool || activeAccount !== email || !gachaVisible() || state.tab === 'history'
        || state.draft?.poolId !== pool.id) { close(); return; }
    const readonly = pool.locked || state.job?.running || state.job?.blocked || state.changing;
    function pair(id, slot) {
      const entry = pool.candidates[id], selected = pool.selected.includes(id);
      const disabled = readonly || (!selected && pool.selected.length >= pool.slots);
      const side = (kind, name, image, owned, highlight) => {
        const marked = pool.collectionKnown && highlight;
        return `<span class="combination-side ${marked ? (owned ? 'obtained' : 'missing') : ''}">
          <img class="${kind}" src="${filterEscape(image)}" alt="" loading="lazy">
          <span>${filterEscape(name)}</span>${marked ? `<span class="combination-sr">${owned ? '已获得' : '未获得'}</span>` : ''}</span>`;
      };
      return `<button type="button" class="combination-pair ${selected ? 'selected' : ''}" data-role="${filterEscape(id)}"
        aria-pressed="${selected}" ${disabled ? 'disabled' : ''} title="${filterEscape(entry.name + ' · ' + entry.bondName)}">
        ${side('role', entry.name, '/assets/avatars/' + encodeURIComponent(id) + '.png', entry.roleOwned, state.highlightRoles)}
        ${side('bond', entry.bondName, '/assets/gacha/artifacts/' + encodeURIComponent(entry.bond) + '.webp', entry.bondOwned, state.highlightBonds)}
        ${selected ? `<span class="combination-mark" aria-hidden="true">${slot && !pool.locked ? '−' : '✓'}</span>` : ''}</button>`;
    }
    slots.innerHTML = Array.from({length: pool.slots}, (_, i) => pool.candidates[pool.selected[i]]
      ? pair(pool.selected[i], true) : '<span class="combination-empty" aria-label="空槽位">＋</span>').join('');
    grid.innerHTML = Object.keys(pool.candidates).map(id => pair(id, false)).join('');
  };
  dialog.querySelector('header button').onclick = close;
  dialog.addEventListener('close', () => {
    window.removeEventListener('lucima:account-change', close);
    dialog.remove();
    if (activeAccount === email && gachaVisible()) $('gachaCombinationButton')?.focus({preventScroll: true});
  }, {once: true});
  window.addEventListener('lucima:account-change', close);
  dialog.addEventListener('click', async event => {
    const button = event.target.closest('[data-role]');
    if (!button || button.disabled || state.changing || email !== activeAccount) return;
    const id = button.dataset.role;
    state.changing = true;
    ++state.load;
    sync();
    try {
      const data = await api('/api/gacha/selection', {account: email, poolId: pool.id, role: id,
        expected: pool.selected, remove: pool.selected.includes(id)});
      if (gachaState(email) !== state) return;
      ++state.load;
      state.data = data;
      applyGachaJob(email, data.job);
    } catch (error) {
      if (email === activeAccount) showMessageToast(error.message, 'err');
      await loadGachaOptions(email);
    } finally {
      state.changing = false;
      if (gachaState(email) === state && email === activeAccount && gachaVisible()) renderGachaSettings();
      if (dialog.open) sync();
    }
  });
  $('comboMissingRoles').onchange = event => { state.highlightRoles = event.target.checked; sync(); };
  $('comboMissingBonds').onchange = event => { state.highlightBonds = event.target.checked; sync(); };
  dialog.showModal();
  sync();
}

function renderGachaSettings() {
  const root = $('gachaSettings'), state = gachaState();
  if (!root || !state) return;
  const data = state.data;
  if (!data) { root.innerHTML = '<div class="tdesc">正在加载卡池…</div>'; return; }
  const pools = data.pools || [], draft = state.draft;
  const pool = pools.find(entry => entry.id === draft.poolId);
  const busy = state.starting || state.job?.running || state.changing;
  const mysticPool = pool?.category === 'mystic';
  const hasRoleTarget = !!pool?.roles?.length, hasArtifactTarget = !!pool?.artifacts?.length;
  const hasContractChoice = pool?.prices?.some(price => price.item === '5')
    && pool.prices.some(price => price.item !== '5');
  const poolOptions = pools.map(entry => ({ val: entry.id, label: filterEscape(entry.name) }));
  if (busy && draft.poolId && !pool) poolOptions.unshift({ val: draft.poolId, label: draft.poolId });
  root.innerHTML = `<div class="card-title"><span class="dot"></span><span>招募设置</span></div>
    <div class="gacha-form">
      <div class="field"><label>卡池</label>${dropdownHTML('gacha-pool', poolOptions, draft.poolId, '暂无开放卡池')}</div>
      ${pool?.slots ? `<div class="gacha-combination-row">
        <button id="gachaCombinationButton" type="button" class="btn primary" aria-haspopup="dialog" ${busy ? 'disabled' : ''}>选择组合</button>
        ${pool.locked ? '<span class="tdesc">已锁定</span>' : ''}
        ${pool.token ? `<div id="gachaToken">${gachaBalanceHTML(pool.token)}</div>` : ''}</div>` : ''}
      <div class="field" id="gachaPityField">
        <label id="gachaPityLabel">保底计数</label>
        <div class="gacha-progress-row">
          <div class="guild-weekly-progress gacha-progress" id="gachaPityProgress" role="progressbar" aria-labelledby="gachaPityLabel" aria-valuemin="0"><span></span></div>
          <span class="gacha-progress-count" id="gachaPityCount" role="status" aria-live="polite"></span>
        </div>
      </div>
      ${hasRoleTarget || hasArtifactTarget ? `<div class="gacha-targets ${hasRoleTarget !== hasArtifactTarget ? 'single' : ''}">${gachaTargetHTML(mysticPool ? '保证目标' : 'UP 角色', pool?.roles, 'role')}${hasArtifactTarget ? gachaTargetHTML('UP 羁绊', pool.artifacts, 'artifact') : ''}</div>` : ''}
      <div class="gacha-contracts" id="gachaContracts" role="group" aria-label="抽卡道具">${gachaContractsHTML(pool)}</div>
      <div class="field gacha-count-row"><label for="gachaDrawCount">最多抽取次数</label><div class="count-box gacha-count">
          <button class="count-btn" type="button" data-gacha-step="-1" aria-label="减少抽取次数"><svg aria-hidden="true"><use href="#ui-minus"></use></svg></button>
          <input class="count-in" id="gachaDrawCount" type="text" inputmode="numeric" maxlength="4" value="${filterEscape(String(draft.count ?? 100))}">
          <span class="count-unit">次</span><button class="count-btn" type="button" data-gacha-step="1" aria-label="增加抽取次数"><svg aria-hidden="true"><use href="#ui-plus"></use></svg></button>
      </div></div>
      ${hasContractChoice ? gachaToggleHTML('gachaPreferExclusive', '优先使用专属契约', draft.preferExclusive !== false) : ''}
      ${hasRoleTarget ? gachaToggleHTML('gachaStopRole', mysticPool ? '抽到保证目标停止' : '抽到 UP 角色停止', draft.stopRole) : ''}
      ${hasArtifactTarget ? gachaToggleHTML('gachaStopArtifact', '抽到 UP 羁绊停止', draft.stopArtifact) : ''}
      <button class="btn primary" id="gachaStart" type="button">▶ 开始抽卡</button>
    </div>`;
  const email = activeAccount;
  $('gachaCombinationButton')?.addEventListener('click', () => openCombinationPicker(state, pool, email));
  bindDropdown(root.querySelector('.gacha-pool'), value => {
    const selected = pools.find(entry => entry.id === value);
    if (!selected) return;
    selectGachaPool(draft, selected);
    renderGachaSettings();
    void saveGachaSettings(email);
  });
  const countInput = $('gachaDrawCount');
  const setCount = value => {
    draft.count = Math.max(1, Math.min(9999, Number.parseInt(value, 10) || 1));
    countInput.value = String(draft.count);
    void saveGachaSettings(email);
  };
  countInput.addEventListener('input', () => {
    countInput.value = countInput.value.replace(/[^0-9]/g, '').slice(0, 4);
    draft.count = countInput.value;
  });
  countInput.addEventListener('blur', () => setCount(countInput.value));
  root.querySelectorAll('[data-gacha-step]').forEach(button => button.addEventListener('click', () => {
    setCount((Number.parseInt(countInput.value, 10) || 1) + Number(button.dataset.gachaStep));
  }));
  for (const [id, key] of [['gachaPreferExclusive', 'preferExclusive'], ['gachaStopRole', 'stopRole'], ['gachaStopArtifact', 'stopArtifact']]) {
    $(id)?.addEventListener('change', event => { draft[key] = event.target.checked; void saveGachaSettings(email); });
  }
  $('gachaStart').addEventListener('click', () => {
    if (gachaState(email)?.job?.running) void stopGacha(email);
    else void startGacha(email);
  });
  root.querySelectorAll('.gacha-target-media img').forEach(img => img.addEventListener('error', () => { img.hidden = true; }));
  bindGachaContractImages();
  root.querySelectorAll('.dd-btn, .count-btn, input').forEach(control => {
    control.disabled ||= !!busy;
  });
  renderGachaProgress();
}

function gachaDisplayItems(pool) {
  return pool?.token ? [...pool.prices, pool.token] : pool?.prices || [];
}

function gachaBalanceHTML(item) {
  return `<span class="voting-ticket gacha-contract" title="${filterEscape(item.name)}" aria-label="${filterEscape(item.name)}，持有 ${filterEscape(fmtNum2(item.balance))}">
    <img src="${filterEscape(itemIcon(item.item))}" alt="" loading="lazy"><span>×</span><b data-gacha-balance="${filterEscape(item.item)}">${fmtNum2(item.balance)}</b></span>`;
}

function gachaContractsHTML(pool) {
  return pool?.prices.map(gachaBalanceHTML).join('') || '<span class="tdesc">暂无抽卡道具</span>';
}

function bindGachaContractImages() {
  $('gachaSettings')?.querySelectorAll('.gacha-contract img').forEach(img => img.addEventListener('error', () => {
    if (img.dataset.fallback) { img.hidden = true; return; }
    img.dataset.fallback = 'true';
    img.src = '/assets/icons/recruit.png';
  }));
}

function gachaTargetHTML(label, entries, kind) {
  return `<div class="gacha-target"><span class="gacha-target-label">${label}</span>${entries?.length ? entries.map(entry => `
    <div class="gacha-target-item"><span class="gacha-target-media ${kind}"><span aria-hidden="true">✦</span><img src="${filterEscape(entry.image)}" alt="" loading="lazy"></span><span>${filterEscape(entry.name)}</span></div>`).join('')
    : '<span class="tdesc">无 UP 目标</span>'}</div>`;
}

function gachaToggleHTML(id, label, checked, disabled) {
  return `<label class="gacha-stop-row request-delay-toggle"><span>${label}</span><span class="target-score-toggle"><input type="checkbox" id="${id}" role="switch" ${checked ? 'checked' : ''} ${disabled ? 'disabled' : ''}><span class="target-score-switch" aria-hidden="true"></span></span></label>`;
}

function renderGachaProgress() {
  const state = gachaState(), job = state?.job;
  const button = $('gachaStart'), progress = $('gachaPityProgress');
  if (!state || !gachaVisible() || !button || !progress) return;
  const running = !!job?.running, stopping = !!state.stopping || job?.state === 'stopping';
  button.textContent = state.starting ? '启动中…' : running ? (stopping ? '停止中…' : '停止') : '▶ 开始抽卡';
  button.classList.toggle('task-stop-button', running);
  button.disabled = !!state.starting || !!state.stopping || !!state.changing || (running ? stopping : !!job?.blocked
    || !state.data?.pools.some(pool => pool.id === state.draft?.poolId && pool.prices.length));
  button.title = job?.blocked ? '本次抽卡结果未确认，等待登录同步刷新' : '';
  const pool = state.data?.pools.find(entry => entry.id === state.draft?.poolId);
  if (!running && pool?.slots && pool.roles.length !== pool.slots) button.disabled = true;
  const count = Math.max(0, Number(pool?.guaranteedCount) || 0);
  const total = Math.max(0, Number(pool?.guarantee) || 0);
  $('gachaPityField').classList.toggle('hidden', total <= 0);
  $('gachaPityCount').textContent = `${count} / ${total}`;
  const percent = total ? Math.min(100, count / total * 100) : 0;
  progress.setAttribute('aria-valuemax', String(total));
  progress.setAttribute('aria-valuenow', String(Math.min(count, total)));
  progress.setAttribute('aria-valuetext', `保底计数 ${count} / ${total}`);
  progress.firstElementChild.style.width = `${percent}%`;
  if (pool) {
    for (const price of gachaDisplayItems(pool)) {
      const amount = $('gachaSettings')?.querySelector(`[data-gacha-balance="${CSS.escape(price.item)}"]`);
      if (amount) {
        amount.textContent = fmtNum2(price.balance);
        amount.parentElement.setAttribute('aria-label', `${price.name}，持有 ${fmtNum2(price.balance)}`);
      }
    }
  }
}

async function startGacha(email) {
  const state = gachaState(email);
  if (!state || state.starting || state.changing || state.job?.running) return;
  if (!/^[1-9][0-9]{0,3}$/.test(String(state.draft?.count))) {
    showMessageToast('抽取次数须为 1–9999 的整数', 'err'); return;
  }
  state.starting = true;
  state.pendingId ||= typeof crypto.randomUUID === 'function' ? crypto.randomUUID()
    : '10000000-1000-4000-8000-100000000000'.replace(/[018]/g, value =>
      (Number(value) ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> Number(value) / 4).toString(16));
  const params = { poolId: state.draft.poolId, count: Number(state.draft.count),
    stopRole: !!state.draft.stopRole, stopArtifact: !!state.draft.stopArtifact,
    preferExclusive: state.draft.preferExclusive !== false };
  const pool = state.data?.pools.find(entry => entry.id === params.poolId);
  if (pool?.slots) params.selected = [...pool.selected];
  renderGachaSettings();
  try {
    if (pool?.slots && !pool.locked) {
      const confirmed = await openConfirmDialog({ title: '确认招募组合', tone: 'warning', icon: 'ui-circle-check',
        message: `首次抽取后将锁定${pool.roles.map(role => role.name).join('、')}。`, confirmLabel: '开始抽卡' });
      if (!confirmed || email !== activeAccount || gachaState(email) !== state) return;
    }
    await state.saving;
    const data = await api('/api/gacha/start', { account: email, params, requestId: state.pendingId });
    if (gachaState(email) !== state) return;
    state.pendingId = null;
    applyGachaJob(email, data.job);
  } catch (error) {
    if (activeAccount === email) showMessageToast(`抽卡未能开始：${error.message}`, 'err');
    // If the local start reply was lost, read the existing job before any retry.
    await loadGachaOptions(email);
  } finally {
    state.starting = false;
    if (activeAccount === email && gachaVisible()) { renderGachaSettings(); renderGachaProgress(); }
  }
}

async function stopGacha(email) {
  const state = gachaState(email);
  if (!state?.job?.running || state.stopping || state.job.state === 'stopping') return;
  state.stopping = true;
  if (activeAccount === email && gachaVisible()) renderGachaProgress();
  try {
    const data = await api('/api/gacha/cancel', { account: email, id: state.job.id });
    applyGachaJob(email, data.job);
  } catch (error) {
    if (activeAccount === email) showMessageToast(`停止失败：${error.message}`, 'err');
  } finally {
    state.stopping = false;
    if (activeAccount === email && gachaVisible()) renderGachaProgress();
  }
}

document.addEventListener('DOMContentLoaded', () => {
  $('gachaBack')?.addEventListener('click', showToolboxHome);
  $('gachaTabs')?.addEventListener('click', event => {
    const tab = event.target.closest('[data-gacha-tab]')?.dataset.gachaTab;
    const state = gachaState();
    if (!state || !tab || (state.tab || 'summon') === tab) return;
    state.tab = tab;
    stopGachaHistoryPolling();
    enterGachaPage();
  });
});

function renderGachaTab() {
  const history = gachaState()?.tab === 'history';
  $('gachaSettings')?.classList.toggle('hidden', history);
  $('gachaHistory')?.classList.toggle('hidden', !history);
  $('gachaPage')?.querySelector('.gacha-workspace')?.classList.toggle('history-mode', history);
  $('gachaTabs')?.querySelectorAll('[data-gacha-tab]').forEach(button => {
    const selected = (button.dataset.gachaTab === 'history') === history;
    button.classList.toggle('active', selected);
    button.setAttribute('aria-pressed', String(selected));
  });
}
window.addEventListener('lucima:account-change', () => { if (gachaVisible()) enterGachaPage(); });
