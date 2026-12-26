// 独立的装备展示组件。传入 parse_equipment 的结果，宿主只负责宽度和交互。
(() => {
  "use strict";

  const icons = {
    AttackValue: "Attack", AttackRate: "Attack", 攻击力: "Attack",
    DefenceValue: "Defense", DefenceRate: "Defense", 防御力: "Defense",
    HPValue: "Health", HPRate: "Health", 生命值: "Health",
    CriticalRate: "Critical", 暴击率: "Critical",
    CriticalDamageRate: "CriticalDamage", 暴击伤害: "CriticalDamage",
    SpeedValue: "Speed", 速度: "Speed",
    EffectHitRate: "EffectHit", 效果命中: "EffectHit",
    ResistanceRate: "Resistance", 效果抵抗: "Resistance",
  };
  const flags = { buy: "已购买", skip: "已跳过", current: "当前", candidate: "候选" };
  const entities = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const escape = value => String(value ?? "").replace(/[&<>"']/g, ch => entities[ch]);

  function stat(prop, className) {
    const icon = icons[prop?.type] || icons[prop?.label];
    const glyph = typeof icon === "string" ? ` data-stat="${icon}"` : "";
    const value = escape(prop?.text ?? "—");
    const description = `${escape(prop?.label || "属性")} ${value}`;
    return `<div class="${className}"${glyph} data-prop="${escape(prop?.type)}" title="${description}" aria-label="${description}"><strong>${value}</strong></div>`;
  }

  function lockMark(locked) {
    if (typeof locked !== "boolean") return "";
    const label = locked ? "已锁定" : "未锁定";
    const paths = locked
      ? `<path d="M7 10V7a5 5 0 0 1 10 0v3" stroke="currentColor" stroke-width="2.55"/>
         <path fill-rule="evenodd" fill="currentColor" d="M6 8.5h12a3 3 0 0 1 3 3V19a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3v-7.5a3 3 0 0 1 3-3ZM11 16.1v1.65a1 1 0 0 0 2 0V16.1a2 2 0 1 0-2 0Z"/>`
      : `<g stroke="currentColor" stroke-width="2.15" stroke-linecap="round">
           <path d="M7 10.6V7a5 5 0 0 1 9.85-1.25M12 14.6v2.1"/>
           <rect x="4" y="10.2" width="16" height="10.8" rx="2.55"/>
         </g>`;
    return `<span class="eq-lock${locked ? " is-locked" : ""}" role="img" aria-label="${label}" title="${label}">
      <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">${paths}</svg></span>`;
  }

  function subPropsHTML(card, emptyText = "暂无副属性") {
    return (card?.subProps || []).slice(0, 4).map(prop => stat(prop, "eq-sub")).join("")
      || `<span class="eq-empty">${escape(emptyText)}</span>`;
  }

  // 同一件装备重掷副属性时，保留卡片、图片和主属性节点。
  globalThis.updateEquipCardStats = function updateEquipCardStats(element, card, emptyText) {
    element.querySelector(".eq-subs").innerHTML = subPropsHTML(card, emptyText);
    const score = element.querySelector(".eq-score");
    const value = card?.auxScore ?? "—";
    score.querySelector("strong").textContent = value;
    score.title = `副属性评分 ${value}`;
    score.setAttribute("aria-label", score.title);
  };

  globalThis.equipCardHTML = function equipCardHTML(card, flag = "", emptyText) {
    const tier = Math.max(0, Math.min(4, Math.trunc(card.classLV) || 0));
    const enhance = Math.round(card.enhance);
    const name = escape(card.name || card.staticID || "未知装备");
    const set = card.setCN ? `${escape(card.setCN)}套装` : "";
    const info = [name, escape(card.tierName), set].filter(Boolean).join(" · ");
    const wearer = card.wearer;
    const owner = wearer ? `穿戴者 · ${escape(wearer.name || "未知团员")}` : "";
    const portrait = wearer?.avatar
      ? `<img class="eq-wearer" src="${escape(wearer.avatar)}" alt="${owner}" title="${owner}" loading="lazy" decoding="async">`
      : wearer ? `<span class="eq-wearer" title="${owner}" aria-label="${owner}">${escape((wearer.name || "?")[0])}</span>` : "";
    const state = typeof flags[flag] === "string" ? `<span class="eq-flag ${flag}">${flags[flag]}</span>` : "";
    const score = escape(card.auxScore ?? "—");

    return `<div class="eq-card-shell">
      <div class="eq-card" data-tier="${tier}" role="group" aria-label="${info}" title="${info}">
        <div class="eq-icon-frame">
          <img class="eq-img${card.img ? "" : " eq-img-placeholder"}" src="${escape(card.img || "/assets/ui/equipment.png")}" alt="${name}" loading="lazy" decoding="async">
          ${card.level != null ? `<span class="eq-level" aria-label="等级 ${escape(card.level)}">${escape(card.level)}</span>` : ""}
          ${enhance > 0 ? `<span class="eq-enhance${enhance === 15 ? " is-max" : ""}" aria-label="强化 +${enhance}">+<span>${enhance}</span></span>` : ""}
          ${card.setIcon ? `<img class="eq-set-mark" src="${escape(card.setIcon)}" title="${set}" alt="${set}" loading="lazy" decoding="async">` : ""}
          ${portrait}${state}
        </div>
        <div class="eq-kind">${escape(card.slotCN || "装备")}</div>
        ${stat(card.mainProp, "eq-main")}
        <div class="eq-subs">${subPropsHTML(card, emptyText)}</div>
        <div class="eq-score" title="副属性评分 ${score}" aria-label="副属性评分 ${score}"><strong>${score}</strong></div>
        ${lockMark(card.locked)}
      </div>
    </div>`;
  };
})();
