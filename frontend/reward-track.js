/* Shared cumulative reward line for anniversary and guild milestones. */
function rewardItemsHTML(rewards) {
  return (rewards || []).map(reward => `<span class="reward-icon" title="${filterEscape(reward.name)} ×${reward.count}">
    <img src="${itemIcon(filterEscape(reward.item))}" alt="${filterEscape(reward.name)}" loading="lazy"><span>×${reward.count}</span>
  </span>`).join('');
}

function rewardTrackHTML(tiers, points, { label = '累计积分', key = '' } = {}) {
  if (!tiers.length) return '';
  const first = tiers[0].target, total = tiers[tiers.length - 1].target;
  const span = total - first;
  const gaps = tiers.slice(1).map((tier, index) => tier.target - tiers[index].target).filter(gap => gap > 0);
  // Uneven thresholds still need enough space for adjacent icons and labels.
  const width = gaps.length ? span / Math.min(...gaps) * 62 : 0;
  const known = Number.isFinite(points);
  const fill = known ? Math.max(0, Math.min(100, (points - first) / (span || 1) * 100)) : 0;
  const labels = { claimed: '已领取', ready: '可领取', progress: '未达成', unknown: '待同步', uncertain: '待确认' };
  return `<div class="reward-track" data-reward-track="${filterEscape(key)}" tabindex="0" aria-label="${filterEscape(label)}奖励，可横向滚动查看">
    <div class="reward-road" style="--reward-track-width:${width}px">
      <div class="reward-path" role="progressbar" aria-label="${filterEscape(label)}" aria-valuemin="0" aria-valuemax="${total}" ${known ? `aria-valuenow="${Math.max(0, Math.min(points, total))}"` : ''}><span style="width:${fill}%"></span></div>
      ${tiers.map(tier => {
        const position = span ? (tier.target - first) / span * 100 : 0;
        const mode = tier.state in labels ? tier.state
          : tier.claimed ? 'claimed' : tier.ready ? 'ready' : tier.known ? 'progress' : 'unknown';
        const title = `${tier.target.toLocaleString()} 积分 · ${labels[mode]}：${(tier.rewards || []).map(r => `${r.name} ×${r.count}`).join('、')}`;
        return `<div class="reward-tier ${mode}" style="left:${position}%" tabindex="0" title="${filterEscape(title)}" aria-label="${filterEscape(title)}">
          <div class="reward-tier-icons">${rewardItemsHTML(tier.rewards)}</div>
          <span class="reward-node">${mode === 'claimed' ? '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="m4 8 2.5 2.5L12 5"/></svg>' : ''}</span>
          <span class="reward-target">${tier.target.toLocaleString()}</span>
        </div>`;
      }).join('')}
    </div>
  </div>`;
}
