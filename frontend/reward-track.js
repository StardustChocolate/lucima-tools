/* Shared cumulative reward line for anniversary, guild and story milestones. */
class RewardTrack extends HTMLElement {
  connectedCallback() {
    this.visibilityObserver = new ResizeObserver(() => this.positionOnOpen());
    this.visibilityObserver.observe(this);
  }

  disconnectedCallback() {
    this.visibilityObserver.disconnect();
    this.positioned = false;
  }

  positionOnOpen(previousLeft) {
    if (!this.clientWidth) { this.positioned = false; return; }
    if (this.positioned) return;
    this.positioned = true;
    if (previousLeft != null) { this.scrollLeft = previousLeft; return; }
    const reached = this.querySelectorAll('.reward-tier.claimed, .reward-tier.ready');
    const last = reached[reached.length - 1];
    // Leave the last reached reward at the start with its icon fully visible.
    this.scrollLeft = last ? last.offsetLeft : 0;
  }
}
customElements.define('reward-track', RewardTrack);

function renderRewardTracks(host, html, scope) {
  if (host._rewardMarkup === html && host._rewardScope === scope) return;
  const positions = new Map();
  if (host._rewardScope === scope) {
    for (const track of host.querySelectorAll('reward-track')) {
      if (track.positioned && track.clientWidth && (track.scrollLeft || track.querySelector('.reward-tier:not(.unknown)')))
        positions.set(track.dataset.rewardTrack, track.scrollLeft);
    }
  }
  host.innerHTML = html;
  host._rewardMarkup = html;
  host._rewardScope = scope;
  for (const track of host.querySelectorAll('reward-track')) {
    track.positionOnOpen(positions.get(track.dataset.rewardTrack));
  }
}

function rewardItemsHTML(rewards, icon = itemIcon) {
  return (rewards || []).map(reward => `<span class="reward-icon" title="${filterEscape(reward.name)} ×${reward.count}">
    <img src="${filterEscape(icon(reward.item))}" alt="${filterEscape(reward.name)}" loading="lazy"><span>×${reward.count}</span>
  </span>`).join('');
}

function rewardTrackHTML(tiers, points, { label = '累计积分', key = '', icon = itemIcon } = {}) {
  if (!tiers.length) return '';
  const first = tiers[0].target, total = tiers[tiers.length - 1].target;
  const span = total - first;
  const gaps = tiers.slice(1).map((tier, index) => tier.target - tiers[index].target).filter(gap => gap > 0);
  // Uneven thresholds still need enough space for adjacent icons and labels.
  const width = gaps.length ? span / Math.min(...gaps) * 62 : 0;
  const known = Number.isFinite(points);
  const fill = known ? Math.max(0, Math.min(100, (points - first) / (span || 1) * 100)) : 0;
  const labels = { claimed: '已领取', ready: '可领取', progress: '未达成', unknown: '待同步', uncertain: '待确认' };
  return `<reward-track class="reward-track" data-reward-track="${filterEscape(key)}" tabindex="0" aria-label="${filterEscape(label)}奖励，可横向滚动查看">
    <div class="reward-road" style="--reward-track-width:${width}px">
      <div class="reward-path" role="progressbar" aria-label="${filterEscape(label)}" aria-valuemin="0" aria-valuemax="${total}" ${known ? `aria-valuenow="${Math.max(0, Math.min(points, total))}"` : ''}><span style="width:${fill}%"></span></div>
      ${tiers.map(tier => {
        const position = span ? (tier.target - first) / span * 100 : 0;
        const mode = tier.state in labels ? tier.state
          : tier.claimed ? 'claimed' : tier.ready ? 'ready' : tier.known ? 'progress' : 'unknown';
        const caption = tier.label || tier.target.toLocaleString();
        const title = `${tier.label || caption + ' 积分'} · ${labels[mode]}：${(tier.rewards || []).map(r => `${r.name} ×${r.count}`).join('、')}`;
        return `<div class="reward-tier ${mode}" style="left:${position}%" tabindex="0" title="${filterEscape(title)}" aria-label="${filterEscape(title)}">
          <div class="reward-tier-icons">${rewardItemsHTML(tier.rewards, icon)}</div>
          <span class="reward-node">${mode === 'claimed' ? '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="m4 8 2.5 2.5L12 5"/></svg>' : ''}</span>
          <span class="reward-target">${filterEscape(caption)}</span>
        </div>`;
      }).join('')}
    </div>
  </reward-track>`;
}
