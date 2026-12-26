/* Event-shop options use cached account state; purchases run in the scheduler. */
function activityStoreGoodName(good) {
  const name = String(good.name || good.item || '');
  const amount = Number(good.amount);
  const namedAmount = name.match(/^(\d+)\s*[个個]/u)?.[1]
    ?? name.match(/[x×]\s*(\d+)\s*$/iu)?.[1];
  return name + (amount > 1 && Number(namedAmount) !== amount ? ` ×${amount}` : '');
}

function renderActivityStoreOptions() {
  return '<div class="activity-store-wrap arena-wrap"><div class="tdesc">正在加载商店…</div></div>';
}

// Both shelves follow the task viewport, including changes to the bottom log panel.
const storeViewport = window.ResizeObserver && new ResizeObserver(([entry]) => {
  entry.target.style.setProperty('--store-viewport', `${entry.contentRect.height}px`);
});

function bindActivityStoreOptions(id) {
  const root = $(`auto-${id}`);
  storeViewport?.observe($('content'));
  bindAccountPanel(root.querySelector('.activity-store-toggle'), root.querySelector('.auto-body'), `auto:${id}`, {
    onOpen: () => loadActivityStoreOptions(id),
    onRestore: () => renderActivityStoreProgress(id),
  });
  renderActivityStoreProgress(id);
}

async function loadActivityStoreOptions(id) {
  const root = $(`auto-${id}`), email = activeAccount;
  if (!root || !email || root._activityStoreLoading) return;
  root._activityStoreLoading = true;
  try {
    const data = await api('/api/activity-store/options?account=' + encodeURIComponent(email));
    setAccountOptionCache('activityStore', data, email);
    if (activeAccount === email && root.isConnected) renderActivityStoreProgress(id, data);
  } catch (error) {
    if (activeAccount === email && root.isConnected)
      root.querySelector('.activity-store-wrap').textContent = `加载失败：${error.message}`;
  } finally { root._activityStoreLoading = false; }
}

function activityStoreView(state, selectedTab) {
  const now = Date.now();
  const offset = (state.localNowMs ?? now) - (state.serverNowMs ?? now);
  const serverNow = now - offset;
  const shops = (state.stores || []).filter(shop => shop.endMs == null || shop.endMs > serverNow)
    .sort((a, b) => Number(!!b.regular) - Number(!!a.regular) || a.catalogIndex - b.catalogIndex);
  const daysLeft = shops.map(s => s.endMs == null ? null : Math.ceil((s.endMs - serverNow) / 86400000));
  const shop = shops.find(shop => shop.id === selectedTab) || shops[0];
  const goods = shop?.goods.filter(g => g.limit !== 0) || [];
  if (shop?.shelfOrder) {
    const positions = new Map(shop.shelfOrder.map((id, i) => [id, i]));
    goods.sort((a, b) => (positions.get(a.id) ?? Infinity) - (positions.get(b.id) ?? Infinity));
  }
  return { shops, shop, goods, daysLeft, offset };
}

function activityStoreHeadingHTML({ shops, shop, daysLeft, offset }, required) {
  return `<div class="b-tabs activity-store-tabs" role="group" aria-label="切换商店">${shops.map((s, index) => {
      // Older local catalogs did not include the official store portrait.
      const portrait = s.portrait === undefined ? /^Activity(H\d+)$/.exec(s.id)?.[1] : s.portrait;
      const icon = s.regular && /^\w+$/.test(s.icon || '') ? `/assets/ui/${s.icon}.png`
        : /^H\d+$/.test(portrait) ? `/assets/avatars/${portrait}.png` : '/assets/ui/activity.png';
      const name = filterEscape(s.name || s.id);
      const label = s.regular ? name : '活动商店';
      const remaining = daysLeft[index] == null ? '' : `剩 ${daysLeft[index]} 天`;
      return `<button type="button" class="b-tab ${s.id === shop.id ? 'active' : ''}"
        data-event-store="${filterEscape(s.id)}" aria-pressed="${s.id === shop.id}"
        aria-label="${s.regular ? name : '活动商店 · ' + name}${remaining ? '，' + remaining : ''}" title="${name}">
        <img src="${icon}" alt=""><span class="activity-store-tab-copy">${label}${remaining ? `<small>${remaining}</small>` : ''}</span></button>`;
    }).join('')}</div>
    <div class="activity-store-heading${shop.endMs == null ? '' : ' has-deadline'}">
      <div class="guild-store-balances">${Object.entries(shop.wallet || {}).map(([sid, count]) =>
        `<span title="${required ? '持有数量 / 所需数量' : '持有数量'}"><img src="${itemIcon(sid)}" alt=""><span class="activity-store-amount"><b>${fmtNum2(count)}</b>${required ? `<span>/ ${fmtNum2(required[sid])}</span>` : ''}</span></span>`).join('')}</div>
      ${shop.endMs == null ? '' : `<span class="activity-store-deadline">兑换截止<span>：</span><time>${fmtClock(shop.endMs + offset)}</time></span>`}
      <label class="bt-opt activity-store-all">全选<input type="checkbox">${checkboxUIHTML()}</label>
    </div>`;
}

