const SALE_LEVELS = ["1–28", "29–42", "43–57", "58–71", "72–84", "85", "86+"];
const SALE_TIERS = ["一般", "高级", "稀有", "史诗", "传说"];
const SALE_ENHANCE = ["+0", "+1–9", "+10–12", "+13–15"];

function saleRule(email) {
  const raw = frontendStorageGet("ark_equipment_sale::" + email);
  if (raw == null) {
    const allTiers = [0, 1, 2, 3, 4];
    return {
      tiersByLevel: [[...allTiers], [...allTiers], [...allTiers], [...allTiers], [], [0, 1, 2, 3], []],
      enhance: [0], reserveChips: true,
    };
  }
  let saved;
  try { saved = JSON.parse(raw); } catch { /* Invalid saved rules select nothing. */ }
  const selected = (labels, values) => labels.map((_, i) => i).filter(i => Array.isArray(values) && values.includes(i));
  const tiersByLevel = SALE_LEVELS.map((_, i) => {
    if (saved && Object.prototype.hasOwnProperty.call(saved, "tiersByLevel")) return selected(SALE_TIERS, saved.tiersByLevel?.[i]);
    return Array.isArray(saved?.level) && saved.level.includes(i) ? selected(SALE_TIERS, saved.tier) : [];
  });
  return {tiersByLevel, enhance: selected(SALE_ENHANCE, saved?.enhance), reserveChips: saved?.reserveChips === true};
}

const activeSaleBatches = new Map();

async function startSaleBatch(email) {
  const {batchId} = await api("/api/equipment-sale/batch/start", {account: email, rule: saleRule(email)});
  if (!batchId) throw new Error("创建装备分解批次失败");
  activeSaleBatches.set(batchId, email);
  return batchId;
}

async function finishSaleBatch(email, batchId) {
  try {
    await api("/api/equipment-sale/batch/finish", {account: email, batchId});
    activeSaleBatches.delete(batchId);
  } catch (error) {
    logRequestFailure(email, "装备分解结算失败", error);
  }
}

window.addEventListener("pagehide", () => {
  for (const [batchId, account] of activeSaleBatches) {
    fetch("/api/equipment-sale/batch/finish", {method: "POST", keepalive: true,
      headers: {"Content-Type": "application/json"}, body: JSON.stringify({account, batchId})}).catch(() => {});
  }
});

let saleViewRevision = 0;
let saleEditorAccount;
let saleEditorLevel;
let saleKind = "equipment";
const inventorySalesInFlight = new Set();

function renderSaleRules(rule) {
  const tiers = rule.tiersByLevel[saleEditorLevel];
  const dot = i => `<i class="sale-dot" data-tier="${i}" aria-hidden="true"></i>`;
  const column = (title, buttons) => `<fieldset><legend>${title}</legend><div>${buttons.join("")}</div></fieldset>`;
  const button = (key, i, pressed, content, label) => `<button type="button" class="encyclopedia-filter-option${pressed ? " active" : ""}"
    data-sale-key="${key}" data-index="${i}" aria-pressed="${pressed}" aria-label="${label}" title="${label}">${content}</button>`;
  $("saleRules").innerHTML = column("装备等级", SALE_LEVELS.map((name, i) => {
    const selected = rule.tiersByLevel[i];
    const label = name + "级 · " + (selected.map(t => SALE_TIERS[t]).join("、") || "未配置");
    return button("level", i, saleEditorLevel === i,
      `<span>${name}</span><span class="sale-dots">${selected.map(dot).join("")}</span>`, label);
  })) + column("稀有度", SALE_TIERS.map((name, i) => button("tier", i, tiers.includes(i),
    `${dot(i)}${name}`, SALE_LEVELS[saleEditorLevel] + "级 · " + name)))
    + column("强化等级", SALE_ENHANCE.map((name, i) => button("enhance", i, rule.enhance.includes(i), name, name)));
}

