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
    if (saved && Object.hasOwn(saved, "tiersByLevel")) return selected(SALE_TIERS, saved.tiersByLevel?.[i]);
    return Array.isArray(saved?.level) && saved.level.includes(i) ? selected(SALE_TIERS, saved.tier) : [];
  });
  return {tiersByLevel, enhance: selected(SALE_ENHANCE, saved?.enhance), reserveChips: saved?.reserveChips === true};
}

function saleSwitchHTML(checked) {
  return `<label class="quick-ticket-toggle target-score-toggle">
    <input type="checkbox" role="switch" class="auto-equipment-sale" ${checked ? "checked" : ""}>
    <span class="target-score-switch" aria-hidden="true"></span><span>使用装备自动分解</span>
  </label>`;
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
    logTo(email, `装备分解结算失败：${error.message}`, "err");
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
  const email = activeAccount;
  const rule = saleRule(email);
  if (saleEditorAccount !== email || saleEditorLevel == null) {
    saleEditorAccount = email;
    saleEditorLevel = Math.max(0, rule.tiersByLevel.findIndex(tiers => tiers.length));
  }
  const current = () => revision === saleViewRevision && email === activeAccount && !$("equipmentSalePage").classList.contains("hidden");
  const submit = $("saleSubmit");
  submit.disabled = true;
  $("saleBack").onclick = showToolboxHome;
  renderSaleRules(rule);
  const saveRule = () => {
    frontendStorageSet("ark_equipment_sale::" + email, JSON.stringify(rule));
    enterEquipmentSale();
  };
  const reserve = $("saleReserveChips");
  reserve.checked = rule.reserveChips;
  reserve.disabled = !email;
  reserve.onchange = () => {
    if (!current()) return;
    rule.reserveChips = reserve.checked;
    saveRule();
  };
  $("saleRules").onclick = event => {
    const button = event.target.closest("[data-sale-key]");
    if (!button || !current()) return;
    const key = button.dataset.saleKey;
    const id = Number(button.dataset.index);
    if (key === "level") {
      saleEditorLevel = id;
      renderSaleRules(rule);
    } else {
      const selected = key === "tier" ? rule.tiersByLevel[saleEditorLevel] : rule.enhance;
      if (selected.includes(id)) selected.splice(selected.indexOf(id), 1);
      else selected.push(id);
      saveRule();
    }
    $("saleRules").querySelector(`[data-sale-key="${key}"][data-index="${id}"]`)?.focus({preventScroll:true});
  };
  if (!email || !rule.enhance.length || !rule.tiersByLevel.some(tiers => tiers.length)) {
    $("saleSummary").textContent = email ? saleSummaryText(0, "金币 × 0，强化粉末 × 0") : "请先登录账号";
    return;
  }
  $("saleSummary").textContent = "正在筛选装备…";
  api("/api/equipment-sale/preview", {account: email, rule}).then(({items, confirmation}) => {
    if (!current()) return;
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
        logTo(email, error.message, "err");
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

window.addEventListener("lucima:account-change", () => {
  if (!$("equipmentSalePage")?.classList.contains("hidden")) enterEquipmentSale();
});
