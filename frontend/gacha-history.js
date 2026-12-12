/* Reads of local history never trigger game requests. Only entry/refresh queues a sync. */
const GACHA_HISTORY_CATEGORIES = [
  ['up', 'UP 招募'], ['mystic', '神秘招募'], ['normal', '常规招募'], ['galaxy', '银河招募'],
];
const GACHA_HISTORY_DISPLAY_REFERENCE = 120;
// Sprite order from left to right. Each title has a dark-theme and a light-theme ink.
const GACHA_RATING_DIALS = [
  ['绝世欧皇', '#82d8a6', '#176545'], ['双层至尊欧皇', '#9ad591', '#366538'],
  ['传说级欧皇', '#b5cf7c', '#50632b'], ['歪打正着的欧皇', '#cfc66d', '#665e22'],
  ['薛定谔的欧洲人', '#e5bc6a', '#74581b'], ['脱欧入非', '#f1b570', '#80521e'],
  ['面目全非', '#fab07a', '#8a4a24'], ['非入骨髓', '#ffab88', '#92412d'],
  ['绝世非酋', '#ffa796', '#983838'], ['万劫不复大非酋', '#ffa5a7', '#9e3046'],
  ['欧皇未遂', '#adb6c9', '#505f74'],
];
let gachaHistoryTimer = null;

document.addEventListener('DOMContentLoaded', () => {
  $('gachaHistoryRefresh').addEventListener('click', () => void refreshGachaHistory());
});

function gachaHistoryState(email = activeAccount) {
  const parent = gachaState(email);
  return parent ? (parent.history ||= {
    category: 'up', kind: 'role', showHistoricalPity: false, showOffBanner: true,
    page: 1, data: null, load: 0, loading: false, requesting: false, error: '',
  }) : null;
}

function gachaHistoryVisible(email = activeAccount) {
  return email === activeAccount && gachaVisible() && gachaState(email)?.tab === 'history';
}

function stopGachaHistoryPolling() {
  clearTimeout(gachaHistoryTimer);
  gachaHistoryTimer = null;
}

function pollGachaHistory(email, state) {
  stopGachaHistoryPolling();
  if (!gachaHistoryVisible(email) || gachaHistoryState(email) !== state
    || !['pending', 'syncing'].includes(state.data?.sync?.phase)) return;
  gachaHistoryTimer = setTimeout(() => {
    if (gachaHistoryVisible(email)) void loadGachaHistory(email);
  }, 1500);
}

function enterGachaHistory() {
  stopGachaHistoryPolling();
  renderGachaHistory();
  void refreshGachaHistory(activeAccount);
}

async function loadGachaHistory(email = activeAccount) {
  const state = gachaHistoryState(email);
  if (!state) return;
  const request = ++state.load;
  state.loading = true;
  const kind = state.category === 'galaxy' ? 'role' : state.kind;
  const showHistoricalPity = state.category === 'up' && state.showHistoricalPity;
  const showOffBanner = state.category !== 'mystic' || kind !== 'role' || state.showOffBanner;
  const params = new URLSearchParams({ account: email, category: state.category, kind, page: String(state.page) });
  if (showHistoricalPity) params.set('showHistoricalPity', '1');
  if (!showOffBanner) params.set('showOffBanner', '0');
  try {
    const data = await api('/api/gacha/history?' + params);
    if (gachaHistoryState(email) !== state || request !== state.load) return;
    state.data = { ...data, showHistoricalPity, showOffBanner };
    state.page = data.page;
    state.error = '';
  } catch (error) {
    if (gachaHistoryState(email) !== state || request !== state.load) return;
    state.error = error.message;
    if (gachaHistoryVisible(email)) stopGachaHistoryPolling();
  } finally {
    if (gachaHistoryState(email) === state && request === state.load) {
      state.loading = false;
      if (gachaHistoryVisible(email)) {
        renderGachaHistory();
        if (!state.error) pollGachaHistory(email, state);
      }
    }
  }
}

