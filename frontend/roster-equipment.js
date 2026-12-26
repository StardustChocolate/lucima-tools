// 背包只筛选已同步的装备。与商店共用部位和属性表，不套用商店的等级、品质或初始词条限制。
function createRosterEquipmentFilters(root, showCards) {
  "use strict";

  const groups = { set: "套装", main: "主属性", sub: "副属性", more: "更多" };
  const extra = { grade: "品质", level: "等级", boost: "强化", lock: "锁定" };
  const grades = ["一般", "高级", "稀有", "史诗", "传说"];
  const boosts = ["+0", "+1~5", "+6~11", "+12~14", "+15"];
  const choices = { grade: [...grades].reverse(), level: [], boost: boosts, lock: ["已锁定", "未锁定"] };
  const sorts = {
    level: ["装备等级", "等级"], score: ["副属性评分", "评分"], enhance: ["强化等级", "强化"],
    grade: ["装备品质", "品质"], set: ["套装", "套装"], recent: ["获得顺序", "获得"],
  };
  const shortName = {
    AttackValue: "攻击", AttackRate: "攻击%", DefenceValue: "防御", DefenceRate: "防御%",
    HPValue: "生命", HPRate: "生命%", SpeedValue: "速度", CriticalRate: "暴击",
    CriticalDamageRate: "暴伤", EffectHitRate: "命中", ResistanceRate: "抵抗",
  };
  const sets = new Map(EQUIP_FILTER_SETS.map((set, i) => [set.id, { ...set, index: i }]));
  const defaults = () => ({
    slot: "", set: [], main: "", sub: [], min: {}, grade: [], level: [], boost: [], lock: [],
    score: 0, idle: false, sort: "level", asc: false, open: "",
  });
  const find = selector => root.querySelector(selector);
  let state, items = [];

  // 卡片已经将倍率换算成百分数。使用同样的显示值，确保临界值与用户看到的一致。
  function subValue(card, key) {
    const prop = card.subProps?.find(p => p.type === key);
    return prop ? parseInt(prop.text, 10) : -1;
  }

  function matches(card) {
    if ((state.slot && card.slot !== state.slot) || (state.idle && card.wearer)) return false;
    if (state.set.length && !state.set.includes(card.set)) return false;
    if (state.main && card.mainProp?.type !== state.main) return false;
    if (state.grade.length && !state.grade.includes(grades[card.classLV])) return false;
    if (state.level.length && !state.level.includes(String(card.level))) return false;
    if (state.boost.length) {
      const n = card.enhance;
      if (!state.boost.includes(boosts[n === 0 ? 0 : n <= 5 ? 1 : n <= 11 ? 2 : n <= 14 ? 3 : 4])) return false;
    }
    if (state.lock.length && card.locked !== (state.lock[0] === "已锁定")) return false;
    if (state.score && !(card.auxScore >= state.score)) return false;
    return state.sub.every(key => subValue(card, key) >= (state.min[key] || 0));
  }

  function sortedCards() {
    const cards = items.filter(matches);
    const { sort, asc } = state;
    const direction = asc ? 1 : -1;
    if (sort === "recent") {
      // 客户端按实例 ID 排序。没有可比较的 ObjectId 时保留快照顺序。
      if (cards.every(card => /^[0-9a-f]{24}$/i.test(card.id))) {
        cards.sort((a, b) => direction * a.id.localeCompare(b.id));
      } else if (!asc) cards.reverse();
      return cards;
    }
    const keys = {
      level: c => c.level ?? 0, score: c => c.auxScore, grade: c => c.classLV,
      enhance: c => c.enhance, set: c => sets.get(c.set)?.index ?? -1,
    };
    const key = keys[sort] || (c => subValue(c, sort));
    return cards.sort((a, b) => direction * (key(a) - key(b))
      || keys.level(b) - keys.level(a) || b.classLV - a.classLV
      || b.enhance - a.enhance || b.auxScore - a.auxScore);
  }

  function updateResults() {
    const cards = sortedCards();
    const output = find("output");
    output.innerHTML = cards.length === items.length ? `${items.length} 件`
      : `<b>${cards.length}</b><span>/</span>${items.length}`;
    output.setAttribute("aria-label", `共 ${items.length} 件，当前显示 ${cards.length} 件`);
    find(".eqf-none").hidden = cards.length > 0;
    showCards(cards, state.sub);
  }

  function allowed(group, key) {
    const bySlot = group === "main" ? EQUIP_FILTER_MAIN_STATS_BY_SLOT : EQUIP_FILTER_SUB_STATS_BY_SLOT;
    return !state.slot || bySlot[state.slot].includes(key);
  }

  function remove(group, key) {
    if (group === "score") state.score = 0;
    else if (group === "main") state.main = "";
    else state[group] = state[group].filter(value => value !== key);
    if (group === "sub") delete state.min[key];
  }

  function pick(group, key) {
    if (group === "slot") {
      state.slot = state.slot === key ? "" : key;
      const dropped = [];
      if (state.main && !allowed("main", state.main)) {
        dropped.push(state.main);
        state.main = "";
      }
      for (const sub of state.sub) {
        if (allowed("sub", sub)) continue;
        dropped.push(sub);
        remove("sub", sub);
      }
      if (dropped.length) return dropped.map(k => shortName[k]).join("、") + " 不适用于该部位，已移除";
    } else if (group === "main") {
      state.main = state.main === key ? "" : key;
      if (state.sub.includes(state.main)) remove("sub", state.main);
      state.open = "";
    } else if (!key) {
      state[group] = [];
      if (group === "sub") state.min = {};
    } else if (state[group].includes(key)) {
      remove(group, key);
    } else if (group === "lock") {
      state.lock = [key];
    } else if (group !== "sub" || (key !== state.main && state.sub.length < EQUIP_FILTER_MAX_SUBS)) {
      state[group] = [...state[group], key];
    }
    return "";
  }

  const shapes = {
    all: '<g fill="currentColor" stroke="none"><rect x="3" y="3" width="8" height="8" rx="2"/><rect x="13" y="3" width="8" height="8" rx="2"/><rect x="3" y="13" width="8" height="8" rx="2"/><rect x="13" y="13" width="8" height="8" rx="2"/></g>',
    reset: '<path d="M3.5 10a8.5 8.5 0 1 1 2.3 8.1M3.5 4.5V10H9"/>',
    controls: '<path d="M4 7h4m4 0h8M4 17h9m4 0h3"/><circle cx="10" cy="7" r="2.3"/><circle cx="15" cy="17" r="2.3"/>',
    none: '<path d="M3 4h18l-7 8v7l-4 2v-9L3 4Z M17 15l5 5m0-5-5 5"/>',
  };
  const icon = name => `<svg aria-hidden="true" viewBox="0 0 24 24">${shapes[name] || `<use href="#ui-${name}"></use>`}</svg>`;
  const mask = path => `<span class="eqf-mask" aria-hidden="true" style="--icon:url('/assets/${path}')"></span>`;
  const setIcon = set => `<img alt="" src="/assets/sets/${set.icon}.png">`;
  const statIcon = key => mask("stats/" + filterStat(key).icon);
  const button = (action, label, html, cls, pressed, attrs = "") =>
    `<button type="button" class="${cls}" data-action="${action}" aria-label="${label}"${
      pressed == null ? "" : ` aria-pressed="${pressed}"`} ${attrs}>${html}</button>`;

  function renderSort() {
    const entries = [...Object.entries(sorts), ...state.sub.map(key => [key, ["副 · " + shortName[key], shortName[key]]])];
    const options = entries.map(([val, [label]]) => ({ val, label }));
    const direction = state.asc ? "升序，点击降序" : "降序，点击升序";
    find(".eqf-sort").innerHTML = dropdownHTML("eqf-order", options, state.sort)
      + button("dir", direction, icon("arrow-left"), "eqf-dir" + (state.asc ? " asc" : ""), null, `title="${direction}"`);
    const order = find(".eqf-order");
    function labelOrder() {
      const [, [full, short]] = entries.find(([key]) => key === state.sort);
      order.querySelector(".dd-btn").setAttribute("aria-label", "排序依据，当前为" + full);
      order.querySelector(".dd-cur").innerHTML = `<span class="eqf-full">${full}</span><span class="eqf-short">${short}</span>`;
    }
    labelOrder();
    bindDropdown(order, value => {
      state.sort = value;
      labelOrder();
      updateResults();
    });
  }

  function slotRow() {
    const all = button("pick:slot:", "全部部位", icon("all"), "eqf-slot", !state.slot, 'title="全部部位"');
    return all + EQUIP_FILTER_SLOTS.map(slot => button("pick:slot:" + slot.id, slot.label,
      mask("slots/" + slot.icon), "eqf-slot", state.slot === slot.id, `title="${slot.label}"`)).join("");
  }

  function setOptions() {
    const all = button("pick:set:", "全部套装", icon("all") + "<span>全部</span>", "eqf-set", !state.set.length);
    const cells = EQUIP_FILTER_SETS.map(set => button("pick:set:" + set.id, set.label + "套装",
      setIcon(set) + `<span>${set.label}</span>`, "eqf-set", state.set.includes(set.id))).join("");
    return `<div class="eqf-sets" role="group" aria-label="套装，可多选">${all}${cells}</div>`;
  }

  function count(group) {
    if (group === "more") return Object.keys(extra).reduce((n, key) => n + state[key].length, Number(!!state.score));
    return group === "main" ? Number(!!state.main) : state[group].length;
  }

  function groupButtons() {
    return Object.entries(groups).map(([key, label]) => {
      const n = count(key);
      const title = (key === "more" ? icon("controls") : "") + label + (n ? `<em>${n}</em>` : "")
        + (key === "more" ? "" : icon("chevron-down"));
      return button("panel:" + key, label, title, "eqf-key", null,
        `aria-expanded="${state.open === key}" aria-controls="equipmentFilterPanel"`);
    }).join("");
  }

  function numberBox(key, label, value, unit = "") {
    const step = (delta, name) => button(`step:${key}:${delta}`, name + label, icon(delta > 0 ? "plus" : "minus"),
      "count-btn", null, (delta < 0 ? !value : value >= (unit ? 999 : 9999)) ? "disabled" : "");
    return `<div class="count-box">${step(-1, "减少")}
      <input class="count-in" type="text" inputmode="numeric" maxlength="${unit ? 3 : 4}" placeholder="0"
        data-number="${key}" aria-label="${label}" value="${value || ""}">
      ${unit ? `<span class="count-unit">${unit}</span>` : ""}${step(1, "增加")}</div>`;
  }

  function thresholds() {
    if (!state.sub.length) return "";
    return `<div class="eqf-limits">${state.sub.map(key => {
      const { label, unit } = filterStat(key);
      return `<div class="eqf-limit">${statIcon(key)}${shortName[key]}<span class="eqf-ge">≥</span>
        ${numberBox(key, label + "下限", state.min[key], unit)}
        ${button("drop:sub:" + key, "移除" + label, icon("x"), "eqf-drop")}</div>`;
    }).join("")}</div>`;
  }

  function panelTitle(title, hint = "") {
    return `<div class="eqf-heading"><strong>${title}</strong>${hint}
      ${button("panel:", "收起选项", icon("chevron-up"), "eqf-fold")}</div>`;
  }

  function statOptions(group) {
    const main = group === "main";
    const all = button(`pick:${group}:`, "全部" + groups[group], "全部", "eqf-stat", !count(group));
    const cells = EQUIP_FILTER_STATS.map(({ id, label }) => {
      const selected = main ? state.main === id : state.sub.includes(id);
      const reason = !allowed(group, id) ? "此部位不适用"
        : !main && state.main === id ? "已选作主属性"
        : !main && !selected && state.sub.length >= EQUIP_FILTER_MAX_SUBS ? "最多选择四项" : "";
      const tip = reason || (main && state.sub.includes(id) ? "选为主属性后将移除副属性中的" + label : label);
      return button(`pick:${group}:${id}`, groups[group] + " · " + label, statIcon(id) + shortName[id],
        "eqf-stat", selected, `title="${tip}" ${reason ? "disabled" : ""}`);
    }).join("");
    const hint = main ? "单选" : `${state.sub.length} / ${EQUIP_FILTER_MAX_SUBS} · 同时满足`;
    return panelTitle(groups[group], hint) + `<div class="eqf-stats">${all}${cells}</div>` + (main ? "" : thresholds());
  }

  function choicesHTML(group) {
    // 已选等级的最后一件被移除时，保留该选项供用户取消，避免放宽现有筛选。
    const values = group === "level"
      ? [...new Set([...choices.level, ...state.level])].sort((a, b) => b - a) : choices[group];
    return ["", ...values].map(value => button(`pick:${group}:${value}`,
      extra[group] + " · " + (value || "全部"), value || "全部", "eqf-choice",
      value ? state[group].includes(value) : !state[group].length)).join("");
  }

  function moreOptions() {
    const row = (label, html, group) => `<div class="eqf-row"><span>${label}</span>
      <div class="eqf-choices" data-group="${group}">${html}</div></div>`;
    return panelTitle("更多条件") + Object.keys(extra).map(key => row(extra[key], choicesHTML(key), key)).join("")
      + row("副属分", '<span class="eqf-ge">≥</span>' + numberBox("score", "副属分下限", state.score), "score");
  }

  function tags() {
    const list = [];
    const tag = (group, key, text, image = "") => list.push(button(`drop:${group}:${key}`, "移除" + text,
      image + text + icon("x"), "eqf-tag"));
    if (state.open !== "set") {
      for (const key of state.set) {
        const set = sets.get(key);
        list.push(button("drop:set:" + key, "移除" + set.label + "套装", setIcon(set) + icon("x"),
          "eqf-tag eqf-set-tag", null, `title="${set.label}套装"`));
      }
    }
    if (state.main && state.open !== "main") tag("main", state.main, "主 · " + shortName[state.main], statIcon(state.main));
    if (state.open !== "sub") {
      for (const key of state.sub) {
        const name = shortName[key];
        const text = state.min[key] ? `${name.replace("%", "")} ≥ ${state.min[key]}${filterStat(key).unit}` : name;
        tag("sub", key, text, statIcon(key));
      }
    }
    for (const group of Object.keys(extra)) {
      for (const value of state[group]) tag(group, value, group === "level" ? value + "级" : value);
    }
    if (state.score) tag("score", "", "副属分 ≥ " + state.score);
    return list.join("");
  }

  function renderPanel(note = "") {
    const { open } = state;
    find(".eqf-keys").innerHTML = groupButtons();
    find(".eqf-panel").innerHTML = !open ? "" : open === "set" ? setOptions() : open === "more" ? moreOptions() : statOptions(open);
    find(".eqf-tags").innerHTML = tags();
    find(".eqf-note").textContent = note;
  }

  function renderControls() {
    root.innerHTML = `<div class="eqf-top">
        <output aria-live="polite"></output>
        ${button("idle", "只看未穿戴", '<span aria-hidden="true"></span>未穿戴', "eqf-idle", state.idle)}
        <div class="eqf-sort"></div>
        ${button("reset", "重置筛选", icon("reset"), "eqf-reset", null, 'title="重置筛选"')}
      </div>
      <div class="eqf-slots" role="group" aria-label="部位">${slotRow()}</div>
      <div class="eqf-keys"></div>
      <div id="equipmentFilterPanel" class="eqf-panel"></div>
      <div class="eqf-tags"></div>
      <div class="eqf-note" role="status"></div>
      <div class="eqf-none" hidden>${icon("none")}没有符合条件的装备
        ${button("reset", "清空条件", "清空条件", "eqf-retry")}</div>`;
    renderSort();
    renderPanel();
  }

  // 数字输入和增量同步均不替换正在编辑的输入框，保留光标和手机数字键盘。
  function updateNumber(input) {
    const key = input.dataset.number;
    const digits = input.value.replace(/\D/g, "").slice(0, input.maxLength);
    if (input.value !== digits) input.value = digits;
    const n = Number(digits);
    input.parentElement.firstElementChild.disabled = !n;
    input.parentElement.lastElementChild.disabled = n >= 10 ** input.maxLength - 1;
    if (key === "score") {
      state.score = n;
      find(".eqf-keys").innerHTML = groupButtons();
      find(".eqf-tags").innerHTML = tags();
    } else state.min[key] = n;
    updateResults();
  }

  root.addEventListener("input", event => {
    if (event.target.matches("[data-number]")) updateNumber(event.target);
  });
  root.addEventListener("keydown", event => {
    if (event.key === "Enter" && event.target.matches("[data-number]")) event.target.blur();
    if (event.key !== "Escape") return;
    const menu = find(".eqf-order.open .dd-btn");
    if (menu) menu.click();
    else if (state.open) find(`[data-action="panel:${state.open}"]`).click();
  });
  root.addEventListener("click", event => {
    const button = event.target.closest("button[data-action]");
    if (!button || button.disabled) return;
    let focus = button.dataset.action;
    const [op, group, key] = focus.split(":");
    const previousSubs = state.sub;
    let note = "";
    if (op === "step") {
      const input = button.parentElement.querySelector("input");
      input.value = String(Number(input.value) + Number(key));
      updateNumber(input);
      return;
    }
    if (op === "panel") {
      if (!group) focus = "panel:" + state.open;
      state.open = state.open === group ? "" : group;
    } else if (op === "pick") {
      note = pick(group, key);
      if (group === "slot") find(".eqf-slots").innerHTML = slotRow();
      if (group === "main") focus = "panel:main";
    } else if (op === "drop") {
      remove(group, key);
      focus = "panel:" + (groups[group] ? group : "more");
    } else if (op === "idle") {
      state.idle = !state.idle;
      button.setAttribute("aria-pressed", String(state.idle));
    } else if (op === "dir") {
      state.asc = !state.asc;
    } else if (op === "reset") {
      Object.assign(state, defaults());
      renderControls();
    }
    if (op === "dir" || (op !== "reset" && state.sub !== previousSubs)) {
      if (!sorts[state.sort] && !state.sub.includes(state.sort)) state.sort = "score";
      renderSort();
    }
    if (op === "pick" || op === "drop" || op === "panel") renderPanel(note);
    if (op !== "panel") updateResults();
    if (event.detail === 0) find(`[data-action="${focus}"]`)?.focus({ preventScroll: true });
  });

  function update(byId, uiState) {
    items = [...byId.values()];
    uiState.equipmentFilters ||= defaults();
    const changed = state !== uiState.equipmentFilters;
    state = uiState.equipmentFilters;
    choices.level = [...new Set(items.map(card => card.level).filter(Number.isSafeInteger))].map(String);
    root.hidden = false;
    if (changed) renderControls();
    else if (state.open === "more") find('[data-group="level"]').innerHTML = choicesHTML("level");
    updateResults();
  }

  function clear() {
    state = null;
    items = [];
    root.hidden = true;
    root.replaceChildren();
    showCards([], []);
  }
  return { update, clear };
}