function enterEquipmentSale() {
  const revision = ++saleViewRevision;
  $("inventorySaleSpecialPicker").close();
  const email = activeAccount;
  const current = () => revision === saleViewRevision && email === activeAccount && !$("equipmentSalePage").classList.contains("hidden");
  $("saleBack").onclick = showToolboxHome;
  for (const button of $("saleTabs").querySelectorAll("[data-sale-kind]")) {
    const selected = button.dataset.saleKind === saleKind;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
    button.onclick = () => {
      if (!current() || saleKind === button.dataset.saleKind) return;
      saleKind = button.dataset.saleKind;
      enterEquipmentSale();
    };
  }
  $("saleEquipmentPanel").classList.toggle("hidden", saleKind !== "equipment");
  $("saleInventoryPanel").classList.toggle("hidden", saleKind === "equipment");
  if (saleKind !== "equipment") {
    renderInventorySale(email, saleKind, current);
    return;
  }
  const rule = saleRule(email);
  if (saleEditorAccount !== email || saleEditorLevel == null) {
    saleEditorAccount = email;
    saleEditorLevel = Math.max(0, rule.tiersByLevel.findIndex(tiers => tiers.length));
  }
  const submit = $("saleSubmit");
  submit.disabled = true;
  renderSaleRules(rule);
  const saveRule = () => {
    frontendStorageSet("ark_equipment_sale::" + email, JSON.stringify(rule));
    enterEquipmentSale();
  };
  const reserve = $("saleReserveChips");
  $("saleReserveChipsHint").textContent = "按材料保管室等级预留每周炼制所需的 70 级 +0 装备";
  reserve.checked = rule.reserveChips;
  reserve.disabled = !email;
  reserve.onchange = () => {
    if (!current()) return;
    rule.reserveChips = reserve.checked;
    saveRule();
  };
  $("saleRules").onclick = async event => {
    const button = event.target.closest("[data-sale-key]");
    if (!button || !current()) return;
    const key = button.dataset.saleKey;
    const id = Number(button.dataset.index);
    if (key === "level") {
      saleEditorLevel = id;
      renderSaleRules(rule);
    } else {
      const selected = key === "tier" ? rule.tiersByLevel[saleEditorLevel] : rule.enhance;
      if (selected.includes(id)) {
        selected.splice(selected.indexOf(id), 1);
      } else {
        const level = saleEditorLevel;
        if (key === "tier" && SALE_TIERS[id] === "传说" && parseInt(SALE_LEVELS[level], 10) >= 85) {
          const range = level === SALE_LEVELS.indexOf("85") ? "85 级" : "86 级及以上";
          const accepted = await openConfirmDialog({
            title: "将传说装备加入分解规则？",
            message: `符合强化等级条件的 ${range}传说装备将纳入批量分解。开启自动分解的任务也会按此规则处理掉落装备。`,
            confirmLabel: "确认勾选", icon: "ui-triangle-alert", tone: "warning", returnFocus: button,
          });
          if (!accepted || !current() || saleEditorLevel !== level) return;
        }
        selected.push(id);
      }
      saveRule();
    }
    $("saleRules").querySelector(`[data-sale-key="${key}"][data-index="${id}"]`)?.focus({preventScroll:true});
  };
  if (!email || !rule.enhance.length || !rule.tiersByLevel.some(tiers => tiers.length)) {
    $("saleSummary").textContent = email ? saleSummaryText(0, "金币 × 0，强化粉末 × 0") : "请先登录账号";
    return;
  }
  $("saleSummary").textContent = "正在筛选装备…";
  api("/api/equipment-sale/preview", {account: email, rule}).then(({items, confirmation, chipReserve, chipReserveLevel}) => {
    if (!current()) return;
    if (chipReserve) {
      const level = Number.isInteger(chipReserveLevel) ? `（${chipReserveLevel}级建筑）` : "";
      $("saleReserveChipsHint").textContent =
        `保留 70 级 +0 装备：稀有 ${chipReserve[2]} 件、史诗 ${chipReserve[3]} 件${level}`;
    }
    const gold = items.reduce((n, item) => n + item.gold, 0).toLocaleString();
    const powders = items.reduce((n, item) => n + item.count, 0).toLocaleString();
    const returns = `金币 × ${gold}，强化粉末 × ${powders}`;
    $("saleSummary").textContent = saleSummaryText(items.length, returns);
    submit.disabled = !items.length;
    submit.onclick = async () => {
      if (!current() || submit.disabled) return;
      submit.disabled = true;
      try {
        const accepted = await openConfirmDialog({title:"确认批量分解", confirmLabel:"确认分解",
          message:`将分解这 ${items.length} 件装备，预计获得${returns}。分解后无法恢复。`});
        if (!accepted || !current()) return;
        const result = await api("/api/equipment-sale/sell", {account: email, rule, confirmation});
        logTo(email, result.detail, "ok");
        if (current()) showMessageToast(result.detail);
      } catch (error) {
        logTo(email, filterEscape(error.message), "err");
        if (current()) showMessageToast(error.message, "err");
      } finally {
        if (current()) enterEquipmentSale();
      }
    };
  }).catch(error => { if (current()) $("saleSummary").textContent = error.message; });
}

function saleSummaryText(count, rewards) {
  return `已筛选 ${count} 件装备 · 预计获得${rewards}`;
}

const SPECIAL_ARTIFACTS_VERSION = 2;
const INVENTORY_SPECIAL_ARTIFACTS = [
  {id: "A0022", name: "初次的悸动"},
  {id: "A0019", name: "催促的回眸"},
];