async function refreshGachaHistory(email = activeAccount) {
  const state = gachaHistoryState(email);
  if (!state || state.requesting) return;
  state.requesting = true;
  state.error = '';
  // Show the durable local copy immediately, even if this sync cannot run.
  const reading = loadGachaHistory(email);
  if (gachaHistoryVisible(email)) renderGachaHistory();
  try {
    await api('/api/gacha/history/sync', { account: email });
    await reading;
    if (gachaHistoryState(email) === state) await loadGachaHistory(email);
  } catch (error) {
    await reading;
    if (gachaHistoryState(email) === state) state.error = error.message;
    if (gachaHistoryVisible(email)) stopGachaHistoryPolling();
  } finally {
    state.requesting = false;
    if (gachaHistoryVisible(email)) renderGachaHistory();
  }
}

function renderGachaHistory() {
  const root = $('gachaHistory'), state = gachaHistoryState();
  if (!root || !state || !gachaHistoryVisible()) return;
  const overview = $('gachaHistoryOverview'), detail = $('gachaHistoryDetail');
  const data = state.data, sync = data?.sync;
  const rating = data?.rating;
  const ratingLabel = $('gachaHistoryRating');
  ratingLabel.textContent = rating?.label || '…';
  const dial = GACHA_RATING_DIALS.findIndex(([label]) => label === rating?.label);
  const summaryPanel = $('gachaHistorySummary');
  summaryPanel.style.setProperty('--rating-color', GACHA_RATING_DIALS[dial]?.[1] || '#adb6c9');
  summaryPanel.style.setProperty('--rating-light-ink', GACHA_RATING_DIALS[dial]?.[2] || '#505f74');
  summaryPanel.style.setProperty('--rating-position', `${dial < 0 ? 100 : dial * 100 / (GACHA_RATING_DIALS.length - 1)}%`);
  const syncing = state.requesting || ['pending', 'syncing'].includes(sync?.phase);
  const error = state.error || (sync?.phase === 'failed' ? sync.error : '');
  let status = '';
  if (sync?.phase === 'pending' || state.requesting) status = '等待任务空闲后同步';
  if (sync?.phase === 'syncing') status = `同步中 ${sync.done} / ${sync.total}`;
  if (error) status = `同步失败：${error}`;
  const statusLabel = $('gachaHistoryStatus'), refreshButton = $('gachaHistoryRefresh');
  statusLabel.textContent = status;
  statusLabel.title = status;
  statusLabel.classList.toggle('error', Boolean(error));
  refreshButton.disabled = syncing;
  refreshButton.classList.toggle('loading', syncing);
  const summary = new Map((data?.summary || []).map(row => [row.id, row]));
  const galaxy = state.category === 'galaxy';
  const up = state.category === 'up';
  const kind = galaxy ? 'role' : state.kind;
  const mysticRole = state.category === 'mystic' && kind === 'role';
  const matching = data?.category === state.category && data?.kind === kind
    && data?.showHistoricalPity === (up && state.showHistoricalPity)
    && data?.showOffBanner === (!mysticRole || state.showOffBanner);
  const rows = matching ? data.rows : [];
  const neutralMax = Math.max(1, ...(rows || []).map(row => row.count));
  const cards = GACHA_HISTORY_CATEGORIES.map(([id, name]) => {
    const row = summary.get(id);
    const roles = row?.roles || 0, artifacts = row?.artifacts || 0;
    const hasArtifacts = id !== 'galaxy';
    const average = count => count ? fmtNum2(Math.round(row.total / count * 10) / 10) : '—';
    return `<button class="card gacha-history-stat ${state.category === id ? 'active' : ''}" type="button" data-history-category="${id}" aria-pressed="${state.category === id}">
      <span class="gacha-history-stat-content">
        <span class="gacha-history-stat-title">${name}</span>
        <span class="gacha-history-total">${fmtNum2(row?.total || 0)}<small>抽</small></span>
        <span class="gacha-history-stat-details">
          <span aria-hidden="true"></span>
          <span class="gacha-history-stat-column-title">团员</span>
          ${hasArtifacts ? '<span class="gacha-history-stat-column-title">羁绊</span>' : ''}
          <span class="gacha-history-stat-row-label">出货数</span>
          <b>${fmtNum2(roles)}</b>
          ${hasArtifacts ? `<b>${fmtNum2(artifacts)}</b>` : ''}
          <span class="gacha-history-stat-row-label">平均抽数</span>
          <b>${average(roles)}</b>
          ${hasArtifacts ? `<b>${average(artifacts)}</b>` : ''}
        </span>
      </span>
    </button>`;
  }).join('');
  if (overview.innerHTML !== cards) overview.innerHTML = cards;
  detail.innerHTML = `<div class="b-tabs gacha-history-pools" role="group" aria-label="招募类型">${GACHA_HISTORY_CATEGORIES.map(([id, name]) =>
          `<button class="b-tab ${state.category === id ? 'active' : ''}" type="button" data-history-category="${id}" aria-pressed="${state.category === id}">${name}</button>`).join('')}</div>
      ${galaxy ? '' : `<div class="gacha-history-filters">
        <div class="seg" role="group" aria-label="五星类型">${[['role', '团员'], ['artifact', '羁绊']].map(([id, label]) =>
          `<button type="button" data-history-kind="${id}" class="${kind === id ? 'active' : ''}" aria-pressed="${kind === id}">${label}</button>`).join('')}</div>
        ${up ? gachaToggleHTML('gachaHistoryPityToggle', '显示历史已垫', state.showHistoricalPity) : ''}
        ${mysticRole ? gachaToggleHTML('gachaHistoryOffBannerToggle', '显示歪的团员', state.showOffBanner) : ''}
      </div>`}
      <div class="gacha-history-rows">${rows?.length ? rows.map(row => gachaHistoryRowHTML(row, neutralMax)).join('')
        : `<div class="gacha-history-empty">${error && !matching ? '记录加载失败，请刷新重试' : state.loading || !matching ? '正在读取记录…' : '暂无记录'}</div>`}</div>
      <div class="gacha-history-pager"><button class="mini" type="button" data-history-page="-1" ${!matching || data.page <= 1 ? 'disabled' : ''}>上一页</button>
        <span>${matching ? data.page : 1} / ${matching ? data.pages : 1}</span>
        <button class="mini" type="button" data-history-page="1" ${!matching || data.page >= data.pages ? 'disabled' : ''}>下一页</button></div>`;
  positionGachaHistoryStamps(detail);
  const email = activeAccount;
  root.onclick = event => {
    const button = event.target.closest('[data-history-category]');
    if (!button || state.category === button.dataset.historyCategory) return;
    state.category = button.dataset.historyCategory;
    state.page = 1;
    renderGachaHistory();
    void loadGachaHistory(email);
  };
  root.querySelectorAll('[data-history-kind]').forEach(button => button.addEventListener('click', () => {
    if (state.kind === button.dataset.historyKind) return;
    state.kind = button.dataset.historyKind;
    state.page = 1;
    renderGachaHistory();
    void loadGachaHistory(email);
  }));
  $('gachaHistoryPityToggle')?.addEventListener('change', event => {
    state.showHistoricalPity = event.target.checked;
    state.page = 1;
    renderGachaHistory();
    void loadGachaHistory(email);
  });
  $('gachaHistoryOffBannerToggle')?.addEventListener('change', event => {
    state.showOffBanner = event.target.checked;
    state.page = 1;
    renderGachaHistory();
    void loadGachaHistory(email);
  });
  root.querySelectorAll('[data-history-page]').forEach(button => button.addEventListener('click', () => {
    state.page += Number(button.dataset.historyPage);
    void loadGachaHistory(email);
  }));
  root.querySelectorAll('.gacha-history-avatar img').forEach(img => img.addEventListener('error', () => { img.hidden = true; }));
}