function syncActivityStoreAll(input, goods, isPicked, disabled = false) {
  const count = goods.filter(isPicked).length;
  input.disabled = disabled || !goods.length;
  input.checked = count > 0 && count === goods.length;
  input.indeterminate = count > 0 && count < goods.length;
}

function activityStoreProductParts(good, shop, extraNote = '') {
  const stock = good.limit > 0 ? `剩余 ${good.remaining ?? '—'}/${good.limit}` : '不限购';
  const note = good.waiting || good.error ? '等待登录同步刷新'
    : good.unsupported ? '购买规则暂不支持' : good.requirement || (!good.available ? '暂未开放'
    : good.remaining === 0 ? '已售罄' : stock + extraNote);
  const cycle = {Day:'每日', Week:'每周', Month:'每月'}[good.reset];
  const icon = good.icon === 'activity_on' ? '/assets/ui/activity_on.png'
    : /^H\d+$/.test(good.item) ? `/assets/avatars/${good.item}.png` : itemIcon(good.item);
  const name = filterEscape(shop.regular ? good.name : activityStoreGoodName(good));
  return {
    name,
    icon: `<img class="guild-store-icon" src="${icon}" alt="" loading="lazy">`,
    stock: `<span class="guild-store-stock ${good.waiting || good.error ? 'error' : ''}">${cycle ? cycle + ' · ' : ''}${filterEscape(note)}</span>`,
    price: `<span class="guild-store-price"><img src="${itemIcon(good.currency)}" alt="">${fmtNum2(good.price)}</span>`,
  };
}

function bindActivityStoreImages(host) {
  host.querySelectorAll('img').forEach(image => image.addEventListener('error', () => {
    if (image.dataset.fallback) { image.hidden = true; return; }
    image.dataset.fallback = 'true';
    image.src = '/assets/ui/activity.png';
  }));
}

