"use strict";

// The cloud supplies text, numeric endpoints and image references. Geometry,
// styles and the set of permitted rich-text elements belong to this renderer.
(() => {
  const themes = { 5: ["#ffc861", "#ff9a3d"], 4: ["#c39bff", "#8a63ff"], 3: ["#7cc8ff", "#3f8dff"] };
  const tags = new Set(["span", "b", "strong", "em", "br", "div", "h3", "h4", "h5"]);
  const className = /^(?:scaling-[a-z-]+|status-highlight(?:--(?:buff|debuff|neutral))?|v|num)$/;
  let sequence = 0;

  function content(nodes, parent, depth = 0) {
    if (!Array.isArray(nodes) || depth > 24 || nodes.length > 2000) throw new Error("羁绊正文格式无效");
    for (const value of nodes) {
      if (typeof value === "string") { parent.append(document.createTextNode(value)); continue; }
      if (!value || !tags.has(value.tag) || !Array.isArray(value.classes) || value.classes.some(name => !className.test(name))) {
        throw new Error("羁绊正文格式无效");
      }
      const node = document.createElement(value.tag);
      node.classList.add(...value.classes);
      content(value.children, node, depth + 1);
      parent.append(node);
    }
  }

  function mount({ host, data, version, fetchResource = window.LucimaEncyclopediaData.fetchResource }) {
    host.innerHTML = window.LucimaBondTemplate;
    const card = host.querySelector(".encyclopedia-bond");
    const [primary, secondary] = themes[data.Star] || themes[3];
    card.dataset.star = themes[data.Star] ? String(data.Star) : "3";
    card.style.setProperty("--c", primary);
    card.style.setProperty("--c2", secondary);
    const find = selector => card.querySelector(selector);
    const text = (selector, value) => { find(selector).textContent = value; };
    const prefix = `bond${++sequence}-`;
    for (const node of card.querySelectorAll(".shards svg *")) {
      for (const attr of [...node.attributes]) {
        if (attr.name === "id") node.setAttribute("id", prefix + attr.value);
        else if (attr.value.includes("url(#")) node.setAttribute(attr.name, attr.value.replace(/url\(#/g, `url(#${prefix}`));
        else if (attr.value === "#ffc861") node.setAttribute(attr.name, primary);
      }
    }
    text(".name", data.NAME);
    text(".mark", data.ID);
    if (data.ID.length > 6) find(".mark").style.fontSize = "68px";
    let anchor = find(".name");
    for (const [key, label, value] of [["bond-aliases", "别名：", (data.Aliases || []).join("、")], ["bond-e7", "对应e7名称：", data.Name_e7]]) {
      if (!value) continue;
      const line = document.createElement("div");
      line.className = key;
      const title = document.createElement("span");
      title.className = `${key}__label`;
      title.textContent = label;
      line.append(title, document.createTextNode(value));
      anchor.after(line);
      anchor = line;
    }
    const stars = find(".stars"), star = stars.firstElementChild.cloneNode(true);
    stars.replaceChildren(...Array.from({ length: Math.max(0, Math.min(5, data.Star)) }, () => star.cloneNode(true)));
    const job = find(".meta > span:last-child");
    job.replaceChildren(Object.assign(document.createElement("img"), { alt: "" }), document.createTextNode(data.JobName));
    for (const [index, node] of [...card.querySelectorAll(".stat")].entries()) {
      const stat = data.Stats[index];
      node.querySelector("span").textContent = stat.label;
      node.querySelector("b:not(.max)").textContent = stat.base;
      node.querySelector("b.max").textContent = stat.max;
    }
    content(data.Skill, find(".box"));
    let effect = find(".box");
    if (data.Scaling?.length) {
      const section = document.createElement("section");
      section.className = "character-skill__scaling";
      content(data.Scaling, section);
      effect.after(section);
      effect = section;
    }
    const statuses = document.createElement("div");
    statuses.className = "character-skill__statuses";
    for (const state of data.Statuses || []) {
      const tone = ["buff", "debuff", "neutral"].includes(state.Tone) ? state.Tone : "neutral";
      const article = document.createElement("article");
      article.className = `character-status character-status--${tone}`;
      const icon = document.createElement("img");
      icon.className = "character-status__icon";
      icon.alt = state.Icon ? `${state.Name}图标` : "";
      if (!state.Icon) icon.classList.add("character-status__icon--empty");
      const body = document.createElement("div");
      body.className = "character-status__body";
      for (const [tag, kind, value] of [["h3", "name", state.Name], ["p", "description", state.Description]]) {
        const node = document.createElement(tag);
        node.className = `character-status__${kind}`;
        node.textContent = value.replace(/<br\s*\/?>/gi, "\n").replace(/\\n/g, "\n");
        body.append(node);
      }
      article.append(icon, body);
      statuses.append(article);
    }
    if (statuses.children.length) effect.after(statuses);
    text(".story", data.Story || "暂无资料");
    find(".story").classList.toggle("source-gap", !data.Story);
    text(".credit-field--developers .credit-value", "花崎桜雪、巧克力、以及所有 OpenRubi 的贡献者和捐赠者们");
    text(".credit-field--version .credit-value", `v${data.CardVersion || version}`);
    for (const [index, [name, url]] of [["NnTce6zvKY", "https://discord.com/invite/NnTce6zvKY"], ["1032070842", "https://qm.qq.com/q/YsvXane7Wq"]].entries()) {
      const value = card.querySelectorAll(".community-value")[index];
      const link = document.createElement("a");
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = name;
      value.append(link);
    }

    let disposed = false;
    const images = new Map(), objectUrls = new Set();
    const imageUrl = async url => {
      if (!/^\/api\/encyclopedia\/bonds\/objects\/[a-f0-9]{64}\.png$/.test(url)) throw new Error("羁绊图片引用无效");
      if (!images.has(url)) images.set(url, (async () => {
        const response = await fetchResource(url);
        const blob = await response.blob();
        if (disposed) return "";
        const local = URL.createObjectURL(blob);
        objectUrls.add(local);
        return local;
      })());
      return images.get(url);
    };
    const pending = [];
    const load = (node, url, svg = false) => {
      if (!url) { if (svg) node.remove(); else { node.removeAttribute("src"); node.style.visibility = "hidden"; } return; }
      pending.push((async () => {
        try {
          const local = await imageUrl(url);
          if (disposed || !local) return;
          if (svg) {
            const probe = new Image(); probe.src = local; await probe.decode();
            if (!disposed) node.setAttribute("href", local);
          } else { node.src = local; await node.decode(); }
        } catch (error) {
          if (svg) node.remove(); else { node.removeAttribute("src"); node.style.visibility = "hidden"; }
          if (!disposed) console.warn("羁绊图片加载失败：", error);
        }
      })());
    };
    for (const node of card.querySelectorAll(".shards image")) load(node, data.Portrait, true);
    load(job.querySelector("img"), data.JobIcon);
    card.querySelectorAll(".stat img").forEach((node, index) => load(node, data.Stats[index].icon));
    statuses.querySelectorAll(".character-status__icon").forEach((node, index) => load(node, data.Statuses[index].Icon));
    const ready = Promise.all([...pending, document.fonts?.ready]).then(() => {
      if (disposed) return;
      const name = find(".name");
      name.style.fontSize = "58px";
      for (let size = 58; size > 28 && name.scrollWidth > name.clientWidth; size--) name.style.fontSize = `${size - 1}px`;
    });
    return { card, ready, setStaticMode() {}, dispose() { disposed = true; objectUrls.forEach(url => URL.revokeObjectURL(url)); objectUrls.clear(); } };
  }
  window.LucimaBondCard = Object.freeze({ mount });
})();