function gachaHistoryRowHTML(row, neutralMax) {
  const useDisplayReference = row.category === 'galaxy'
    || (row.category === 'up' && !row.guarantee && row.poolId?.startsWith('MultiSummonLimit'));
  const reference = useDisplayReference ? GACHA_HISTORY_DISPLAY_REFERENCE : row.guarantee;
  const neutral = !(reference > 0);
  const fraction = row.count / (neutral ? neutralMax : reference);
  const tone = neutral ? 'neutral' : fraction <= 1 / 3 ? 'early' : fraction <= 2 / 3 ? 'middle' : 'late';
  const width = Math.min(100, Math.max(0, fraction * 100));
  const image = row.sid ? (row.kind === 'role' ? `/assets/avatars/${encodeURIComponent(row.sid)}.png`
    : `/assets/gacha/artifacts/${encodeURIComponent(row.sid)}.webp`) : null;
  const name = row.pending ? '尚未出五星' : row.name;
  const pool = row.category === 'up' ? `<div class="gacha-history-pool-name">${filterEscape(row.poolName)}</div>` : '';
  const offBanner = !row.pending && row.offBanner === true;
  const stampTitle = row.category === 'mystic' ? '抽到三系五星' : '抽到非 UP 五星';
  return `<div class="gacha-history-row ${row.pending ? 'pending' : ''}" data-history-row="${filterEscape(row.id)}">
    <span class="gacha-target-media gacha-history-avatar"><span aria-hidden="true">${row.pending ? '?' : '✦'}</span>${image ? `<img src="${image}" alt="" loading="lazy">` : ''}</span>
    ${row.pending ? '<span class="gacha-history-avatar-label">未知</span>' : `<span class="gacha-history-result-name" title="${filterEscape(name)}">${filterEscape(name)}</span>`}
    <div class="gacha-history-progress">
      <div class="gacha-history-bar ${tone}${offBanner ? ' has-stamp' : ''}" style="--history-width:${width}%" role="meter" aria-label="${filterEscape(name)}，${row.count} 抽" aria-valuemin="0" aria-valuemax="${neutral ? neutralMax : reference}" aria-valuenow="${Math.min(row.count, neutral ? neutralMax : reference)}" aria-valuetext="${row.count} 抽">
        <span class="gacha-history-fill" style="width:${width}%"></span><span class="gacha-history-count"><span class="gacha-history-count-text">${row.count}<small> 抽</small></span></span>
        ${offBanner ? `<img class="gacha-history-stamp" src="/static/gacha-off-banner.svg" alt="歪" title="${stampTitle}" width="34" height="34">` : ''}
      </div>
    </div>
    ${pool}
  </div>`;
}

function positionGachaHistoryStamps(root) {
  root.querySelectorAll('.gacha-history-bar.has-stamp').forEach(bar => {
    const fill = bar.querySelector('.gacha-history-fill');
    const text = bar.querySelector('.gacha-history-count-text');
    const stamp = bar.querySelector('.gacha-history-stamp');
    if (!fill || !text || !stamp) return;
    const barRect = bar.getBoundingClientRect();
    const fillWidth = fill.getBoundingClientRect().width;
    const textRect = text.getBoundingClientRect();
    const textEnd = textRect.right - barRect.left;
    const stampWidth = stamp.getBoundingClientRect().width || 34;
    const afterFill = fillWidth + 10;
    const afterText = textEnd + 10;
    const placement = fillWidth >= afterText ? 'after-fill' : 'after-count';
    const left = Math.min(Math.max(placement === 'after-fill' ? afterFill : afterText, 0),
      Math.max(0, barRect.width - stampWidth));
    bar.dataset.stampPlacement = placement;
    bar.style.setProperty('--stamp-left', `${left}px`);
  });
}