function renderActivityStoreProgress(id = 'activity_store', data = null) {
  const root = $(`auto-${id}`), email = activeAccount;
  const host = root?.querySelector('.activity-store-wrap');
  const ui = accountUiState(email);
  if (!host || !ui) return;
  const state = data || [NEXT_CLAIMS[id], accountOptionCache('activityStore')].filter(Boolean)
    .sort((a, b) => (b.serverNowMs || 0) - (a.serverNowMs || 0))[0];
  if (!state) return;
  const view = activityStoreView(state, ui.activityStoreTab);
  const { shop, goods, daysLeft } = view;
  const selected = new Set(ACCOUNTS[email]?.params?.[id]?.items || []);
  const periods = ACCOUNTS[email]?.params?.[id]?.periods || {};
  const shape = JSON.stringify([email, state, shop?.id, daysLeft, [...selected], periods]);
  if (root._activityStoreShape === shape) return;
  root._activityStoreShape = shape;
  root._activityStoreState = state;
  if (!shop) {
    host.innerHTML = `<div class="tdesc">${filterEscape(state.stores?.length ? '暂无开放的商店' : state.note || '暂无开放的商店')}</div>`;
    return;
  }
  ui.activityStoreTab = shop.id;
  const isPicked = g => selected.has(g.id) && (!(shop.id in periods) || periods[shop.id] === shop.startMs);
  const required = Object.fromEntries(Object.keys(shop.wallet || {}).map(sid => [sid, 0]));
  goods.filter(g => g.limit > 0 && isPicked(g) && (!shop.regular || (g.available && !g.unsupported))).forEach(g => {
    if (g.remaining == null || required[g.currency] === null) required[g.currency] = null;
    else required[g.currency] = (required[g.currency] || 0) + g.price * g.remaining;
  });
  const shelfKey = JSON.stringify([email, shop.id, shop.startMs]);
  const previousShelf = host.querySelector('.activity-store-goods');
  const scrollTop = previousShelf?.dataset.shelf === shelfKey ? previousShelf.scrollTop : 0;
  host.innerHTML = activityStoreHeadingHTML(view, required) + `<div class="activity-store-goods"
    data-shelf="${filterEscape(shelfKey)}" role="region" aria-label="商品货架" tabindex="0">${goods.map(g => {
    const { icon, name, stock, price } = activityStoreProductParts(g, shop);
    return `<label class="bt-opt guild-store-good ${isPicked(g) ? 'selected' : ''}" data-event-good="${filterEscape(g.id)}">
      ${icon}<span class="guild-store-copy"><span class="guild-store-name">${name}</span>${stock}</span>${price}
      <input type="checkbox" ${isPicked(g) ? 'checked' : ''}>
      ${checkboxUIHTML()}
    </label>`;
  }).join('')}</div>`;
  if (scrollTop) host.querySelector('.activity-store-goods').scrollTop = scrollTop;
  bindActivityStoreImages(host);
  host.querySelectorAll('[data-event-store]').forEach(button => button.addEventListener('click', () => {
    ui.activityStoreTab = button.dataset.eventStore;
    renderActivityStoreProgress(id, state);
  }));
  const savePicks = async (targets, checked) => {
    const account = ACCOUNTS[email];
    if (email !== activeAccount || accountUiState(email) !== ui || !host.isConnected) return;
    const previous = account.params?.[id];
    const items = new Set(previous?.items || []);
    const periods = {...previous?.periods};
    if (shop.id in periods && periods[shop.id] !== shop.startMs)
      shop.goods.forEach(g => items.delete(g.id));
    if (!shop.regular) periods[shop.id] = shop.startMs;
    for (const good of targets) checked ? items.add(good.id) : items.delete(good.id);
    const next = {...previous, items: [...items], periods};
    account.params = {...account.params, [id]: next};
    renderActivityStoreProgress(id, root._activityStoreState);
    try {
      await api('/api/toggles', {account: email, toggles: account.toggles, params: {[id]: next}});
    } catch (error) {
      if (account.params?.[id] === next) {
        if (previous) account.params[id] = previous;
        else delete account.params[id];
        if (email === activeAccount && ACCOUNTS[email] === account) renderActivityStoreProgress(id);
      }
      logRequestFailure(email, '保存购买目标失败', error);
    }
  };
  host.querySelectorAll('[data-event-good] input').forEach((input, i) => {
    input.addEventListener('change', () => savePicks([goods[i]], input.checked));
  });
  const all = host.querySelector('.activity-store-all input');
  syncActivityStoreAll(all, goods, isPicked);
  all.addEventListener('change', async () => {
    if (!all.checked) return savePicks(goods, false);
    syncActivityStoreAll(all, goods, isPicked);
    const confirmed = await openConfirmDialog({
      title: '全选当前商店商品？', message: '全选会实时生效，确定商店中没有不想购买的物品吗？',
      confirmLabel: '确认全选', icon: 'ui-circle-check', tone: 'warning', returnFocus: all,
    });
    if (!confirmed || !host.isConnected || email !== activeAccount || accountUiState(email) !== ui) return;
    // Stock and balances may refresh while the dialog is open. Only accept the same shelf.
    const current = activityStoreView(root._activityStoreState, ui.activityStoreTab);
    const ids = new Set(goods.map(g => g.id));
    if (current.shop?.id !== shop.id || current.shop.startMs !== shop.startMs ||
        current.goods.length !== ids.size || current.goods.some(g => !ids.has(g.id))) {
      renderActivityStoreProgress(id, root._activityStoreState);
      showMessageToast('商店已更新，请重新选择商品', 'warn');
      return;
    }
    await savePicks(goods, true);
  });
}

function renderStoreWidget(t) {
  return `<div class="shop-widget store-host" id="store-${t.id}">
    <div class="shop-head">
      <div class="ticon">${taskIconHTML(t.id, "🛍️")}</div>
      <div class="tinfo"><div class="tname">${t.name}</div><div class="tdesc">${t.desc}</div></div>
      <button type="button" class="mini store-toggle" aria-controls="store-options-${t.id}">选项 ▸</button>
    </div>
    <div class="shop-body hidden" id="store-options-${t.id}">
      <div class="activity-store-wrap arena-wrap"><div class="dd-loading">加载中…</div></div>
    </div>
  </div>`;
}

