/* Anniversary rewards are read from the same cache as the account scheduler. */
function renderAnniversaryOptions() {
  return '<div class="anniversary-wrap arena-wrap"><div class="tdesc">正在加载周年挑战…</div></div>';
}

function bindAnniversaryOptions(id) {
  const root = $(`auto-${id}`);
  bindAccountPanel(root.querySelector('.anniversary-toggle'), root.querySelector('.auto-body'), `auto:${id}`, {
    onOpen: () => loadAnniversaryOptions(id), onRestore: () => renderAnniversaryProgress(id),
  });
  renderAnniversaryProgress(id);
}

async function loadAnniversaryOptions(id) {
  const root = $(`auto-${id}`), email = activeAccount;
  if (!root || !email || root._anniversaryLoading) return;
  root._anniversaryLoading = true;
  try {
    const data = await api('/api/anniversary/options?account=' + encodeURIComponent(email));
    setAccountOptionCache('anniversary', data, email);
    if (activeAccount === email && root.isConnected) renderAnniversaryProgress(id, data);
  } catch (error) {
    if (activeAccount === email && root.isConnected)
      root.querySelector('.anniversary-wrap').textContent = `加载失败：${error.message}`;
  } finally { root._anniversaryLoading = false; }
}

function renderAnniversaryProgress(id = 'anniversary', data = null) {
  const root = $(`auto-${id}`), email = activeAccount;
  const host = root?.querySelector('.anniversary-wrap');
  if (!host) return;
  const state = data || [NEXT_CLAIMS[id], accountOptionCache('anniversary')].filter(Boolean)
    .sort((a, b) => (b.serverNowMs || 0) - (a.serverNowMs || 0))[0];
  if (!state) return;
  const offset = (state.localNowMs || Date.now()) - (state.serverNowMs || Date.now());
  const events = (state.activities || []).filter(a => a.endMs == null || a.endMs + offset > Date.now());
  const shape = JSON.stringify([email, state.dataVersion, events]);
  if (root._anniversaryShape === shape) return;
  root._anniversaryShape = shape;
  // Preserve horizontal position while quest progress and claim marks update.
  const scroll = new Map([...host.querySelectorAll('[data-reward-track]')]
    .map(node => [node.dataset.rewardTrack, node.scrollLeft]));
  host.innerHTML = events.map(a => {
    const known = Number.isFinite(a.points), total = a.total || 1;
    return `<section class="anniversary-activity">
      <div class="anniversary-heading"><strong>${filterEscape(a.name)}</strong>
        <span class="anniversary-score"><img src="${itemIcon(filterEscape(a.pointItem))}" alt="积分"><b>${known ? a.points.toLocaleString() : '—'}</b><span>/ ${total}</span></span>
      </div>
      ${a.endMs == null ? '' : `<div class="tdesc">结束时间：${fmtClock(a.endMs + offset)}</div>`}
      ${rewardTrackHTML(a.tiers || [], a.points, { key: a.id })}
      <div class="guild-weekly-tasks anniversary-quests">${(a.quests || []).map(q => {
        const known = Number.isFinite(q.count) && Number.isFinite(q.target) && q.target > 0;
        const percent = known ? Math.max(0, Math.min(100, q.count / q.target * 100)) : 0;
        const mode = q.claimed ? 'claimed' : q.ready ? 'ready' : known ? 'progress' : 'unknown';
        const label = { claimed: '已领取', ready: '可领取', progress: '进行中', unknown: '待同步' }[mode];
        return `<div class="guild-weekly-task ${mode}" data-anniversary-quest="${filterEscape(q.id)}">
          <span class="guild-weekly-task-name">${filterEscape(q.name.replace(/^【每日】/, ''))}<span class="anniversary-quest-rewards">${rewardItemsHTML(q.rewards)}</span></span>
          <span class="guild-weekly-task-state">${label}</span>
          <div class="guild-weekly-progress" role="progressbar" aria-label="${filterEscape(q.name)}" aria-valuemin="0" aria-valuemax="${known ? q.target : 100}" ${known ? `aria-valuenow="${Math.max(0, Math.min(q.count, q.target))}"` : ''}><span style="width:${percent}%"></span></div>
          <span class="guild-weekly-count">${known ? `${q.count.toLocaleString()}/${q.target.toLocaleString()}` : '—'}</span>
        </div>`;
      }).join('')}</div>
    </section>`;
  }).join('') || `<div class="tdesc">${filterEscape(state.note || '暂无进行中的周年挑战')}</div>`;
  host.querySelectorAll('[data-reward-track]').forEach(node => {
    node.scrollLeft = scroll.get(node.dataset.rewardTrack) || 0;
  });
  host.querySelectorAll('img').forEach(image => image.addEventListener('error', () => {
    if (image.dataset.fallback) { image.hidden = true; return; }
    image.dataset.fallback = 'true';
    image.src = '/assets/ui/activity.png';
  }));
}