function inventorySaleRule(email, kind) {
  let saved;
  try { saved = JSON.parse(frontendStorageGet(`ark_inventory_sale::${kind}::${email}`)); }
  catch { saved = {stars: []}; }
  const stars = [3, 4].filter(star => saved == null || (Array.isArray(saved.stars) && saved.stars.includes(star)));
  if (kind === "role") return {stars, smartKeepSSS: saved?.smartKeepSSS !== false};
  const selected = Array.isArray(saved?.protectedArtifacts) ? saved.protectedArtifacts : ["A0022"];
  const protectedArtifacts = INVENTORY_SPECIAL_ARTIFACTS
    .filter(({id}) => selected.includes(id))
    .map(option => option.id);
  return {stars, smartKeepMax: saved?.smartKeepMax !== false, protectedArtifacts};
}

function renderInventorySale(email, kind, current) {
  const role = kind === "role";
  const name = role ? "团员" : "羁绊";
  const unit = role ? "名" : "张";
  const action = role ? "传送" : "分解";
  const key = `ark_inventory_sale::${kind}::${email}`;
  const rule = inventorySaleRule(email, kind);
  const rules = $("inventorySaleRules");
  const smartKeep = $("inventorySaleSmartKeep");
  const smartKey = role ? "smartKeepSSS" : "smartKeepMax";
  const specialButton = $("inventorySaleSpecialButton");
  const specialPicker = $("inventorySaleSpecialPicker");
  const specialChoices = $("inventorySaleSpecialChoices");
  const submit = $("inventorySaleSubmit");
  const summary = $("inventorySaleSummary");
  const retry = $("inventorySaleRetry");
  $("inventorySaleStarLabel").textContent = role ? "初始星级" : "星级";
  $("inventorySaleStars").innerHTML = [3, 4, 5].map(star => encyclopediaFilterButtonHTML(
    {id: String(star), label: star === 5 ? `5星${name}始终保留` : `${star}星`}, "star", rule.stars.includes(star), "sale"
  )).join("");
  $("inventorySaleSmartLabel").textContent = role ? "智能保留 SSS" : "智能保留满破";
  smartKeep.checked = rule[smartKey];
  smartKeep.disabled = !email;
  $("inventorySaleSpecialRow").classList.toggle("hidden", role);
  specialButton.disabled = !email;
  const bondIdentity = ({id, name}) =>
    `<img src="/assets/gacha/artifacts/${encodeURIComponent(id)}.webp" alt=""><span>${filterEscape(name)}</span>`;
  const renderSpecialSummary = () => {
    const selected = INVENTORY_SPECIAL_ARTIFACTS.filter(option => rule.protectedArtifacts.includes(option.id));
    $("inventorySaleSpecials").innerHTML = selected.map(option =>
      `<span class="sale-special-chip">${bondIdentity(option)}</span>`).join("") || "未选择";
  };
  if (!role) renderSpecialSummary();
  $("inventorySaleProtection").textContent = role
    ? "保留已锁定、已收藏、已培养、编队或派遣中、穿戴装备或羁绊的团员。"
    : "保留已锁定、已穿戴、已强化或已突破的羁绊。";
  rules.querySelectorAll("[data-sale-filter]").forEach(button => {
    button.disabled = !email || button.dataset.value === "5";
  });

  async function confirmSale(preview, estimate, valid) {
    if (!valid() || submit.disabled) return;
    submit.disabled = true;
    const accepted = await openConfirmDialog({
      title: `确认${action} ${preview.count} ${unit}${name}？`, confirmLabel: `确认${action}`, returnFocus: submit,
      message: `${estimate}。${action}后无法恢复。`,
      details: preview.groups.map(group => ({
        label: group.name, value: `持有 ${group.owned} · 保留 ${group.kept} · ${action} ${group.count}`,
      })),
    });
    if (!valid()) return;
    if (!accepted) {
      submit.disabled = false;
      submit.focus({preventScroll: true});
      return;
    }
    inventorySalesInFlight.add(key);
    summary.textContent = `正在${action}${name}…`;
    try {
      const result = await api("/api/inventory-sale/sell", {account: email, kind, rule, confirmation: preview.confirmation});
      logTo(email, result.detail, "ok");
      if (current()) showMessageToast(result.detail);
    } catch (error) {
      logTo(email, filterEscape(error.message), "err");
      if (current()) showMessageToast(error.message, "err");
    } finally {
      inventorySalesInFlight.delete(key);
      if (ACCOUNTS[email]) {
        void refreshAccountStatus(email);
        if (role && ACCOUNTS[email].roster) void loadRoster(email, true);
      }
      if (activeAccount === email && saleKind === kind && !$("equipmentSalePage").classList.contains("hidden")) enterEquipmentSale();
    }
  }

  let previewRevision = 0;
  const refreshPreview = async () => {
    const revision = ++previewRevision;
    const valid = () => current() && revision === previewRevision;
    submit.disabled = true;
    submit.onclick = null;
    submit.textContent = `批量${action}`;
    retry.classList.add("hidden");
    const smartHint = role ? "按已有潜能，预留一名团员升至 SSS 所需的同名副本。"
      : "按已有突破次数折算，预留一张羁绊满破所需的同名卡。";
    $("inventorySaleSmartHint").textContent = rule[smartKey] ? smartHint : `同名${name}至少保留一${unit}。`;
    if (!email) { summary.textContent = "请先登录账号"; return; }
    if (inventorySalesInFlight.has(key)) { summary.textContent = `正在${action}${name}…`; return; }
    if (!rule.stars.length) { summary.textContent = `请选择要${action}的${name}星级`; return; }
    summary.textContent = `正在筛选${name}…`;
    try {
      const preview = await api("/api/inventory-sale/preview", {account: email, kind, rule});
      if (!valid()) return;
      const count = preview.count;
      const returns = preview.rewards.map(item => `${item.name} × ${item.count.toLocaleString()}`).join("，");
      const estimate = returns ? `预计获得${returns}` : "收益以实际结算为准";
      summary.textContent = count ? `已筛选 ${count} ${unit}${name} · ${estimate}` : `没有符合规则的${name}`;
      if (!count) return;
      submit.textContent = `${action} ${count} ${unit}${name}`;
      submit.disabled = false;
      submit.onclick = () => confirmSale(preview, estimate, valid);
    } catch (error) {
      if (!valid()) return;
      summary.textContent = error.message;
      retry.classList.remove("hidden");
    }
  };
  const save = () => {
    const settings = role ? rule : {...rule, protectedArtifactsVersion: SPECIAL_ARTIFACTS_VERSION};
    frontendStorageSet(key, JSON.stringify(settings));
    refreshPreview();
  };
  rules.onclick = event => {
    const button = event.target.closest("[data-sale-filter]");
    if (!button || button.disabled || !current() || !email) return;
    const value = Number(button.dataset.value);
    const index = rule.stars.indexOf(value);
    if (index < 0) rule.stars.push(value);
    else rule.stars.splice(index, 1);
    button.classList.toggle("active", index < 0);
    button.setAttribute("aria-pressed", String(index < 0));
    save();
  };
  smartKeep.onchange = () => {
    if (!current() || !email) return;
    rule[smartKey] = smartKeep.checked;
    save();
  };
  specialButton.onclick = () => {
    if (role || !current() || !email || specialPicker.open) return;
    specialChoices.innerHTML = INVENTORY_SPECIAL_ARTIFACTS.map(option =>
      `<label class="gacha-mystic-choice sale-special-choice">
        <input type="checkbox" value="${option.id}" ${rule.protectedArtifacts.includes(option.id) ? "checked" : ""}>
        ${bondIdentity(option)}<span class="combination-mark" aria-hidden="true">✓</span>
      </label>`).join("");
    specialPicker.showModal();
  };
  const confirmSpecialSelection = () => {
    if (!specialPicker.open) return;
    specialPicker.close();
    if (role || !current() || !email) return;
    const selected = Array.from(specialChoices.querySelectorAll("input:checked"), input => input.value);
    if (selected.length === rule.protectedArtifacts.length && selected.every(id => rule.protectedArtifacts.includes(id))) return;
    rule.protectedArtifacts = selected;
    renderSpecialSummary();
    save();
  };
  $("inventorySaleSpecialConfirm").onclick = confirmSpecialSelection;
  const isBackdrop = event => {
    if (event.target !== specialPicker) return false;
    const rect = specialPicker.getBoundingClientRect();
    return event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom;
  };
  let backdropPress = false;
  specialPicker.onpointerdown = event => { backdropPress = isBackdrop(event); };
  specialPicker.onclick = event => {
    if (backdropPress && isBackdrop(event)) confirmSpecialSelection();
    backdropPress = false;
  };
  retry.onclick = refreshPreview;
  refreshPreview();
}

window.addEventListener("lucima:account-change", () => {
  if (document.body.classList.contains("confirm-dialog-open") && $("saleInventoryPanel")?.contains(confirmDialogReturnFocus)) {
    closeConfirmDialog(false);
  }
  const page = $("equipmentSalePage");
  if (page && !page.classList.contains("hidden")) enterEquipmentSale();
});

window.addEventListener("lucima:section-change", () => $("inventorySaleSpecialPicker").close());