function bindStoreWidget(id) {
  const root = $(`store-${id}`);
  if (!root) return;
  storeViewport?.observe($('content'));
  root._manualStoreAccount = activeAccount;
  const open = () => {
    renderManualStore(id);
    void loadManualStore(id);
  };
  bindAccountPanel(root.querySelector('.store-toggle'), root.querySelector('.shop-body'),
    `manual:${id}`, { onOpen: open, onRestore: open });
}

function reloadStoreAfterStateSync(email) {
  const ui = accountUiState(email);
  if (!ui) return;
  ui.manualStore = null;
  ui.manualStoreLoad = null;
  if (email !== activeAccount) return;
  const root = $('store-store_buy');
  if (root?._manualStoreAccount === email && !root.querySelector('.shop-body').classList.contains('hidden')) {
    return loadManualStore('store_buy');
  }
}

// A game-data rebuild can finish after login, without changing the account or
// producing a task log. Both panels use the same locally computed shelf.
async function syncStoreDataVersion(email, version) {
  if (!version || email !== activeAccount) return;
  const ui = accountUiState(email), auto = $('auto-activity_store');
  if (!ui || ui.manualStoreLoad || ui.manualStorePurchase || auto?._activityStoreLoading || ui.storeSync) return;
  const stale = shelf => shelf?.dataVersion && shelf.dataVersion !== version;
  const refreshAuto = accountPanelExpanded('auto:activity_store') && stale(auto?._activityStoreState);
  const refreshManual = accountPanelExpanded('manual:store_buy') && stale(ui.manualStore);
  if (!refreshAuto && !refreshManual) return;
  if (Date.now() < ui.storeSyncRetryAt) return;
  ui.storeSync = true;
  try {
    const shelf = await api('/api/activity-store/options?account=' + encodeURIComponent(email));
    if (activeAccount !== email || accountUiState(email) !== ui || shelf.dataVersion !== version ||
        ui.manualStorePurchase || ui.manualStoreLoad || auto?._activityStoreLoading) return;
    setAccountOptionCache('activityStore', shelf, email);
    if (stale(NEXT_CLAIMS.activity_store)) NEXT_CLAIMS.activity_store = shelf;
    if (refreshAuto && stale(auto._activityStoreState)) renderActivityStoreProgress('activity_store', shelf);
    if (refreshManual && stale(ui.manualStore)) {
      ui.manualStore = shelf;
      renderManualStore('store_buy');
    }
  } catch (error) {
    ui.storeSyncRetryAt = Date.now() + 30000;
    logRequestFailure(email, '更新商店货架失败', error);
  } finally {
    ui.storeSync = false;
  }
}

function rememberManualStoreScroll(host, ui) {
  const shelf = host?.querySelector('.manual-store-goods');
  if (shelf) ui.manualStoreScroll = {key: shelf.dataset.shelf, top: shelf.scrollTop};
}

async function loadManualStore(id) {
  const email = activeAccount;
  const ui = accountUiState(email);
  if (!ui || ui.manualStoreLoad || ui.manualStorePurchase) return;
  const request = {};
  ui.manualStoreLoad = request;
  const getHost = () => {
    const root = $(`store-${id}`);
    return activeAccount === email && accountUiState(email) === ui && root?._manualStoreAccount === email
      ? root.querySelector('.activity-store-wrap') : null;
  };
  const host = getHost();
  if (!ui.manualStore && host) {
    rememberManualStoreScroll(host, ui);
    showOptionLoadFeedback(host, '加载中…');
  }
  try {
    const state = await api('/api/activity-store/options?account=' + encodeURIComponent(email));
    if (ui.manualStoreLoad !== request) return;
    ui.manualStore = state;
    if (getHost()) renderManualStore(id);
  } catch (error) {
    if (ui.manualStoreLoad !== request) return;
    const currentHost = getHost();
    if (currentHost) {
      rememberManualStoreScroll(currentHost, ui);
      showOptionLoadFeedback(currentHost, '加载失败', () => loadManualStore(id));
    }
    logTo(email, `加载商店货架失败：${error.message}`, 'err');
  } finally {
    if (ui.manualStoreLoad === request) ui.manualStoreLoad = null;
  }
}

function renderManualStore(id) {
  const root = $(`store-${id}`), email = activeAccount;
  const ui = accountUiState(email);
  const state = ui?.manualStore;
  if (root?._manualStoreAccount !== email || !state) return;
  const host = root.querySelector('.activity-store-wrap');
  const settingsKey = `ark_store_buy_cfg::${email}`;
  let saved;
  try { saved = JSON.parse(frontendStorageGet(settingsKey)); } catch { /* Use the default shelf. */ }
  const settings = { tab: saved?.tab, stores: { ...saved?.stores } };
  const saveSettings = () => frontendStorageSet(settingsKey, JSON.stringify(settings));
  const view = activityStoreView(state, settings.tab);
  const { shop, goods } = view;
  rememberManualStoreScroll(host, ui);
  if (!shop) {
    host.textContent = state.stores?.length ? '暂无开放的商店' : state.note || '暂无开放的商店';
    return;
  }
  const purchase = !!ui.manualStorePurchase;
  const itemsFor = store => {
    const shelf = settings.stores[store.id];
    return shelf?.startMs === (store.startMs ?? null) ? shelf.items : undefined;
  };
  const isChosen = (store, good) => itemsFor(store)?.[good.id]?.chosen === true;
  const countFor = (store, good) => {
    const count = itemsFor(store)?.[good.id]?.count;
    if (!Number.isSafeInteger(count) || count < 1) return good.limit > 0 ? good.limit : 1;
    return good.limit > 0 ? Math.min(count, good.limit) : count;
  };
  const saveItems = (targets, patch) => {
    const items = itemsFor(shop) || {};
    for (const good of targets) items[good.id] = { ...items[good.id], ...patch };
    settings.stores[shop.id] = { startMs: shop.startMs ?? null, items };
    saveSettings();
  };
  const shelfItems = view.shops.flatMap(shop => shop.goods.filter(good => good.limit !== 0).map(good => ({ shop, good })));
  const selectedItems = () => shelfItems.filter(({ shop, good }) => isChosen(shop, good));
  const shelfKey = JSON.stringify([shop.id, shop.startMs]);
  host.innerHTML = activityStoreHeadingHTML(view) + `<div class="activity-store-goods manual-store-goods"
    data-shelf="${filterEscape(shelfKey)}" role="region" aria-label="商品货架" tabindex="0">${goods.map(good => {
    const checked = isChosen(shop, good);
    const note = good.balance === null ? ' · 等待登录同步刷新'
      : good.buyable === 0 ? ' · 货币不足' : good.buyable < good.remaining ? ` · 可购 ${good.buyable} 次` : '';
    const { icon, name, stock, price } = activityStoreProductParts(good, shop, note);
    return `<div class="bt-opt guild-store-good${checked ? ' selected' : ''}" data-manual-good="${filterEscape(good.id)}">
      ${icon}
      <div class="guild-store-copy">
        <div class="manual-store-line"><span class="guild-store-name">${name}</span>${price}</div>
        <div class="manual-store-line">${stock}
          ${good.limit === 1 ? '' : `<div class="count-box">
            <button type="button" class="count-btn" data-d="-1" aria-label="减少${name}购买次数" ${purchase ? 'disabled' : ''}><svg aria-hidden="true"><use href="#ui-minus"></use></svg></button>
            <input type="number" inputmode="numeric" class="count-in" min="1" ${good.limit > 0 ? `max="${good.limit}"` : ''} step="1" value="${countFor(shop, good)}"
              aria-label="${name}购买次数" ${purchase ? 'disabled' : ''}>
            <button type="button" class="count-btn" data-d="1" aria-label="增加${name}购买次数" ${purchase ? 'disabled' : ''}><svg aria-hidden="true"><use href="#ui-plus"></use></svg></button>
          </div>`}
        </div>
      </div>
      <label class="manual-store-pick">
        <input type="checkbox" aria-label="选择${name}" ${checked ? 'checked' : ''} ${purchase ? 'disabled' : ''}>
        ${checkboxUIHTML()}
      </label>
    </div>`;
  }).join('')}</div>
  <div class="manual-store-footer">
    <div class="manual-store-summary" aria-live="polite"><b></b><div class="guild-store-balances" aria-label="预计花费 / 持有数量"></div></div>
    <button type="button" class="btn primary manual-store-buy">${purchase ? '购买中…' : '批量购买'}</button>
  </div>`;
  bindActivityStoreImages(host);
  const all = host.querySelector('.activity-store-all input');
  const rows = host.querySelectorAll('[data-manual-good]');
  const summary = host.querySelector('.manual-store-summary');
  const buyButton = host.querySelector('.manual-store-buy');
  const updateSummary = () => {
    syncActivityStoreAll(all, goods, good => isChosen(shop, good), purchase);
    const selection = selectedItems();
    const costs = new Map();
    for (const { shop, good } of selection) {
      if (good.remaining === 0 || good.waiting || good.error || !good.available || good.unsupported || good.balance == null) continue;
      const count = Math.min(countFor(shop, good), good.remaining ?? Number.MAX_SAFE_INTEGER);
      const cost = costs.get(good.currency) || { price: 0, balance: good.balance };
      cost.price += good.price * count;
      costs.set(good.currency, cost);
    }
    summary.querySelector('b').textContent = selection.length ? `已选 ${selection.length} 项` : '未选择商品';
    summary.querySelector('.guild-store-balances').innerHTML = [...costs].map(([currency, { price, balance }]) =>
      `<span class="${price > balance ? 'short' : ''}" title="预计花费 / 持有数量"><img src="${itemIcon(currency)}" alt="">
        <span class="activity-store-amount"><b>${fmtNum2(price)}</b><span>/ ${fmtNum2(balance)}</span></span></span>`).join('');
    buyButton.disabled = purchase || !selection.length;
  };
  updateSummary();
  if (ui.manualStoreScroll?.key === shelfKey) {
    host.querySelector('.manual-store-goods').scrollTop = ui.manualStoreScroll.top;
  }
  host.querySelectorAll('[data-event-store]').forEach(button => button.addEventListener('click', () => {
    settings.tab = button.dataset.eventStore;
    saveSettings();
    renderManualStore(id);
  }));
  all.addEventListener('change', () => {
    saveItems(goods, { chosen: all.checked });
    rows.forEach(row => {
      row.querySelector('input[type="checkbox"]').checked = all.checked;
      row.classList.toggle('selected', all.checked);
    });
    updateSummary();
  });
  rows.forEach((row, i) => {
    const good = goods[i];
    const input = row.querySelector('.count-in');
    const check = row.querySelector('input[type="checkbox"]');
    if (input) {
      const saveCount = count => {
        if (Number.isSafeInteger(count)) {
          const requested = Math.max(1, count);
          saveItems([good], { count: good.limit > 0 ? Math.min(requested, good.limit) : requested });
        }
        updateSummary();
      };
      input.addEventListener('input', () => saveCount(input.valueAsNumber));
      input.addEventListener('change', () => { input.value = countFor(shop, good); });
      row.querySelectorAll('.count-btn').forEach(button => button.addEventListener('click', () => {
        saveCount(countFor(shop, good) + Number(button.dataset.d));
        input.value = countFor(shop, good);
      }));
    }
    check.addEventListener('change', () => {
      saveItems([good], { chosen: check.checked });
      row.classList.toggle('selected', check.checked);
      updateSummary();
    });
    row.addEventListener('click', event => {
      if (!event.target.closest('.count-box, .manual-store-pick')) check.click();
    });
  });
  buyButton.addEventListener('click', () => {
    const picks = selectedItems().map(({ shop, good }) => ({
      storeId: shop.id, itemId: good.id, count: countFor(shop, good), startMs: shop.startMs ?? null,
    }));
    if (picks.length) void purchaseManualStoreGoods(id, ui, picks);
  });
}

async function purchaseManualStoreGoods(id, ui, picks) {
  const email = activeAccount;
  if (accountUiState(email) !== ui || ui.manualStorePurchase) return;
  ui.manualStorePurchase = true;
  ui.manualStoreLoad = null;
  renderManualStore(id);
  try {
    const result = await api('/api/activity-store/buy', { account: email, picks });
    if (accountUiState(email) !== ui) return;
    ui.manualStore = result.shelf;
    if (result.shelf) setAccountOptionCache('activityStore', result.shelf, email);
    if (result.status || result.nextClaims) applyStatus(email, result.status, result.nextClaims);
    if (activeAccount === email) renderActivityStoreProgress();
    const lines = [...(result.lines || []), result.detail];
    logResult({ ...result, name: '商店购买', lines }, '', email);
  } catch (error) {
    ui.manualStore = null;
    logRequestFailure(email, '商店购买失败', error);
  } finally {
    ui.manualStorePurchase = null;
    if (activeAccount === email && accountUiState(email) === ui) {
      if (ui.manualStore) renderManualStore(id);
      else void loadManualStore(id);
    }
  }
}
