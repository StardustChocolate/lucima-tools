// LucimaTools 前端逻辑
const $ = (id) => document.getElementById(id);

// Shared visual mark for semantic multi-select checkboxes. The native input
// remains in the DOM for keyboard/accessibility semantics while this inline
// SVG supplies the themed check indicator.
const checkboxUIHTML = () => `
  <span class="check-box" aria-hidden="true">
    <svg viewBox="0 0 24 24" focusable="false"><path d="M4 12 10 18 20 6"></path></svg>
  </span>`;
// 这些接口不绑定单个账号（全局或自带 account），api() 不自动注入 activeAccount
const _GLOBAL_PATHS = new Set(["/api/config", "/api/preferences", "/api/logs", "/api/logs/save", "/api/equipment-filter/export", "/api/diagnostics/runtime", "/api/tasks", "/api/accounts", "/api/login", "/api/login/saved", "/api/accounts/logout", "/api/accounts/delete", "/api/accounts/restore", "/api/update/status", "/api/update/check", "/api/update/ignore", "/api/update/install", "/api/update/channel"]);
_GLOBAL_PATHS.add("/api/encyclopedia/resources");
_GLOBAL_PATHS.add("/api/encyclopedia/save-image");
_GLOBAL_PATHS.add("/api/resources/status");
_GLOBAL_PATHS.add("/api/resources/check");
_GLOBAL_PATHS.add("/api/diagnostics/shop");
const _CONNECTION_BLOCKED_PATHS = new Set([
  "/api/tasks/auto", "/api/tasks/run", "/api/shop/reset", "/api/shop/buy", "/api/shop/release",
  "/api/star-source/query", "/api/star-source/refresh", "/api/star-source/buy",
  "/api/customized-equip/action", "/api/store/options", "/api/store/buy", "/api/activity-store/buy",
  "/api/equipment-sale/sell", "/api/inventory-sale/sell", "/api/sweep/options", "/api/sweep/run", "/api/activity/supports", "/api/activity/run",
  "/api/activity/progress/run", "/api/activity/rewards/claim", "/api/main-story/run",
  "/api/activity/urgent/clear", "/api/support/favorite", "/api/support/unfavorite",
  "/api/support/friends", "/api/support/search",
  "/api/arena/options", "/api/arena/config", "/api/dev/call",
  "/api/abyss/options", "/api/abyss/config", "/api/abyss/run", "/api/abyss/cancel", "/api/abyss/rewards",
  "/api/guild/overview", "/api/guild/action", "/api/guild/quests/query", "/api/guild/quests/start",
]);

// Request pacing is deliberately owned by repeated-task loops. Keeping this
// state in the UI lets login, one-off actions, and developer-console calls
// stay immediate while each batch waits only between its own iterations.
const REQUEST_DELAY_DEFAULTS = Object.freeze({ enabled: true, ms: 300, jitter: 20 });
let requestDelayRuntime = { ...REQUEST_DELAY_DEFAULTS };

function waitRequestDelayBetweenIterations(iteration, shouldStop = null) {
  if (Number(iteration) <= 1) return Promise.resolve();
  const cfg = requestDelayRuntime || REQUEST_DELAY_DEFAULTS;
  if (cfg.enabled === false) return Promise.resolve();
  const ms = Math.max(0, Math.min(60000, Number(cfg.ms) || 0));
  const jitter = Math.max(0, Math.min(100, Number(cfg.jitter) || 0)) / 100;
  if (!ms) return Promise.resolve();
  const target = ms * (1 - jitter + Math.random() * jitter * 2);
  if (typeof shouldStop === "function" && shouldStop()) return Promise.resolve();
  return new Promise((resolve) => {
    let settled = false;
    let timer = null;
    let poll = null;
    const finish = () => {
      if (settled) return;
      settled = true;
      if (timer != null) window.clearTimeout(timer);
      if (poll != null) window.clearInterval(poll);
      resolve();
    };
    timer = window.setTimeout(finish, Math.round(target));
    if (typeof shouldStop === "function") {
      poll = window.setInterval(() => {
        if (shouldStop()) finish();
      }, 100);
    }
  });
}

const api = async (path, body, { signal } = {}) => {
  const [apiPath, queryString = ""] = String(path || "").split("?", 2);
  const queryAccount = new URLSearchParams(queryString).get("account");
  const requestAccount = body?.account || queryAccount || (typeof activeAccount !== "undefined" ? activeAccount : null);
  const localAccount = requestAccount && typeof ACCOUNTS !== "undefined" ? ACCOUNTS[requestAccount] : null;
  if (_CONNECTION_BLOCKED_PATHS.has(apiPath) && localAccount?.connection?.connected === false) {
    applyConnectionState(requestAccount, localAccount.connection, { notify: true });
    throw new Error(connectionBlockedMessage(localAccount.connection));
  }
  // POST：向 body 注入 account（未显式给且非全局接口时）
  if (body && typeof body === "object" && !("account" in body) && activeAccount && !_GLOBAL_PATHS.has(apiPath)) {
    body = { ...body, account: activeAccount };
  }
  // GET：非全局接口带上 ?account=
  let url = path;
  if (!body && activeAccount && !_GLOBAL_PATHS.has(apiPath) && !queryAccount) {
    url += (path.includes("?") ? "&" : "?") + "account=" + encodeURIComponent(activeAccount);
  }
  const opt = body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : {};
  const res = await fetch(url, { ...opt, signal });
  const data = await res.json().catch(() => ({}));
  if (signal?.aborted) throw new DOMException("请求已取消", "AbortError");
  const responseAccount = data?.account || requestAccount;
  if (data?.connection && responseAccount && (!localAccount || ACCOUNTS[responseAccount] === localAccount)
      && typeof applyConnectionState === "function") {
    // The first duplicate-login response is logged and reflected in the
    // status pill. A task click after that is what shows the one-time toast.
    applyConnectionState(responseAccount, data.connection, { notify: false });
  }
  if (localAccount && ACCOUNTS[responseAccount] === localAccount
      && typeof applyResourceGauges === "function") {
    applyResourceGauges(responseAccount, data.resourceGauges || data.status);
  }
  // Every account response can advertise a new inventory version, including
  // the background poll when a task batch has not produced a log yet.
  if (localAccount && ACCOUNTS[responseAccount] === localAccount
      && apiPath !== "/api/roster" && apiPath !== "/api/inventory") {
    observeInventoryVersion(responseAccount, data);
  }
  if (!res.ok) throw Object.assign(new Error(data.detail || `HTTP ${res.status}`), {
    httpStatus: res.status, networkError: data.networkError === true,
  });
  if (data.guild && localAccount && ACCOUNTS[responseAccount] === localAccount
      && typeof applyGuildSnapshot === "function") {
    applyGuildSnapshot(responseAccount, data.guild);
  }
  return data;
};

function requestFailure(summary, error) {
  return summary + (error.networkError ? "，" : "：") + error.message;
}

function logRequestFailure(email, summary, error) {
  logTo(email, filterEscape(requestFailure(summary, error)), "err");
}

const LEGACY_FRONTEND_SETTINGS_PREFIX = "ark_";
let FRONTEND_SETTINGS = readLegacyFrontendSettings();
let frontendSettingsSaveTimer = null;
let frontendSettingsSavePending = false;
let frontendSettingsSaveInFlight = false;
let frontendSettingsDirty = false;

function readLegacyFrontendSettings() {
  const output = {};
  try {
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index);
      if (!key || !key.startsWith(LEGACY_FRONTEND_SETTINGS_PREFIX) || key === "ark_dev_pass") continue;
      const value = localStorage.getItem(key);
      if (value != null) output[key] = value;
    }
    localStorage.removeItem("ark_dev_pass");
  } catch { /* localStorage 不可用时由后端设置或默认值接管 */ }
  return output;
}

function frontendStorageGet(key) {
  const value = FRONTEND_SETTINGS[key];
  return typeof value === "string" ? value : null;
}

function frontendStorageSet(key, value) {
  const next = String(value);
  if (FRONTEND_SETTINGS[key] === next) return;
  FRONTEND_SETTINGS[key] = next;
  frontendSettingsDirty = true;
  scheduleFrontendSettingsSave();
}

function frontendStorageRemove(key) {
  if (!Object.prototype.hasOwnProperty.call(FRONTEND_SETTINGS, key)) return;
  delete FRONTEND_SETTINGS[key];
  frontendSettingsDirty = true;
  scheduleFrontendSettingsSave();
}

function scheduleFrontendSettingsSave(delay = 350) {
  frontendSettingsSavePending = true;
  if (frontendSettingsSaveTimer) clearTimeout(frontendSettingsSaveTimer);
  frontendSettingsSaveTimer = setTimeout(() => {
    frontendSettingsSaveTimer = null;
    flushFrontendSettings();
  }, delay);
}

async function flushFrontendSettings() {
  if (frontendSettingsSaveInFlight || !frontendSettingsSavePending) return;
  frontendSettingsSavePending = false;
  frontendSettingsSaveInFlight = true;
  try {
    await api("/api/preferences", { settings: { ...FRONTEND_SETTINGS } });
    frontendSettingsDirty = frontendSettingsSavePending;
  } catch (error) {
    frontendSettingsSavePending = true;
    console.warn("保存前端设置失败：", error);
    if (!frontendSettingsSaveTimer) {
      frontendSettingsSaveTimer = setTimeout(() => {
        frontendSettingsSaveTimer = null;
        flushFrontendSettings();
      }, 1500);
    }
  } finally {
    frontendSettingsSaveInFlight = false;
    if (frontendSettingsSavePending && !frontendSettingsSaveTimer) scheduleFrontendSettingsSave();
  }
}

async function loadFrontendSettings() {
  const legacy = { ...FRONTEND_SETTINGS };
  let remote = {};
  try {
    const result = await api("/api/preferences");
    if (result.settings && typeof result.settings === "object" && !Array.isArray(result.settings)) {
      remote = Object.fromEntries(
        Object.entries(result.settings).filter(([, value]) => typeof value === "string"),
      );
    }
  } catch (error) {
    console.warn("读取前端设置失败：", error);
  }

  const merged = { ...legacy, ...remote };
  const needsMigration = Object.keys(legacy).some((key) => !Object.prototype.hasOwnProperty.call(remote, key));
  FRONTEND_SETTINGS = merged;
  if (needsMigration || (!Object.keys(remote).length && Object.keys(legacy).length)) {
    frontendSettingsDirty = true;
    frontendSettingsSavePending = true;
    await flushFrontendSettings();
  }
  reloadEquipmentFilterSchemesFromSettings();
}

window.addEventListener("pagehide", () => {
  if (!frontendSettingsDirty) return;
  try {
    fetch("/api/preferences", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings: { ...FRONTEND_SETTINGS } }),
      keepalive: true,
    });
  } catch { /* 关闭窗口时尽力保存 */ }
});

// ---------- 主题引擎 ----------
const THEME_LS = "ark_theme";
const PRESETS = [
  { name: "cyber", accent: "#00e5ff", accent2: "#7c5cff" },
  { name: "aurora", accent: "#2ee6a0", accent2: "#00b8d4" },
  { name: "sakura", accent: "#ff7fac", accent2: "#a06bff" },
  { name: "ember", accent: "#ff7a45", accent2: "#ffb454" },
  { name: "ocean", accent: "#4aa8ff", accent2: "#6b5cff" },
  { name: "violet", accent: "#a06bff", accent2: "#ff6bd6" },
];
function hexToRgb(hex) {
  const h = hex.replace("#", "");
  const n = parseInt(h.length === 3 ? h.split("").map((c) => c + c).join("") : h, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
// 默认主题：sakura（樱粉）
const DEFAULT_THEME = { accent: "#ff7fac", accent2: "#a06bff", mode: "dark" };
function getTheme() {
  try {
    const v = JSON.parse(frontendStorageGet(THEME_LS)) || {};
    return {
      accent: v.accent || DEFAULT_THEME.accent,
      accent2: v.accent2 || DEFAULT_THEME.accent2,
      mode: v.mode || DEFAULT_THEME.mode,
    };
  } catch { return { ...DEFAULT_THEME }; }
}
function applyTheme(t) {
  const root = document.documentElement;
  root.style.setProperty("--accent", t.accent);
  root.style.setProperty("--accent-2", t.accent2);
  root.style.setProperty("--accent-rgb", hexToRgb(t.accent).join(", "));
  root.style.setProperty("--accent2-rgb", hexToRgb(t.accent2).join(", "));
  root.setAttribute("data-theme", t.mode);
  frontendStorageSet(THEME_LS, JSON.stringify(t));
  syncThemeUI(t);
}
function setTheme(patch) { applyTheme({ ...getTheme(), ...patch }); }
function toggleMode() { setTheme({ mode: getTheme().mode === "dark" ? "light" : "dark" }); }
// 把当前主题反映到设置面板控件 + 登录页明暗按钮
function syncThemeUI(t) {
  const nextModeLabel = t.mode === "dark" ? "切换到亮色" : "切换到深色";
  const themeIconHref = t.mode === "dark" ? "#nav-sun" : "#nav-moon";
  document.querySelectorAll("[data-theme-icon-use]").forEach((icon) => icon.setAttribute("href", themeIconHref));
  const mini = $("loginThemeBtn");
  if (mini) {
    mini.title = nextModeLabel;
    mini.setAttribute("aria-label", nextModeLabel);
  }
  const sideToggle = $("themeToggle");
  if (sideToggle) sideToggle.title = nextModeLabel;
  const ap = $("accentPick"); if (ap) ap.value = t.accent;
  const ap2 = $("accent2Pick"); if (ap2) ap2.value = t.accent2;
  document.querySelectorAll("#modeSeg button").forEach((b) => b.classList.toggle("active", b.dataset.mode === t.mode));
  document.querySelectorAll("#swatchRow .swatch").forEach((s) =>
    s.classList.toggle("active", s.dataset.accent === t.accent && s.dataset.accent2 === t.accent2)
  );
}
function renderSwatches() {
  const row = $("swatchRow"); if (!row) return;
  row.innerHTML = PRESETS.map(
    (p) => `<div class="swatch" data-accent="${p.accent}" data-accent2="${p.accent2}"
      style="background:linear-gradient(135deg, ${p.accent}, ${p.accent2})" title="${p.name}"></div>`
  ).join("");
  row.querySelectorAll(".swatch").forEach((s) =>
    s.addEventListener("click", () => setTheme({ accent: s.dataset.accent, accent2: s.dataset.accent2 }))
  );
}

// ---------- 板块导航 ----------
const SECTION_TITLES = { info: "基本信息", auto: "自动任务", manual: "主动任务", guild: "佣兵团", toolbox: "工具箱", logs: "运行日志", settings: "系统设置", about: "关于我们" };
let currentSection = "info";
let logUnread = 0;
function showSection(id) {
  const leavingToolbox = currentSection === "toolbox" && id !== "toolbox";
  currentSection = id;
  if ((id === "toolbox" || leavingToolbox) && typeof showToolboxHome === "function") showToolboxHome();
  if (id !== "toolbox" && typeof stopBackgroundTestPolling === "function") stopBackgroundTestPolling();
  document.querySelectorAll(".section").forEach((s) => s.classList.toggle("active", s.id === `section-${id}`));
  document.querySelectorAll("#sideNav .nav-item").forEach((n) => n.classList.toggle("active", n.dataset.section === id));
  $("crumb").textContent = SECTION_TITLES[id] || "";
  if (id === "info") renderResourceGauges();
  if (id === "logs") {
    logUnread = 0;
    updateLogBadge();
    setBottomLogExpanded(false);
    $("log").scrollTop = $("log").scrollHeight;
  }
  window.dispatchEvent(new CustomEvent("lucima:section-change", { detail: { section: id } }));
  // 移动端选完自动收起侧栏 + 隐藏遮罩
  if (window.innerWidth <= 820) {
    $("sidebar").classList.add("collapsed");
    $("sidebarBackdrop").classList.remove("show");
  }
}
function updateLogBadge() {
  const value = logUnread > 99 ? "99+" : String(logUnread);
  [$("logBadge"), $("bottomLogBadge")].forEach((badge) => {
    if (!badge) return;
    if (logUnread > 0) {
      badge.textContent = value;
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  });
}

// ---------- 日志（每账号独立缓冲） ----------
// 每个账号的日志存 ACCOUNTS[email].logHtml；只有"当前查看账号"的日志渲染进 #log。
// 后台账号的任务日志累加到各自缓冲 + 切换器上显示未读小红点。
// ts = 该条日志的产生时刻(epoch ms)，缺省用当前时刻。
// 后端巡检日志带自己的 ts（见 accounts.push_log）：窗口隐藏/冻结期间轮询停摆，
// 恢复后积压记录会一次性拉回，用渲染时刻打戳会让它们全变成"刚刚"。
// 非当天的记录补上"MM-DD"，否则挂机过夜后看不出是昨天的。
function _logLine(msg, cls, ts) {
  const d = ts ? new Date(ts) : new Date();
  const hms = d.toLocaleTimeString("zh-CN", { hour12: false });
  const sameDay = d.toDateString() === new Date().toDateString();
  const p = (n) => String(n).padStart(2, "0");
  const stamp = sameDay ? hms : `${p(d.getMonth() + 1)}-${p(d.getDate())} ${hms}`;
  return `<span class="l-time">[${stamp}]</span> <span class="l-${cls}">${msg}</span>\n`;
}

// 状态尾行在两个日志视图中原地更新，不进入历史、导出或未读计数。
function renderTaskStatus(view, task) {
  let line = view.querySelector(".log-task");
  if (!task?.name) {
    line?.remove();
    return;
  }
  const follow = view.scrollHeight - view.scrollTop - view.clientHeight < 4;
  if (!line) {
    line = $("logTaskTemplate").content.firstElementChild.cloneNode(true);
    view.append(line);
  }
  const title = [task.name, task.stage, task.step].filter(Boolean).join(" · ");
  const seconds = Math.floor(task.elapsedMs / 1000) || 0;
  const elapsed = seconds < 60 ? seconds + "s" : Math.floor(seconds / 60) + "m " + (seconds % 60) + "s";
  const meta = elapsed + (task.waiting ? " · " + task.waiting + " 项等待" : "");
  const label = line.querySelector(".log-task-label");
  const info = line.querySelector(".log-task-meta");
  if (label.textContent !== title) {
    label.textContent = title;
    line.title = title;
  }
  if (info.textContent !== meta) info.textContent = meta;
  if (follow) view.scrollTop = view.scrollHeight;
}

function renderLogViews(html) {
  for (const view of [$("log"), $("bottomLog")]) {
    if (!view) continue;
    view.innerHTML = html || "";
    renderTaskStatus(view, taskLog.current(activeAcc()));
    view.scrollTop = view.scrollHeight;
  }
}

function isBottomLogExpanded() {
  return !!$("bottomLogDock")?.classList.contains("expanded");
}

// 写日志到指定账号（默认当前账号）。email 无对应账号时退化为直接写 DOM（登录前）。
function logTo(email, msg, cls = "info", ts = null) {
  const a = ACCOUNTS[email];
  const line = _logLine(msg, cls, ts);
  if (a) {
    a.logHtml = (a.logHtml || "") + line;
    if (email === activeAccount) {
      for (const view of [$("log"), $("bottomLog")]) {
        if (!view) continue;
        const follow = !view.clientHeight || view.scrollHeight - view.scrollTop - view.clientHeight < 4;
        const tail = view.querySelector(".log-task");
        if (tail) tail.insertAdjacentHTML("beforebegin", line);
        else view.insertAdjacentHTML("beforeend", line);
        if (follow) view.scrollTop = view.scrollHeight;
      }
      if (currentSection !== "logs" && !isBottomLogExpanded()) { logUnread++; updateLogBadge(); }
    } else {
      a.logUnread = (a.logUnread || 0) + 1;
      updateAccountSwitcherUnread(email);
    }
  } else if (!activeAcc()) {
    renderLogViews(($("log")?.innerHTML || "") + line);
  }
}
function log(msg, cls = "info") { logTo(activeAccount, msg, cls); }

const BOTTOM_LOG_LS = "ark_bottom_log_enabled";
const BOTTOM_LOG_HEIGHT_LS = "ark_bottom_log_height";
let bottomLogHeight = null;

function bottomLogHeightLimits() {
  const main = document.querySelector(".main");
  const total = main?.clientHeight || window.innerHeight || 640;
  const topbarHeight = main?.querySelector(".topbar")?.offsetHeight || 0;
  const min = Math.min(140, Math.max(108, total - topbarHeight - 100));
  const reservedContent = Math.max(100, Math.min(180, total * .24));
  const max = Math.max(min, total - topbarHeight - reservedContent);
  return { min: Math.round(min), max: Math.round(max) };
}

function defaultBottomLogHeight() {
  const total = window.innerHeight || 640;
  return window.innerWidth <= 820 ? Math.min(240, total * .3) : Math.min(300, total * .38);
}

function setBottomLogHeight(height, persist = false) {
  const dock = $("bottomLogDock");
  if (!dock) return;
  const limits = bottomLogHeightLimits();
  const value = Math.round(Math.max(limits.min, Math.min(limits.max, Number(height) || defaultBottomLogHeight())));
  bottomLogHeight = value;
  dock.style.setProperty("--bottom-log-height", `${value}px`);
  const resizer = $("bottomLogResizer");
  resizer?.setAttribute("aria-valuemin", String(limits.min));
  resizer?.setAttribute("aria-valuemax", String(limits.max));
  resizer?.setAttribute("aria-valuenow", String(value));
  if (persist) {
    frontendStorageSet(BOTTOM_LOG_HEIGHT_LS, String(value));
  }
}

function setBottomLogExpanded(expanded) {
  const dock = $("bottomLogDock");
  const main = document.querySelector(".main");
  const enabled = $("bottomLogEnabled")?.checked;
  if (!dock) return;
  const open = !!expanded && !!enabled;
  dock.classList.toggle("expanded", open);
  main?.classList.toggle("bottom-log-expanded", open);
  $("bottomLogExpand")?.setAttribute("aria-expanded", String(open));
  if (open) {
    setBottomLogHeight(bottomLogHeight ?? defaultBottomLogHeight());
    logUnread = 0;
    updateLogBadge();
    const html = activeAcc()?.logHtml ?? $("log")?.innerHTML ?? "";
    renderLogViews(html);
  }
}

function setBottomLogEnabled(enabled, persist = true) {
  const checkbox = $("bottomLogEnabled");
  const dock = $("bottomLogDock");
  const main = document.querySelector(".main");
  if (checkbox) checkbox.checked = !!enabled;
  dock?.classList.toggle("hidden", !enabled);
  main?.classList.toggle("bottom-log-enabled", !!enabled);
  if (!enabled) setBottomLogExpanded(false);
  if (persist) {
    frontendStorageSet(BOTTOM_LOG_LS, enabled ? "1" : "0");
  }
}

function initBottomLogDock() {
  let enabled = false;
  enabled = frontendStorageGet(BOTTOM_LOG_LS) === "1";
  const savedHeight = Number(frontendStorageGet(BOTTOM_LOG_HEIGHT_LS));
  bottomLogHeight = Number.isFinite(savedHeight) && savedHeight > 0 ? savedHeight : defaultBottomLogHeight();
  setBottomLogHeight(bottomLogHeight);
  setBottomLogEnabled(enabled, false);
  $("bottomLogEnabled")?.addEventListener("change", (event) => setBottomLogEnabled(event.target.checked));
  $("bottomLogExpand")?.addEventListener("click", () => setBottomLogExpanded(true));
  $("bottomLogCollapse")?.addEventListener("click", () => setBottomLogExpanded(false));

  const resizer = $("bottomLogResizer");
  const dock = $("bottomLogDock");
  let drag = null;
  const finishDrag = (pointerId) => {
    if (!drag || (pointerId != null && drag.pointerId !== pointerId)) return;
    drag = null;
    dock?.classList.remove("resizing");
    setBottomLogHeight(bottomLogHeight, true);
  };
  resizer?.addEventListener("pointerdown", (event) => {
    if (!isBottomLogExpanded()) return;
    drag = {
      pointerId: event.pointerId,
      startY: event.clientY,
      startHeight: dock.getBoundingClientRect().height,
    };
    dock.classList.add("resizing");
    resizer.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  resizer?.addEventListener("pointermove", (event) => {
    if (!drag || drag.pointerId !== event.pointerId) return;
    setBottomLogHeight(drag.startHeight + drag.startY - event.clientY);
    event.preventDefault();
  });
  resizer?.addEventListener("pointerup", (event) => finishDrag(event.pointerId));
  resizer?.addEventListener("pointercancel", (event) => finishDrag(event.pointerId));
  resizer?.addEventListener("lostpointercapture", (event) => finishDrag(event.pointerId));
  resizer?.addEventListener("keydown", (event) => {
    const limits = bottomLogHeightLimits();
    let next = bottomLogHeight;
    if (event.key === "ArrowUp") next += 20;
    else if (event.key === "ArrowDown") next -= 20;
    else if (event.key === "Home") next = limits.min;
    else if (event.key === "End") next = limits.max;
    else return;
    event.preventDefault();
    setBottomLogHeight(next, true);
  });
  window.addEventListener("resize", () => setBottomLogHeight(bottomLogHeight));
}

// ---------- 登录 ----------
// 登录卡片的单一状态框。kind: hint / pending / ok / err。
const LOGIN_HINT =
  '不再保存密码；登录成功后由系统安全存储登录token。';
let loginMode = "password", loginTarget = "", loginViewSequence = 0, loginGateMessage = "";
let loadingSavedAccounts = false;
let loginIntro = null;
const loginSelected = new Set(), loginPending = new Set(), loginErrors = new Map();

// 只在首次进入主页时播放。播放器只接触卡片布局，不接收账号和表单值。
function beginLoginIntro() {
  if (activeAccount || loginPending.size || !window.LucimaIntro) return;
  try {
    const shot = window.LucimaIntro.begin({
      pending: () => loginPending.size > 0,
    });
    loginIntro = shot;
    shot.finished.then(() => {
      if (loginIntro === shot) loginIntro = null;
    });
  } catch {
    // 旧 WebView 无法初始化画布时仍按原流程登录。
    window.LucimaIntro.clear();
  }
}

function loginStatus(message, kind = "hint") {
  const box = $("loginStatus");
  if (!box) return;
  box.textContent = message || LOGIN_HINT;
  box.className = "login-status " + (message ? kind : "hint");
}

function renderLoginControls() {
  if (loadingSavedAccounts) {
    $("loginBtn").disabled = true;
    loginStatus("正在读取已保存的账号…", "pending");
    return;
  }
  const items = quickLoginAccounts();
  if (!items.length) loginMode = "password";
  const account = $("account").value.trim();
  const saved = loginMode === "saved" && items.length > 0;
  const choices = saved ? items.filter(item => loginSelected.has(item.account)) : [];
  const busy = saved ? choices.some(item => loginPending.has(item.account)) : loginPending.has(account);
  const available = saved ? choices.some(item => !loginPending.has(item.account)) : !busy;
  const error = saved ? choices.find(item => loginErrors.has(item.account)) : null;
  const blocked = !updateStartupReady || updateStartupBlocked;
  renderSavedLoginCard({
    items, mode: saved ? "saved" : "password", selected: loginSelected, pending: loginPending, errors: loginErrors,
    onToggle(email, checked) {
      if (checked) loginSelected.add(email);
      else loginSelected.delete(email);
      renderLoginControls();
    },
    onPassword: () => openLoginPage("password"),
    onSaved: loginTarget && activeAccount ? null : () => openLoginPage("saved"),
  });
  $("account").readOnly = !!loginTarget;
  $("password").disabled = !saved && busy;
  $("loginCancel").textContent = "返回";
  $("loginBtn").disabled = blocked || !available;
  $("loginBtn").textContent = busy && !available ? "登录中…" : "登录";
  $("loginCancel").classList.toggle("hidden", !activeAccount);
  if (blocked) loginStatus(loginGateMessage || "正在检查最新版本，请稍候…", "pending");
  else if (busy) loginStatus("正在登录…", "pending");
  else if (error) loginStatus(`${error.name || error.account}：${loginErrors.get(error.account)}`, "err");
  else if (!saved && loginErrors.has(account)) loginStatus(loginErrors.get(account), "err");
  else loginStatus("");
}

function openLoginPage(mode, target = "") {
  const items = quickLoginAccounts();
  loginViewSequence++;
  loginTarget = target;
  loginMode = mode === "saved" && items.length ? "saved" : "password";
  if (loginMode === "saved" && items.length === 1) loginSelected.add(items[0].account);
  $("account").value = target;
  $("password").value = "";
  $("password").placeholder = target && hasSavedToken(target) ? "留空使用已保存的登录凭证" : "密码";
  $("appView").classList.add("hidden");
  $("loginView").classList.remove("hidden");
  renderSavedAccounts();
  renderLoginControls();
  if (!activeAccount) window.LucimaIntro?.prepare();
}

function returnToLoggedInAccount() {
  // Android 系统返回键与桌面 Esc 一样只跳过动画，登录请求继续。
  if (loginIntro) {
    loginIntro.skip();
    return true;
  }
  if (!activeAccount || $("loginView").classList.contains("hidden")
      || document.querySelector('[aria-modal="true"]:not(.hidden)')?.getClientRects().length) return false;
  loginViewSequence++;
  loginTarget = "";
  $("password").value = "";
  enterApp();
  renderAccountSwitcher();
  $("accCurrentBtn")?.focus({ preventScroll: true });
  return true;
}

async function loginOneAccount(email, password, view) {
  loginPending.add(email);
  loginErrors.delete(email);
  let data;
  try {
    data = password
      ? await api("/api/login", { account: email, password })
      : await api("/api/login/saved", { account: email });
  } catch (e) {
    loginErrors.set(email, requestFailure("登录失败", e));
    const profile = savedAccount(email);
    if (!password && e.httpStatus === 401 && profile) {
      profile.tokenError = true;
      loginSelected.delete(email);
      if (!$("loginView").classList.contains("hidden")) {
        if (loginMode === "saved" && !quickLoginAccounts().length) {
          $("account").value = email;
          $("password").placeholder = "请输入密码";
        }
        renderSavedAccounts();
      }
    }
  } finally {
    loginPending.delete(email);
  }
  const viewingLogin = !$("loginView").classList.contains("hidden");
  if (data) {
    const sameForm = view === loginViewSequence && (loginMode === "saved" || $("account").value.trim() === email);
    const foreground = !activeAccount || (viewingLogin && (sameForm || loginTarget === email));
    loginSelected.delete(email);
    registerAccount(data, foreground);
    logTo(data.account, `账号 ${data.account} 已连接`, "ok");
    ensureAccountStarted(data.account);
  } else if (!viewingLogin) renderAccountSwitcher();
  if (!$("loginView").classList.contains("hidden")) renderLoginControls();
  if (!activeAccount && !loginPending.size) loginIntro?.fail();
}

async function doLogin() {
  if (loadingSavedAccounts || !updateStartupReady || updateStartupBlocked) return;
  const saved = loginMode === "saved";
  const account = $("account").value.trim();
  const password = saved ? "" : $("password").value;
  if (!saved && !account) return loginStatus("请填写账号", "err");
  if (!saved && !password && !hasSavedToken(account)) return loginStatus("请填写密码", "err");
  const emails = saved ? quickLoginAccounts().map(item => item.account).filter(email => loginSelected.has(email)) : [account];
  const pending = emails.filter(email => !loginPending.has(email));
  if (!pending.length) return;
  beginLoginIntro();
  const requests = pending.map(email => loginOneAccount(email, password, loginViewSequence));
  $("password").value = "";
  renderLoginControls();
  await Promise.all(requests);
}

// ---------- 账号登记 / 切换 / 移除 ----------
// 把后端登录负载写入前端账号表。
function rememberAccount(data) {
  const email = data.account;
  if (ACCOUNTS[email]?.shopRuns) shopRefresh.dispose(ACCOUNTS[email], "replace");
  ACCOUNTS[email] = {
    status: data.status || {},
    resourceGauges: {},
    nextClaims: data.nextClaims || {},
    arena: null,                 // 展开竞技场面板时才拉（/api/arena/options）
    toggles: data.toggles || {},
    params: data.params || {},
    guild: data.guild || null,
    name: (data.status || {}).name,
    avatar: (data.status || {}).avatar,
    logHtml: "",
    logSeq: 0,
    logUnread: 0,
    stateRevision: data.stateRevision || 1,
    stateSyncedAt: data.stateSyncedAt || null,
    stateSyncError: data.stateSyncError || null,
    inventoryTargetEpoch: data.inventoryEpoch || null,
    inventoryTargetRevision: data.inventoryRevision || 0,
    inventoryEpoch: null,
    inventoryRevision: 0,
    inventoryRetiredEpochs: new Set(),
    equipmentTargetRevision: data.equipmentRevision ?? null,
    equipmentCount: data.equipmentCount ?? null,
    redeemCodes: data.redeemCodes || { codes: [], lastUpdated: null, refreshError: null },
    connection: data.connection || { connected: true, reason: null, changedAt: null },
    duplicateLoginLogged: false,
    duplicateLoginNotified: false,
    activationStarted: false,
    activationPending: false,
    activationRetryAt: 0,
    activationError: "",
    // 仅在当前前端会话中保存的浏览状态；不写入游戏或后端配置。
    uiState: { panels: Object.create(null), optionCache: Object.create(null) },
  };
  if (typeof applyResourceGauges === "function") applyResourceGauges(email, data.status);
}

// 用户主动登录成功后登记账号并切换过去。
function registerAccount(data, foreground = true) {
  rememberAccount(data);
  const email = data.account;
  const saved = savedAccount(email);
  const profile = {account: email, hasToken: true, tokenError: false, name: data.status?.name || saved?.name,
    avatar: data.status?.avatar || saved?.avatar};
  if (saved) Object.assign(saved, profile);
  else SAVED_ACCTS.push(profile);
  if (foreground) {
    enterApp();
    switchAccount(email);
  } else renderAccountSwitcher();
  ensureAutoLogPoll();
}

async function ensureAccountStarted(email) {
  const account = ACCOUNTS[email];
  if (!account || account.activationStarted || account.activationPending
      || account.connection?.connected === false || Date.now() < account.activationRetryAt) return;
  account.activationPending = true;
  try {
    // Let the main view paint before background startup can produce task logs.
    await new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 0)));
    if (ACCOUNTS[email] !== account || account.connection?.connected === false) return;
    await api("/api/accounts/start", { account: email });
    if (ACCOUNTS[email] !== account) return;
    account.activationStarted = true;
    account.activationError = "";
  } catch (error) {
    if (ACCOUNTS[email] !== account) return;
    account.activationRetryAt = Date.now() + 5000;
    const message = error?.message || "未知错误";
    if (account.activationError !== message) {
      account.activationError = message;
      logTo(email, `后台任务启动失败，将自动重试：${message}`, "err");
    }
  } finally {
    account.activationPending = false;
  }
}

function connectionBlockedMessage(state) {
  if (state?.reason === "maintenance") return state.maintenance
    ? "游戏维护中，等待维护结束后自动重登" : "维护后等待重新登录，任务保持停止";
  return state?.reason === "duplicate_login" ? "[重复登录] 当前连接已断开" : "当前游戏连接已断开";
}

function stopManualTasksForMaintenance(email) {
  shopRefresh.stopAll(ACCOUNTS[email], "maintenance");
  const craft = ACCOUNTS[email]?.customizedEquipRun;
  if (craft) craft.stopRequested = true;
  stopAccountSweeps(email);
  if (actRunning[email]) actStopReason[email] = "connection";
  const loop = DEV_LOOP_STATES.get(email);
  if (loop?.running) {
    loop.stopRequested = true;
    loop.wake?.();
  }
}

function renderConnectionState(email = activeAccount) {
  const pill = $("connPill");
  if (!pill) return;
  const account = ACCOUNTS[email];
  const state = account?.connection || { connected: true };
  const connected = state.connected !== false;
  pill.classList.toggle("on", !!account && connected);
  pill.classList.toggle("off", !!account && !connected);
  $("connStatus").textContent = account ? (connected ? "已连接"
    : state.reason === "maintenance" ? (state.maintenance ? "维护中" : "等待重登") : "已断开") : "未连接";
  pill.title = !account ? "尚未登录" : connected ? "游戏会话正常"
    : connectionBlockedMessage(state);
  const refreshing = !!account?.refreshPending;
  const maintenance = !connected && state.maintenance;
  const retry = $("reconnectBtn");
  if (retry) {
    retry.disabled = !account || refreshing || maintenance;
    retry.classList.toggle("loading", refreshing);
    retry.setAttribute("aria-busy", String(refreshing));
  }
  const refresh = $("refreshBtn");
  if (refresh) {
    refresh.disabled = !account || refreshing || maintenance;
    refresh.classList.toggle("spinning", refreshing);
  }
}

function applyConnectionState(email, state, { notify = false } = {}) {
  const account = ACCOUNTS[email];
  if (!account || !state) return;
  const rawChangedAt = Number(state.changedAt);
  const next = {
    connected: state.connected !== false,
    reason: state.reason || null,
    changedAt: Number.isFinite(rawChangedAt) && rawChangedAt > 0 ? rawChangedAt : null,
    maintenance: !!state.maintenance,
    maintenanceEpoch: Number(state.maintenanceEpoch) || 0,
  };
  const previous = account.connection || { connected: true };
  account.connection = next;
  if ((!next.connected && next.reason === "maintenance")
      || next.maintenanceEpoch > (previous.maintenanceEpoch || 0)) {
    stopManualTasksForMaintenance(email);
    if (notify && !next.connected) showMessageToast(connectionBlockedMessage(next), "warn");
  }
  updateAccountConnectionIndicator(email);
  if (email === activeAccount) renderConnectionState(email);
  const duplicate = !next.connected && next.reason === "duplicate_login";
  if (duplicate) {
    if (previous.connected !== false && !account.duplicateLoginLogged) {
      account.duplicateLoginLogged = true;
      // Android WebView may remain frozen in the background for a long time.
      // Use the backend transition time instead of the foreground/poll time.
      logTo(email, "[重复登录] 当前连接已断开", "err", next.changedAt);
    }
    if (notify && !account.duplicateLoginNotified) {
      account.duplicateLoginNotified = true;
      showMessageToast("[重复登录] 当前连接已断开", "err");
    }
  } else if (next.connected) {
    account.duplicateLoginLogged = false;
    account.duplicateLoginNotified = false;
  }
}

// 从登录视图切到应用视图
function enterApp() {
  $("loginView").classList.add("hidden");
  $("appView").classList.remove("hidden");
  renderConnectionState();
}

// 切换当前查看的账号：刷新状态/开关/日志/切换器。
function switchAccount(email) {
  if (!ACCOUNTS[email]) return;
  closeAbyssPicker(false);
  const preservePage = !!ACCOUNTS[activeAccount];
  activeAccount = email;
  try { sessionStorage.setItem(TEST_ACTIVE_ACCOUNT_SS, email); } catch { /* optional */ }
  const a = ACCOUNTS[email];
  a.logUnread = 0;
  renderConnectionState(email);
  NEXT_CLAIMS = a.nextClaims || {};
  renderStatus(a.status || {});
  const rosterReady = loadRoster(email);
  loadTasks();                 // 重渲染开关/手动面板（反映该账号的 toggles/params）
  // 恢复该账号日志到完整日志页和底部日志抽屉。
  renderLogViews(a.logHtml || "");
  logUnread = 0; updateLogBadge();
  renderAccountSwitcher();
  renderDevConsole();          // 切换账号后重新加载对应的输入。
  // 已登录账号间切换只更新账号数据，保留当前板块和工具箱子页面。
  if (!preservePage) showSection("info");
  else if (window.innerWidth <= 820) setDrawer(false);
  window.dispatchEvent(new CustomEvent("lucima:account-change", { detail: { account: email } }));
  // 首个成功的账号先显示主页。只为首屏团员列表留出至多 550ms，其余账号继续并行。
  const shot = loginIntro;
  if (!preservePage && shot) {
    const deadline = new Promise(resolve => setTimeout(resolve, 550));
    Promise.race([rosterReady, deadline]).then(shot.ready, shot.ready);
  }
}

// 从点击下线起就不再发起下一轮。下线失败保留账号及已返回的装备，允许手动重启。
async function removeOnlineAccount(email, action) {
  const account = ACCOUNTS[email];
  if (account?.removing) return;
  if (account) {
    account.removing = true;
    shopRefresh.stopAll(account, action);
    if (account.customizedEquipRun) account.customizedEquipRun.stopRequested = true;
    stopAccountSweeps(email);
  }
  try { await api("/api/accounts/" + action, { account: email }); }
  catch (error) {
    if (account) account.removing = false;
    showMessageToast((action === "delete" ? "删除账号失败：" : "下线失败：") + error.message, "err");
    return;
  }
  if (ACCOUNTS[email] !== account) return;
  shopRefresh.dispose(account, action);
  if (action === "delete") SAVED_ACCTS = SAVED_ACCTS.filter(a => a.account !== email);
  delete ACCOUNTS[email];
  afterAccountGone(email);
}

// 下线（保留存档，可再连接）
async function accLogout(email) {
  await removeOnlineAccount(email, "logout");
}

// 删除账号（下线 + 清存档）
async function accDelete(email) {
  await removeOnlineAccount(email, "delete");
}

// 某账号从在线列表移除后：切到另一个在线账号，或回到登录页
function afterAccountGone(email) {
  loginSelected.delete(email);
  loginErrors.delete(email);
  if (activeAccount === email) activeAccount = null;
  const rest = Object.keys(ACCOUNTS);
  if (rest.length) {
    switchAccount(rest[0]);
  } else {
    activeAccount = null;
    window.dispatchEvent(new CustomEvent("lucima:account-change", { detail: { account: null } }));
    renderLogViews("");
    openLoginPage("saved");
    // Returning to the login page starts a fresh update gate as well.
    runStartupUpdateCheck();
  }
  renderAccountSwitcher();
}

// 装备掉落卡片缓存（日志里的可点击链接 → 弹窗查看）。key 递增。
const EQUIP_DROPS = {};
let equipDropSeq = 0;

// 统一按结果输出日志：有 lines 就逐条，否则单条 detail。
// line 可以是字符串，也可以是 {type:"drop", text, equips:[{text,card}]}（掉落：道具文字
// + 装备名合成一条，每个装备名渲染成可点击链接 → 弹详情卡片）。
// email 缺省=当前账号；后台轮询把别的账号的结果写进各自缓冲。
function logResult(r, prefix = "", email = activeAccount, ts = null) {
  const cls = r.ok ? "ok" : "err";
  const lines = r.lines && r.lines.length ? r.lines : [r.detail];
  lines.forEach((ln) => {
    if (ln == null || (typeof ln === "string" && !ln.trim())) return;
    if (r.id === "shop_free" && r.hold && ln === r.hold.message) {
      logTo(email, `[${prefix}${r.name}] ${filterEscape(ln)}`, "warn", ts);
      return;
    }
    // 掉落行：道具文字 + 装备名，**合成一条**（装备名各自可点击展开详情卡片）
    if (ln && typeof ln === "object" && ln.type === "drop") {
      const links = (ln.equips || []).map((e) => {
        const key = `eqd${++equipDropSeq}`;
        EQUIP_DROPS[key] = e.card;
        const rarityClass = e.card?.is85Legendary === true ? " equip-link-legendary" : "";
        return `<a class="equip-link${rarityClass}" data-eqd="${key}">${e.text} ▸</a>`;
      });
      // 道具和装备并成同一个"、"列表：获得 30500金币、18星源粉末、85级传说烈焰晶石爪 ▸
      const parts = ln.text ? [ln.text, ...links] : links;
      logTo(email, `[${prefix}${r.name}] ${filterEscape(ln.prefix ?? "获得 ")}${parts.join("、")}`, cls, ts);
    } else {
      logTo(email, `[${prefix}${r.name}] ${filterEscape(ln)}`, cls, ts);
    }
  });
}

function fmtNum(n) {
  if (n == null) return "—";
  return Number(n).toLocaleString("en-US");
}

// 表盘资源（随时间恢复型）：能源 / 旗帜（能源=游戏官方名，功能即旧称"体力"）
const GAUGE_META = [
  { key: "stamina", label: "能源", color: "#4ce68a", icon: "/assets/icons/stamina.png" },
  { key: "flag", label: "旗帜", color: "#ff6b9d", icon: "/assets/icons/flag.png" },
];
// 平铺资产（图标 + 名称 + 数量）
const CUR_META = [
  { key: "gold", label: "金币", icon: "/assets/icons/gold.png" },
  { key: "diamond", label: "钻石", icon: "/assets/icons/diamond.png" },
  { key: "battery", label: "能源电池", icon: "/assets/items/37.png" },
  { key: "recruit", label: "招募契约", icon: "/assets/icons/recruit.png" },
  { key: "mystery", label: "神秘契约", icon: "/assets/icons/mystery.png" },
  { key: "galaxy", label: "银河契约", icon: "/assets/icons/galaxy.png" },
];

function resourceGaugeValue(gauge, now, connected, spendable = false) {
  if (spendable && gauge.spendable) gauge = { ...gauge.spendable, receivedAtMs: gauge.receivedAtMs };
  const value = { current: gauge.current ?? 0, max: gauge.max };
  const recovery = gauge.recovery;
  if (!connected || !recovery || !(value.current < value.max)
      || !(recovery.intervalMs > 0) || !Number.isFinite(recovery.nextInMs)) return value;
  const elapsed = Math.max(0, now - (gauge.receivedAtMs ?? now));
  if (elapsed >= recovery.nextInMs) {
    value.current = Math.min(value.max,
      value.current + 1 + Math.floor((elapsed - recovery.nextInMs) / recovery.intervalMs));
  }
  return value;
}

function applyResourceGauges(email, gauges) {
  const account = ACCOUNTS[email];
  if (!account || !gauges) return;
  account.resourceGauges ||= {};
  for (const { key } of GAUGE_META) {
    const value = gauges[key], previous = account.resourceGauges[key];
    if (!value || (previous?.sampledAtMs != null
        && (value.sampledAtMs == null || value.sampledAtMs < previous.sampledAtMs))) continue;
    account.resourceGauges[key] = { ...value, receivedAtMs: Date.now() };
  }
  if (email === activeAccount) renderResourceGauges();
}

function renderResourceGauges(status = ACCOUNTS[activeAccount]?.status || {}) {
  const row = $("gaugeRow"), account = ACCOUNTS[activeAccount];
  if (!row || document.hidden || currentSection !== "info") return;
  const now = Date.now(), connected = account?.connection?.connected !== false;
  const values = GAUGE_META.map(meta => resourceGaugeValue(
    account?.resourceGauges?.[meta.key] || status[meta.key] || {}, now, connected));
  const signature = JSON.stringify([activeAccount, values]);
  if (row.dataset.values === signature) return;
  row.dataset.values = signature;
  row.innerHTML = GAUGE_META.map((meta, index) => gaugeHTML(meta, values[index])).join("");
}

document.addEventListener("visibilitychange", () => { if (!document.hidden) renderResourceGauges(); });

// 单个表盘：细环 + 刻度 + 进度端点光珠，中心放物品图标与数值
function gaugeHTML({ key, label, color, icon }, g) {
  const cur = g.current ?? 0;
  const max = g.max || 0;
  // 溢出（能源可超上限）按 100% 画满，另标记溢出色
  const pct = max > 0 ? Math.min(100, Math.round((cur / max) * 100)) : 0;
  const over = max > 0 && cur > max;
  const dc = over ? "var(--warn)" : color;
  return `<div class="dial">
    <div class="dial-ring" style="--pct:${pct}; --dc:${dc}">
      <i class="dial-tip"></i>
      <div class="dial-core">
        <img class="dial-icon" src="${icon}" alt="${label}">
        <div class="dial-val">${fmtNum(cur)}${max ? `<span>/${fmtNum(max)}</span>` : ""}</div>
      </div>
    </div>
    <div class="dial-label">${label}</div>
  </div>`;
}

function renderStatus(s) {
  renderCustomizedEquipInfo(s.customizedEquip);
  $("avatar").innerHTML = s.avatar
    ? `<img src="${s.avatar}" alt="${s.name || ""}">`
    : (s.name || "?").slice(0, 1);
  $("pName").textContent = s.name || "—";
  $("pUid").textContent = `UID ${s.cuid ?? "—"}`;
  // 等级：名字下方一行纯文字（无框）
  $("pLv").textContent = s.level != null ? `LV ${s.level}` : "—";

  // 能源 / 旗帜：表盘
  renderResourceGauges(s);

  // 资源概览：左列金币/钻石/能源电池，右列三种契约
  const cur = s.currencies || {};
  $("curBar").innerHTML = CUR_META.map(({ key, label, icon }) => `<div class="asset" title="${label}">
    <div class="asset-ic"><img src="${icon}" alt="${label}"></div>
    <div class="asset-val">${fmtNum(cur[key])}</div>
  </div>`).join("");
}

// ---------- 背包 ----------
// 潜能等级图标（ImprintLV→字形：D/C/B/A/S/SS/SSS）。素材已复制进本项目 assets。
const GRADE_ICON = "/assets/potential/";
let rosterTab = "heroes";  // 当前 tab
let itemCategory = "wealth";
const ITEM_CATEGORIES = [
  { id: "enhancement", label: "强化芯片" },
  { id: "element", label: "元素" },
  { id: "crystal", label: "晶石" },
  { id: "activity", label: "活动道具" },
  { id: "catalyst", label: "催化剂" },
  { id: "wealth", label: "财物" },
  { id: "other", label: "其他" },
];
const ITEM_CATEGORY_IDS = new Set(ITEM_CATEGORIES.map((category) => category.id));
let ROLE_ELEMENTS_DATA = null;

async function enrichRosterElements(roster) {
  if (!roster?.heroes?.length || roster.heroes.every((hero) => hero.element)) return roster;
  try {
    if (!ROLE_ELEMENTS_DATA) {
      const response = await fetch("/assets/role_elements.json", { cache: "no-store" });
      if (!response.ok) return roster;
      ROLE_ELEMENTS_DATA = await response.json();
    }
    return {
      ...roster,
      heroes: roster.heroes.map((hero) => ({
        ...hero,
        element: hero.element || ROLE_ELEMENTS_DATA[hero.id],
      })),
    };
  } catch {
    return roster;
  }
}

// 物品余额和装备实例共用登录会话，各自按版本更新。邮件预览不计入背包。
function observeInventoryVersion(email, data, schedule = true) {
  const a = ACCOUNTS[email];
  const epoch = data?.inventoryEpoch, revision = data?.inventoryRevision;
  if (!a || typeof epoch !== "string" || !epoch || !Number.isSafeInteger(revision) || revision < 0) return false;
  a.inventoryRetiredEpochs ||= new Set();
  if (a.inventoryRetiredEpochs.has(epoch)) return false;
  if (a.inventoryTargetEpoch && a.inventoryTargetEpoch !== epoch) {
    a.inventoryRetiredEpochs.add(a.inventoryTargetEpoch);
    a.inventoryTargetRevision = 0;
    a.equipment = null;
    a.equipmentTargetRevision = a.equipmentCount = null;
  }
  a.inventoryTargetEpoch = epoch;
  a.inventoryTargetRevision = Math.max(a.inventoryTargetRevision || 0, revision);
  if (Number.isSafeInteger(data.equipmentRevision) && data.equipmentRevision > (a.equipmentTargetRevision ?? -1)) {
    a.equipmentTargetRevision = data.equipmentRevision;
    a.equipmentCount = data.equipmentCount;
    if (schedule && email === activeAccount) updateRosterEquipment();
  }
  if (schedule) syncInventory(email);
  return true;
}

function applyInventorySnapshot(email, snapshot) {
  const a = ACCOUNTS[email];
  if (!a?.roster || !snapshot || !Array.isArray(snapshot.items)
      || !observeInventoryVersion(email, {
        inventoryEpoch: snapshot.epoch, inventoryRevision: snapshot.revision,
      }, false)) return false;
  const sameEpoch = a.inventoryEpoch === snapshot.epoch;
  if ((sameEpoch && snapshot.revision < a.inventoryRevision) || (!sameEpoch && !snapshot.full)) return false;
  const byId = new Map((snapshot.full ? [] : a.roster.items || []).map(item => [String(item.id), item]));
  for (const id of snapshot.removed || []) byId.delete(String(id));
  for (const item of snapshot.items) {
    if (item.count > 0) byId.set(String(item.id), item);
    else byId.delete(String(item.id));
  }
  a.roster.items = [...byId.values()].sort((left, right) =>
    (right.rank || 0) - (left.rank || 0)
    || (String(left.id) < String(right.id) ? -1 : String(left.id) > String(right.id) ? 1 : 0));
  a.inventoryEpoch = snapshot.epoch;
  a.inventoryRevision = snapshot.revision;
  if (a.status?.customizedEquip && (snapshot.full || snapshot.items.some(item => item.id === "CEAP")
      || snapshot.removed?.includes("CEAP"))) {
    a.status.customizedEquip.points = byId.get("CEAP")?.count ?? 0;
    if (email === activeAccount) renderCustomizedEquipInfo(a.status.customizedEquip);
  }
  if (email === activeAccount) updateRosterItems(a.roster.items);
  return true;
}

function syncInventory(email) {
  const a = ACCOUNTS[email];
  if (!a?.roster || !a.inventoryTargetEpoch) return Promise.resolve();
  if (a.inventoryPending) return a.inventoryPending;
  if (a.inventoryEpoch === a.inventoryTargetEpoch && a.inventoryRevision >= a.inventoryTargetRevision) return Promise.resolve();
  a.inventoryPending = (async () => {
    try {
      while (ACCOUNTS[email] === a && (a.inventoryEpoch !== a.inventoryTargetEpoch
          || a.inventoryRevision < a.inventoryTargetRevision)) {
        const query = new URLSearchParams({ account: email });
        if (a.inventoryEpoch) {
          query.set("epoch", a.inventoryEpoch);
          query.set("since", String(a.inventoryRevision));
        }
        const data = await api(`/api/inventory?${query}`);
        if (ACCOUNTS[email] !== a) return;
        if (!applyInventorySnapshot(email, data.inventory)) return;
        if (data.status) applyStatus(email, data.status);
      }
    } catch { /* Retry from the last applied version on the next poll. */ }
    finally { a.inventoryPending = null; }
  })();
  return a.inventoryPending;
}

// 团员按需加载；物品从这次完整列表的版本继续同步，装备在打开选卡时再读明细。
async function loadRoster(email, force = false) {
  const a = ACCOUNTS[email];
  if (!a) return;
  if (email === activeAccount && !a.roster) {
    $("heroCount").textContent = $("itemCount").textContent = "";
    $("rosterHeroes").innerHTML = $("rosterItems").innerHTML = '<div class="roster-empty">加载中…</div>';
    updateRosterEquipment();
  }
  if (a.roster && !force) {
    const cachedRoster = a.roster;
    const enriched = await enrichRosterElements(cachedRoster);
    if (ACCOUNTS[email] !== a) return;
    if (a.roster === cachedRoster) a.roster = { ...enriched, items: a.roster.items };
    if (email === activeAccount) renderRoster(a.roster);
    syncInventory(email);
    return;
  }
  const loadSeq = a.rosterLoadSeq = (a.rosterLoadSeq || 0) + 1;
  try {
    const r = await enrichRosterElements(await api(`/api/roster?account=${encodeURIComponent(email)}`));
    if (ACCOUNTS[email] !== a || a.rosterLoadSeq !== loadSeq) return;
    if (r.inventoryEpoch && !observeInventoryVersion(email, r, false)) return;
    const previousItems = a.roster?.items || [];
    a.roster = { ...r, items: previousItems };
    if (r.inventoryEpoch) {
      applyInventorySnapshot(email, {
        epoch: r.inventoryEpoch, revision: r.inventoryRevision,
        full: true, items: r.items || [], removed: [],
      });
    } else a.roster.items = r.items || [];
    if (email === activeAccount) renderRoster(a.roster);
    syncInventory(email);
  } catch (e) {
    if (ACCOUNTS[email] === a && a.rosterLoadSeq === loadSeq && email === activeAccount) {
      $("rosterHeroes").innerHTML = $("rosterItems").innerHTML =
        `<div class="roster-empty">加载失败：${filterEscape(e.message)}</div>`;
    }
  }
}

function renderRoster(r) {
  const heroes = r.heroes || [], items = r.items || [];
  $("heroCount").textContent = heroes.length;
  $("itemCount").textContent = items.length;

  renderRosterHeroes(heroes);
  renderRosterItems(items);

  // 应用当前 tab 可见性
  applyRosterTab();
}

function heroPortraitHTML(h) {
  const initial = filterEscape(String(h.name || h.id || "?").slice(0, 1));
  const avatar = h.avatar
    ? `<img src="${filterEscape(h.avatar)}" alt="" loading="lazy" data-initial="${initial}" onerror="this.replaceWith(Object.assign(document.createElement('span'),{className:'hero-ph',textContent:this.dataset.initial}))">`
    : `<span class="hero-ph">${initial}</span>`;
  const grade = h.grade
    ? `<img class="hero-grade" src="${GRADE_ICON}${filterEscape(h.grade)}.png" alt="${filterEscape(h.grade)}" title="潜能 ${filterEscape(h.grade)}">` : "";
  const levelText = h.level == null ? "" : String(h.level);
  const level = levelText
    ? `<span class="hero-lv">${filterEscape(levelText)}</span>` : "";
  return `<span class="hero-pic">${avatar}${level}${grade}</span>`;
}

function heroCardHTML(h) {
  return `<div class="hero-card">${heroPortraitHTML(h)}<div class="hero-name">${filterEscape(h.name || h.id)}</div></div>`;
}

function renderRosterHeroes(heroes) {
  const root = $("rosterHeroes");
  const account = activeAcc();
  const filters = accountUiState().rosterFilters ||= { statuses: [], query: "" };
  const context = { filters, ...ownedCharacterCatalog() };
  root.innerHTML = `${ownedCharacterFiltersHTML("roster", "roster-hero-filters")}
    <div class="hero-grid"></div>`;
  const panel = root.querySelector(".roster-hero-filters");
  const input = panel.querySelector("[data-roster-search]");
  const status = panel.querySelector("[data-roster-status-filter]");
  const grid = root.querySelector(".hero-grid");
  const current = () => panel.isConnected && account === activeAcc();

  function draw() {
    const selected = filterOwnedCharacters(panel, "roster", heroes, context);
    grid.innerHTML = selected.length ? selected.map(heroCardHTML).join("")
      : `<div class="roster-empty hero-element-empty">${heroes.length ? "暂无符合筛选条件的团员" : "暂无团员"}</div>`;
  }

  // 登录只读本地团员数据，别名、拼音和状态等图鉴索引等到首次使用时再加载。
  async function ensureCatalog() {
    if (context.pending) return context.pending;
    const cached = encyclopediaCharacterState();
    if (cached.index) {
      if (cached.index !== context.catalogIndex) {
        Object.assign(context, ownedCharacterCatalog(), { error: false });
        draw();
      }
      return;
    }
    context.loading = true;
    context.error = false;
    context.pending = loadEncyclopediaIndex({ collection: "characters" }).then(index => {
      Object.assign(context, ownedCharacterCatalog(index));
    }).catch(() => { context.error = true; }).finally(() => {
      context.loading = false;
      context.pending = null;
      if (current()) draw();
    });
    draw();
    return context.pending;
  }

  bindCharacterSearchInput(input, panel.querySelector("[data-roster-search-clear]"), value => {
    filters.query = value;
    draw();
    if (value && !context.error) void ensureCatalog();
  });
  input.addEventListener("focus", () => { void ensureCatalog(); });
  panel.addEventListener("click", async event => {
    const button = event.target.closest("[data-roster-filter]");
    if (button) {
      const { rosterFilter: type, value } = button.dataset;
      updateCharacterFilter(filters, type, value);
      draw();
      panel.querySelector(`[data-roster-filter="${type}"][data-value="${value}"]`)?.focus({ preventScroll: true });
    } else if (event.target.closest("[data-roster-filter-retry]")) {
      await ensureCatalog();
    } else if (event.target.closest("[data-roster-status-filter]")) {
      await ensureCatalog();
      if (!current() || status.disabled || currentSection !== "info" || rosterTab !== "heroes") return;
      openCharacterStatusFilter({ trigger: status, ui: context.ui, statuses: filters.statuses, onApply: statuses => {
        if (!current()) return;
        filters.statuses = statuses;
        draw();
      } });
    }
  });
  draw();
  if (filters.query || filters.statuses.length) void ensureCatalog();
}

function itemCategoryOf(item) {
  if (ITEM_CATEGORY_IDS.has(item.category)) return item.category;
  const id = String(item.id || "");
  if (id === "38" || /^(?:EC|AC|UEC|UAC)/.test(id)) return "enhancement";
  if (id === "74" || /^R\d+$/.test(id)) return "element";
  if (/^CR/.test(id)) return "crystal";
  if (/^AH/.test(id)) return "activity";
  if (/^C\d+$/.test(id)) return "catalyst";
  return /^\d+$/.test(id) ? "wealth" : "other";
}

function itemTileHTML(it) {
  return `
    <div class="item-tile r${it.rank || 0}" data-item-id="${it.id}" title="${it.name || it.id}">
      <div class="item-ic"><img src="${itemIcon(it.id)}" alt="" loading="lazy"
        onerror="this.style.display='none';this.parentNode.classList.add('noimg');this.parentNode.dataset.t=('${(it.name || it.id)}').slice(0,2)"></div>
      <div class="item-cnt">${fmtNum(it.count)}</div>
    </div>`;
}

function renderRosterItems(items) {
  const grouped = Object.fromEntries(ITEM_CATEGORIES.map(({ id }) => [id, []]));
  items.forEach((item) => grouped[itemCategoryOf(item)].push(item));
  const selectedItems = grouped[itemCategory] || [];
  const tabs = ITEM_CATEGORIES.map(({ id, label }) => `
    <button type="button" class="item-category-tab ${id === itemCategory ? "active" : ""}"
      data-item-category="${id}" role="tab" aria-selected="${id === itemCategory}">
      <span>${label}</span>
    </button>`).join("");
  const grid = selectedItems.length
    ? selectedItems.map(itemTileHTML).join("")
    : `<div class="roster-empty item-category-empty">暂无此类物品</div>`;
  $("rosterItems").innerHTML = `
    <div class="item-category-tabs" role="tablist" aria-label="物品分类">${tabs}</div>
    <div class="item-category-grid">${grid}</div>`;
  $("rosterItems").querySelectorAll(".item-category-tab").forEach((button) => {
    button.addEventListener("click", () => {
      itemCategory = button.dataset.itemCategory;
      renderRosterItems(ACCOUNTS[activeAccount]?.roster?.items || items);
    });
  });
}

// Keep category controls, scroll position and unchanged image nodes in place
// when a balance changes. A gain/loss of an item only rebuilds the item grid.
function updateRosterItems(items) {
  $("itemCount").textContent = items.length;
  const root = $("rosterItems");
  const grid = root.querySelector(".item-category-grid");
  if (!grid) return renderRosterItems(items);
  const grouped = Object.fromEntries(ITEM_CATEGORIES.map(({ id }) => [id, []]));
  items.forEach(item => grouped[itemCategoryOf(item)].push(item));
  const visible = grouped[itemCategory] || [];
  const tiles = [...grid.querySelectorAll(".item-tile")];
  if (tiles.length !== visible.length || tiles.some((tile, index) => tile.dataset.itemId !== String(visible[index].id))) {
    const scrollTop = grid.scrollTop;
    grid.innerHTML = visible.length ? visible.map(itemTileHTML).join("")
      : `<div class="roster-empty item-category-empty">暂无此类物品</div>`;
    grid.scrollTop = scrollTop;
  } else {
    tiles.forEach((tile, index) => {
      const item = visible[index], count = tile.querySelector(".item-cnt");
      const label = fmtNum(item.count);
      if (count.textContent !== label) count.textContent = label;
      tile.title = item.name || item.id;
      tile.className = `item-tile r${item.rank || 0}`;
    });
  }
}

function applyRosterTab() {
  document.querySelectorAll(".roster-tabs .rtab").forEach(button => {
    const active = button.dataset.rtab === rosterTab;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
    $(button.getAttribute("aria-controls")).classList.toggle("active", active);
  });
  updateRosterEquipment();
}

let rosterEquipmentFilters;
function highlightEquipmentSubs(root, selected) {
  for (const prop of root.querySelectorAll(".eq-sub")) {
    prop.classList.toggle("is-match", selected.includes(prop.dataset.prop));
  }
}

// 每件装备只保留一个固定比例的占位，接近可视区才创建图片、属性和角标。
const equipmentVisibility = new IntersectionObserver(entries => {
  for (const { target, isIntersecting } of entries) {
    if (!target.isConnected) continue;
    if (!isIntersecting) target.replaceChildren();
    else if (!target.firstChild) {
      target.innerHTML = equipCardHTML(target.equipmentCard);
      const selected = target.parentElement.selectedSubs;
      if (selected.length) highlightEquipmentSubs(target, selected);
    }
  }
}, { root: $("content"), rootMargin: "400px 0px" });

function renderEquipmentGrid(cards, selectedSubs) {
  const grid = $("rosterEquipmentGrid");
  // 增量更新保留未变卡片的引用。筛选、排序时也复用仍命中的占位和可见卡片。
  const keep = new Set(cards);
  const existing = new Map();
  for (const slot of [...grid.children]) {
    const card = slot.equipmentCard;
    if (keep.has(card)) existing.set(card, slot);
    else {
      equipmentVisibility.unobserve(slot);
      slot.remove();
    }
  }
  if (grid.selectedSubs !== selectedSubs) {
    grid.selectedSubs = selectedSubs;
    highlightEquipmentSubs(grid, selectedSubs);
  }
  const fragment = document.createDocumentFragment();
  let next = grid.firstElementChild;
  for (const card of cards) {
    if (next?.equipmentCard === card) {
      if (fragment.firstChild) grid.insertBefore(fragment, next);
      next = next.nextElementSibling;
      continue;
    }
    let slot = existing.get(card);
    if (!slot) {
      slot = document.createElement("div");
      slot.className = "roster-equipment-slot";
      slot.equipmentCard = card;
      equipmentVisibility.observe(slot);
    }
    fragment.append(slot);
  }
  grid.append(fragment);
}

function setRosterEquipment(equipment) {
  const grid = $("rosterEquipmentGrid");
  if (grid.equipment === equipment) return;
  grid.equipment = equipment;
  if (!equipment?.byId.size) {
    rosterEquipmentFilters?.clear();
    return;
  }
  rosterEquipmentFilters ||= createRosterEquipmentFilters($("rosterEquipmentFilters"), renderEquipmentGrid);
  rosterEquipmentFilters.update(equipment.byId, accountUiState());
}

function updateRosterEquipment() {
  const a = activeAcc();
  $("equipmentCount").textContent = a?.equipmentCount ?? "";
  if (!a || rosterTab !== "equipment" || currentSection !== "info") return;
  const equipment = a.equipment;
  setRosterEquipment(equipment);
  const status = $("rosterEquipmentStatus");
  const ready = equipment && equipment.revision >= (a.equipmentTargetRevision ?? 0);
  if (ready) {
    status.textContent = equipment.byId.size ? "" : "暂无装备";
    return;
  }
  status.textContent = equipment ? "" : "加载中…";
  if (!a.equipmentPending) void syncRosterEquipment(activeAccount, a);
}

async function syncRosterEquipment(email, a) {
  const previous = a.equipment;
  const requestedRevision = a.equipmentTargetRevision;
  const query = new URLSearchParams({ account: email });
  if (previous) {
    query.set("epoch", previous.epoch);
    query.set("since", String(previous.revision));
  }
  a.equipmentPending = true;
  try {
    const { equipment: snapshot } = await api(`/api/roster/equipment?${query}`);
    if (ACCOUNTS[email] !== a) return;
    if (!Array.isArray(snapshot?.items) || !Number.isSafeInteger(snapshot.revision)
        || !snapshot.epoch || (!snapshot.full && previous?.epoch !== snapshot.epoch)) {
      throw new Error("装备数据不完整");
    }
    if (!a.inventoryRetiredEpochs.has(snapshot.epoch)) {
      if (previous?.epoch === snapshot.epoch && snapshot.revision < requestedRevision) {
        throw new Error("装备数据尚未同步");
      }
      const byId = snapshot.full ? new Map() : new Map(previous.byId);
      for (const id of snapshot.removed || []) byId.delete(id);
      for (const card of snapshot.items) byId.set(card.id, card);
      a.equipment = { epoch: snapshot.epoch, revision: snapshot.revision, byId };
      if (snapshot.revision >= (a.equipmentTargetRevision ?? 0)) {
        a.equipmentTargetRevision = snapshot.revision;
        a.equipmentCount = byId.size;
      }
    }
  } catch (error) {
    if (ACCOUNTS[email] === a && email === activeAccount) {
      $("rosterEquipmentStatus").innerHTML =
        `装备加载失败：${filterEscape(error.message)}<button type="button" class="mini">重试</button>`;
    }
    return;
  } finally {
    a.equipmentPending = false;
  }
  // 请求期间可能有新结算。切走时只保留数据，下次进入再继续同步。
  if (email === activeAccount) updateRosterEquipment();
}

// ---------- 任务 ----------
let TASKS = [];
let TOGGLE_TASKS = [];
let taskCatalogReady = false;
let taskCatalogRequest = null;
const TEST_ACTIVE_ACCOUNT_SS = "ark_test_active_account";
const TASK_ICONS = {
  month_signin: "📅", daily_achievement: "🎯", claim_mail: "✉️",
  reactor: "⚡", sf_potion: "🧪", sf_starforce: "⭐", sf_tesseract: "🔷",
  dispatch: "🎖️", shop_free: "🛒", shop_diamond: "💎", hunt_sweep: "⚔️", element_sweep: "🔮",
  activity_scene: "🎫", abyss_sweep: "🌌", free_summon: "🎰", store_buy: "🛍️",
  star_source_shop: "🌈", customized_equip: "🔧", activity_vote: "🗳️",
};
// 部分任务改用游戏内物品图标（覆盖上面的 emoji）：动力转换=钻石、成长药剂=传说成长药剂、
// 升星水晶=传说升星水晶、技能模块=技能模块、派遣任务=荣誉勋章、
// 秘密商店刷新(免费)=金币、虚拟幻境=星源粉末、每日免费招募=招募契约、商店购买=荣誉勋章、
// 竞技场NPC=旗帜（挑战就是扣旗帜，与基本信息页旗帜表盘同一个 StaticID 4）、每日体力=体力
const TASK_ICON_IMG = {
  send_meal: "3", friend_support: "24", reactor: "2", sf_potion: "103", sf_starforce: "106",
  sf_tesseract: "34", dispatch: "26", shop_free: "1",
  shop_diamond: "2", abyss_sweep: "25", free_summon: "5", store_buy: "26",
  arena_npc: "4", star_source_shop: "109", activity_vote: "T03", anniversary: "Carnival03",
};
const TASK_ICON_UI = {
  chip_craft: "CharmAll.png",
  month_signin: "UI05_Icon_Monthly.png",
  daily_achievement: "DailyPoint.png",
  redeem_code: "GiftPack.png",
  claim_mail: "mail.png",
  auto_claim_mail: "mail.png",
  hunt_sweep: "hunt.png",
  element_sweep: "element.png",
  main_story: "main-story.png",
  activity_scene: "activity.png",
  store_buy: "store.png",
  activity_store: "store.png",
  customized_equip: "customized-equip.png",
};
// 生成任务图标 HTML：指定的 SVG 和界面图标优先，其次物品图标，最后回退 emoji/◆。
function taskIconHTML(id, fallback = "◆") {
  if (id === "abyss_auto") return '<svg class="ticon-svg" aria-hidden="true"><use href="#ui-mysterious-realm"></use></svg>';
  const uiIcon = TASK_ICON_UI[id];
  const lightThemeClass = ["month_signin", "claim_mail", "auto_claim_mail", "hunt_sweep", "element_sweep", "main_story", "activity_scene", "store_buy", "activity_store"].includes(id)
    ? " task-icon-light-invert"
    : "";
  if (uiIcon) return `<img class="ticon-img${lightThemeClass}" src="/assets/ui/${uiIcon}" alt="" loading="lazy">`;
  const sid = TASK_ICON_IMG[id];
  if (sid) return `<img class="ticon-img" src="/assets/items/${sid}.png" alt="" loading="lazy">`;
  return TASK_ICONS[id] || fallback;
}
// 自动购买目标可选项
// 购买目标：一个选项(key)可对应一个或多个物品 StaticID
// stat = 统计汇总用的短名（label 是勾选框文案，芯片那项带部位说明，汇总里不合适）
// 自动购买目标：**由后端 /api/tasks 下发**（backend/tasks.py BUY_TARGETS 是唯一真源）。
// ⚠️ 不要在这里写死一份。曾经前后端各存一份默认值——前端缺省全选、后端缺省只有
// 招募/神秘契约——界面上"强化芯片"明明打着勾，后端却从不买芯片。
// loadTasks() 之前为空数组：此时购买目标 UI 还没渲染，也不会有任务在跑。
let BUY_TARGETS = [];
// ===== 多账号状态 =====
// 后端持有每个账号的会话/开关/调度线程；前端只维护"当前查看哪个账号"+各账号的展示态。
// ACCOUNTS[email] = {status, nextClaims, toggles, params, logHtml, logSeq, logUnread, name, avatar}
let ACCOUNTS = {};
let activeAccount = null;      // 当前查看的账号 email
let countdownTimer = null;     // 倒计时文案就地重算（每 30s，不发请求）
let autoLogTimer = null;       // 后台日志轮询（每 1s，拉所有在线账号的新巡检日志）
const AUTO_LOG_POLL_MS = 1000;
let autoLogPollPending = false;
// NEXT_CLAIMS 是"当前账号"nextClaims 的镜像，供 renderNextClaims 复用
let NEXT_CLAIMS = {};

function acc(email) { return ACCOUNTS[email || activeAccount]; }
function activeAcc() { return ACCOUNTS[activeAccount]; }

// 账号切换会重绘任务卡片。稳定的"选项"展开状态和只读选项响应按账号留在
// 前端会话中，恢复浏览位置时不会改变任务配置或重新执行任务。
function accountUiState(email = activeAccount) {
  const account = ACCOUNTS[email];
  if (!account) return null;
  const state = account.uiState || (account.uiState = {});
  state.panels ||= Object.create(null);
  state.optionCache ||= Object.create(null);
  return state;
}

function accountPanelExpanded(key, fallback = false, email = activeAccount) {
  const panels = accountUiState(email)?.panels;
  return panels && Object.prototype.hasOwnProperty.call(panels, key)
    ? panels[key] === true : fallback;
}

function setAccountPanelExpanded(key, expanded, email = activeAccount) {
  const state = accountUiState(email);
  if (state) state.panels[key] = !!expanded;
}

function accountOptionCache(key, email = activeAccount) {
  const cache = accountUiState(email)?.optionCache;
  return cache && Object.prototype.hasOwnProperty.call(cache, key) ? cache[key] : null;
}

function setAccountOptionCache(key, value, email = activeAccount) {
  const state = accountUiState(email);
  if (state) state.optionCache[key] = value;
}

function bindAccountPanel(button, body, key, { label, onOpen, onRestore } = {}) {
  if (!button || !body) return () => false;
  const previous = button._accountPanelBinding;
  if (previous) {
    if (label) previous.label = label;
    if (onOpen) previous.onOpen = onOpen;
    if (onRestore) previous.onRestore = onRestore;
    previous.restoreAndHydrate();
    return previous.restoreAndHydrate;
  }
  const binding = button._accountPanelBinding = {
    body, key, label: label || button.textContent.trim().replace(/\s*[▸▾]$/, ""), onOpen, onRestore,
  };
  const restore = () => {
    const expanded = accountPanelExpanded(binding.key);
    binding.body.classList.toggle("hidden", !expanded);
    button.setAttribute("aria-expanded", String(expanded));
    button.textContent = `${binding.label} ${expanded ? "▾" : "▸"}`;
    return expanded;
  };
  const restoreAndHydrate = () => {
    const expanded = restore();
    // 切回账号只允许用已有缓存补回界面，绝不因恢复展开状态发起读取。
    if (expanded && binding.onRestore) void binding.onRestore();
    return expanded;
  };
  binding.restoreAndHydrate = restoreAndHydrate;
  restoreAndHydrate();
  button.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    const expanded = binding.body.classList.contains("hidden");
    setAccountPanelExpanded(binding.key, expanded);
    restore();
    if (expanded && binding.onOpen) void binding.onOpen();
  });
  return restoreAndHydrate;
}

// 标准任务卡片由这里统一接入。新增功能只要沿用 .has-body/.auto-body
// 或 .shop-widget/.shop-body 及标题区的 mini 按钮，就自动获得按账号恢复展开状态。
// 只有首次打开需要读取专属选项的卡片，才在自己的 bind 函数中补充 onOpen 行为。
function accountPanelKey(root, group) {
  const explicit = root.dataset.accountPanelKey;
  if (explicit) return explicit;
  const taskId = root.dataset.id || root.id.replace(/^(?:shop|starshop|customizedequip|sweep|abyss|act|store)-/, "");
  return `${group}:${taskId}`;
}

function bindStandardAccountPanels(scope, group) {
  if (!scope) return [];
  return [...scope.querySelectorAll(".auto-item.has-body, .shop-widget")].map((root) => {
    const body = [...root.children].find((node) => node.matches?.(".auto-body, .shop-body"));
    const head = [...root.children].find((node) => node.matches?.(".auto-head, .shop-head"));
    const button = [...(head?.children || [])].find((node) => node.matches?.("button.mini"));
    return bindAccountPanel(button, body, accountPanelKey(root, group));
  });
}

// 静态页面（如佣兵团）使用 aria-controls 连接按钮和内容区，也自动接入。
function bindControlledAccountPanels(scope, group) {
  if (!scope) return [];
  return [...scope.querySelectorAll("button[aria-controls]")].map((button) => {
    const body = document.getElementById(button.getAttribute("aria-controls"));
    return bindAccountPanel(button, body, group + ":" + (body?.id || button.id));
  });
}

// 绝对时刻 -> "MM-DD H:MM"（本地时区，月日补零、小时不补）
function fmtClock(ms) {
  const t = new Date(ms);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(t.getMonth() + 1)}-${p(t.getDate())} ${t.getHours()}:${p(t.getMinutes())}`;
}

// 剩余毫秒 -> "1天10小时20分"。超过 24h 进位成天（技能模块间隔 7 天，168小时没法读），
// 为 0 的单位省略；不足 1 分钟按 1 分显示（免得写成"0分"）。
// 先按分钟四舍五入再拆：直接 floor 会把差几毫秒的整点砍掉一档（25h 渲染成"1天59分"）
function fmtRemain(diff) {
  const total = Math.max(1, Math.round(diff / 60000));
  const d = Math.floor(total / 1440);
  const h = Math.floor((total % 1440) / 60);
  const m = total % 60;
  if (!d && !h) return `${m}分`;
  return (d ? `${d}天` : "") + (h ? `${h}小时` : "") + (m ? `${m}分` : "");
}

// 下次产出档期文案：可领取 / 下次领取时间: 07-29 8:00 (10小时20分)
// blocked（条件不满足，开关置灰）优先；失败重试展示倒计时，其余 note 仍优先于时间文案
// 免费刷商店说"刷新"而不是"领取"（它不是产出型任务）。档期来自货架
// LastResetTime + 1h1s，见 backend/tasks.secret_shop_next_free。
const NEXT_WORDS = {
  month_signin: { ready: "可签到", next: "下次签到时间" },
  send_meal: { ready: "可发放至邮箱", next: "下次发放时间" },
  auto_claim_mail: { ready: "等待检查邮箱", next: "下次邮件检查" },
  shop_free: { ready: "可免费刷新", next: "下次免费刷新" },
};
function fmtNextClaim(nc, taskId = "") {
  if (!nc) return "";
  if (nc.waiting) return nc.waiting;
  if (nc.blocked) return nc.blocked;
  if (nc.note && !nc.retrying) return nc.note;
  if (taskId === "friend_support" && nc.checking && !nc.retrying) return "等待同步领取时间";
  let w = NEXT_WORDS[taskId] || { ready: "可领取", next: "下次领取时间" };
  if (taskId === "send_meal" && nc.confirming) {
    w = { ready: "待确认体力邮件", next: "下次邮件检查" };
  } else if (taskId === "send_meal" && nc.retrying) {
    w = { ...w, next: "下次检查" };
  } else if (nc.retrying) {
    w = { ready: "可重试", next: "下次重试" };
  }
  if (nc.nextMs == null) return nc.ready ? w.ready : "";
  const diff = nc.nextMs - Date.now();
  if (diff <= 0) return w.ready;
  return `${w.next}: ${fmtClock(nc.nextMs)} (${fmtRemain(diff)})`;
}

// 技能模块的"加速"档期（每生产周期 3 次、间隔 24h）单独一行展示
function fmtCharge(c) {
  const q = `已用 ${c.used}/${c.max}`;
  if (c.exhausted) return `加速已用完 ${c.used}/${c.max}`;
  if (c.note) return `${c.note} · ${q}`;
  if (c.retrying) return `加速等待重试 · ${q}`;
  const diff = c.nextMs == null ? 0 : c.nextMs - Date.now();
  if (diff <= 0) return `可加速 · ${q}`;
  return `下次加速时间: ${fmtClock(c.nextMs)} (${fmtRemain(diff)}) · ${q}`;
}

// 把每个开关旁的"下次可领"文案刷新（读 NEXT_CLAIMS 内存态，不发请求）
// 同时处理 blocked：条件不满足的任务把整行置灰、开关禁用（原因显示在文案里）
function renderNextClaims(taskId) {
  if (!taskId || taskId === "shop_free") renderShopHold();
  const selector = taskId ? `#autoList .auto-item[data-id="${taskId}"]` : "#autoList .auto-item";
  document.querySelectorAll(selector).forEach((el) => {
    const nc = NEXT_CLAIMS[el.dataset.id];
    const slot = el.querySelector(".tnext");
    const box = el.querySelector(".switch-in");
    if (el.dataset.id === "auto_claim_mail") renderMailReserveStatus(el, nc, box?.checked);
    const blocked = !!(nc && nc.blocked);
    el.classList.toggle("blocked", blocked);
    if (box) box.disabled = blocked;
    if (!slot) return;
    if (!nc || (["auto_claim_mail", "friend_support"].includes(el.dataset.id) && !box?.checked)) {
      slot.innerHTML = "";
      return;
    }
    const cls = blocked ? " warn" : (nc.ready ? " ready" : "");
    const note = el.dataset.id === "daily_achievement" && !blocked && !nc.retrying && Array.isArray(nc.noteParts)
      ? nc.noteParts.map((part) => `<span class="achievement-note-part">${filterEscape(part)}</span>`).join("")
      : fmtNextClaim(nc, el.dataset.id);
    const rows = [`<span class="nc-row${cls}">${note}</span>`];
    if (nc.charge) {
      const on = !nc.charge.exhausted && nc.charge.ready;
      rows.push(`<span class="nc-row${on ? " ready" : ""}">${fmtCharge(nc.charge)}</span>`);
    }
    slot.innerHTML = rows.join("");
  });
  if (taskId) return;
  // 竞技场展开页里每个 NPC 的倒计时也要跟着走（同样只重算文案、不发请求）
  document.querySelectorAll("#autoList .auto-item.has-body").forEach((el) => {
    if (el.querySelector(".arena-row")) renderArenaList(el.dataset.id);
    if (el.dataset.id === 'activity_vote') renderVotingProgress(el.dataset.id);
    if (el.dataset.id === 'activity_store') renderActivityStoreProgress(el.dataset.id);
    if (el.dataset.id === 'anniversary') renderAnniversaryProgress(el.dataset.id);
  });
}

// 开关/参数改由后端按账号持有。前端读当前账号缓存，改动即 POST /api/toggles 同步。
function getToggles() { const a = activeAcc(); return (a && a.toggles) || {}; }
function getAccParams() { const a = activeAcc(); return (a && a.params) || {}; }

// 把当前账号的开关+参数同步到后端（持久化 + 后台调度据此执行）
async function syncToggles(email = activeAccount) {
  const a = ACCOUNTS[email]; if (!a) return;
  // 这次提交已包含最新的商店方案，无需再等防抖计时器重复提交。
  clearTimeout(a.shopFreeSchemeSyncTimer);
  a.shopFreeSchemeSyncTimer = null;
  const revision = a.stateRevision;
  try {
    const data = await api("/api/toggles", { account: email, toggles: a.toggles, params: a.params });
    if (data.nextClaims && ACCOUNTS[email] === a && a.stateRevision === revision) {
      applyStatus(email, null, data.nextClaims);
    }
  } catch (e) { logTo(email, `保存开关失败：${e.message}`, "err"); }
}

// 按物品 ID 保存选择，避免将部分芯片反向展开为全部部位。
function defaultShopWantedIds() {
  return BUY_TARGETS.flatMap((target) => target.ids);
}

function wantedIds() {
  const saved = getAccParams().shop_free?.wanted;
  return Array.isArray(saved) ? saved.map(String) : defaultShopWantedIds();
}

function setWantedIds(ids) {
  const a = activeAcc(); if (!a) return;
  a.params = { ...a.params, shop_free: { ...(a.params.shop_free || {}), wanted: [...ids] } };
  syncToggles();
}

// 免费/钻石商店共用部位选择控件；目标和部位信息均来自后端。
function renderShopBuyTargets(id, selectedIds) {
  const selected = new Set(selectedIds);
  const options = BUY_TARGETS.map((target) => {
    const input = `<input type="checkbox" data-shop-target="${target.key}" ${target.ids.every((sid) => selected.has(sid)) ? "checked" : ""}>`;
    if (!target.parts?.length) {
      return `<label class="bt-opt">${input}${checkboxUIHTML()}<span>${filterEscape(target.label)}</span></label>`;
    }
    const panelId = `shop-parts-${id}-${target.key}`;
    return `<div class="shop-chip-group" data-shop-group="${target.key}">
      <div class="bt-opt shop-chip-row">
        <label class="shop-chip-master">${input}${checkboxUIHTML()}
          <span class="shop-chip-copy"><span>${filterEscape(target.label)}</span>
            <span class="shop-chip-summary" aria-live="polite"></span></span>
        </label>
        <button type="button" class="mini shop-chip-toggle" aria-controls="${panelId}" aria-expanded="false">部位 ▸</button>
      </div>
      <div class="shop-chip-picker hidden" id="${panelId}">
        <div class="shop-chip-picker-head"><span>购买部位</span>
          <button type="button" class="mini shop-chip-all">全选</button></div>
        <div class="shop-chip-grid">${target.parts.map((part) => `<label class="bt-opt shop-chip-part">
          <input type="checkbox" data-shop-part="${part.id}" ${selected.has(part.id) ? "checked" : ""}>
          ${checkboxUIHTML()}<span>${filterEscape(part.label)}</span></label>`).join("")}</div>
      </div>
    </div>`;
  }).join("");
  return `<div class="bt-opts col shop-buy-targets">${options}</div>`;
}

function bindShopBuyTargets(root, getSelectedIds, saveSelectedIds) {
  const scope = root.querySelector(".shop-buy-targets");
  if (!scope) return;
  const sync = () => {
    const selected = new Set(getSelectedIds());
    scope.querySelectorAll("[data-shop-target]").forEach((input) => {
      const target = BUY_TARGETS.find((entry) => entry.key === input.dataset.shopTarget);
      const count = target.ids.filter((sid) => selected.has(sid)).length;
      input.checked = count === target.ids.length;
      input.indeterminate = count > 0 && count < target.ids.length;
      const group = input.closest(".shop-chip-group");
      if (!group) return;
      const summary = count === target.ids.length ? "全部部位" : !count ? "不购买芯片"
        : target.parts.filter((part) => selected.has(part.id)).map((part) => part.label).join("、");
      group.querySelector(".shop-chip-summary").textContent = [target.grade, summary].filter(Boolean).join(" · ");
    });
    scope.querySelectorAll("[data-shop-part]").forEach((input) => {
      input.checked = selected.has(input.dataset.shopPart);
    });
  };
  const update = (ids, checked) => {
    const selected = new Set(getSelectedIds());
    ids.forEach((sid) => checked ? selected.add(sid) : selected.delete(sid));
    saveSelectedIds([...selected]);
    sync();
  };
  scope.addEventListener("change", (event) => {
    const input = event.target;
    if (input.matches("[data-shop-target]")) {
      const target = BUY_TARGETS.find((entry) => entry.key === input.dataset.shopTarget);
      update(target.ids, input.checked);
    } else if (input.matches("[data-shop-part]")) {
      update([input.dataset.shopPart], input.checked);
    }
  });
  scope.querySelectorAll(".shop-chip-group").forEach((group) => {
    bindAccountPanel(group.querySelector(".shop-chip-toggle"), group.querySelector(".shop-chip-picker"),
      `shop-parts:${root.id}:${group.dataset.shopGroup}`, { label: "部位" });
    group.querySelector(".shop-chip-all").addEventListener("click", () => {
      const target = BUY_TARGETS.find((entry) => entry.key === group.dataset.shopGroup);
      update(target.ids, true);
    });
  });
  sync();
}

// 任务定义和购买目标全账号共用。切号时同步重建面板，旧账号的按钮不能留到下一帧。
async function loadTasks() {
  if (!taskCatalogReady) {
    if (taskCatalogRequest) return taskCatalogRequest;
    taskCatalogRequest = loadTaskCatalog().finally(() => { taskCatalogRequest = null; });
    await taskCatalogRequest;
  }
  // 首次加载期间可能已经切号或下线，只渲染当前账号一次。
  if (!taskCatalogReady || !activeAcc()) return;
  renderAutoPanel(TOGGLE_TASKS);
  renderManualPanel(TASKS);
}

async function loadTaskCatalog() {
  const panels = [$("autoList"), $("taskList")];
  for (const panel of panels) showOptionLoadFeedback(panel, "加载中…");
  try {
    const { toggle, manual, buyTargets } = await api("/api/tasks");
    if (!Array.isArray(toggle) || !Array.isArray(manual)) throw new Error("任务列表数据不完整");
    TOGGLE_TASKS = toggle;
    TASKS = manual;
    // 购买目标只使用后端下发的内容，不在本地猜测默认表。
    if (Array.isArray(buyTargets) && buyTargets.length) BUY_TARGETS = buyTargets;
    else log("购买目标表加载失败（后端未返回 buyTargets），自动购买目标不可用", "err");
    taskCatalogReady = true;
  } catch (error) {
    for (const panel of panels) showOptionLoadFeedback(panel, requestFailure("任务列表加载失败", error), loadTasks);
  }
}

// 自动功能面板：开关；带额外配置的任务在自身选项中展示。
function renderAutoPanel(toggle) {
  const saved = getToggles();
  $("autoList").innerHTML = toggle
    .map((t) => {
      const on = saved[t.id] ?? false;
      const inner = `<div class="ticon">${taskIconHTML(t.id)}</div>
        <div class="tinfo">
          <div class="tname">${t.name}</div>
          <div class="tdesc">${t.desc}</div>
          <div class="tnext"></div>
        </div>`;
      // 带展开页的开关：外层必须是 div 而不是 label
      // ——<button>（"选项 ▸"）不能放在 <label> 里，点它会连带触发开关。
      // 开关本体单独包一层 <label> 保持点击区。
      if (["arena", "achievement", "redeem_code", "voting", "activity_store", "anniversary", "mail"].includes(t.ui)) {
        const achievement = t.ui === "achievement";
        const redeemCode = t.ui === "redeem_code";
        const voting = t.ui === 'voting';
        const activityStore = t.ui === 'activity_store';
        const anniversary = t.ui === 'anniversary';
        const mail = t.ui === "mail";
        return `<div class="auto-item has-body ${on ? "on" : ""}" data-id="${t.id}" id="auto-${t.id}">
          <div class="auto-head">
            ${inner}
            <button type="button" class="mini ${mail ? "mail-toggle" : anniversary ? 'anniversary-toggle' : activityStore ? 'activity-store-toggle' : voting ? 'voting-toggle' : achievement ? "achievement-toggle" : (redeemCode ? "redeem-code-toggle" : "arena-toggle")}">选项 ▸</button>
            <label class="switch-wrap">
              <input type="checkbox" class="switch-in" ${on ? "checked" : ""}>
              <div class="switch"></div>
            </label>
          </div>
          <div class="auto-body hidden${mail ? " mail-options story-options-layout" : ""}">${mail ? renderMailOptions() : anniversary ? renderAnniversaryOptions() : activityStore ? renderActivityStoreOptions() : voting ? renderVotingOptions() : achievement ? renderAchievementOptions() : (redeemCode ? renderRedeemCodeOptions() : renderArenaBody(t))}</div>
        </div>`;
      }
      if (t.wantsBuyTargets) {
        return `<div class="auto-item has-body ${on ? "on" : ""}" data-id="${t.id}" id="auto-${t.id}">
          <div class="auto-head">
            ${inner}
            <button type="button" class="mini shop-free-toggle">选项 ▸</button>
            <label class="switch-wrap">
              <input type="checkbox" class="switch-in" ${on ? "checked" : ""}>
              <div class="switch"></div>
            </label>
          </div>
          <div class="auto-body hidden">${renderShopFreeOptions(t.id)}</div>
        </div>`;
      }
      return `<label class="auto-item ${on ? "on" : ""}" data-id="${t.id}">
        ${inner}
        <input type="checkbox" class="switch-in" ${on ? "checked" : ""}>
        <div class="switch"></div>
      </label>`;
    })
    .join("");
  // 所有标准自动任务卡片统一绑定展开状态；新增同结构卡片无需单独处理。
  bindStandardAccountPanels($("autoList"), "auto");

  // 开关事件：更新当前账号缓存 + 同步后端 + 开启时立即跑一次
  document.querySelectorAll("#autoList .auto-item").forEach((el) => {
    const box = el.querySelector(".switch-in");
    box.addEventListener("change", () => {
      el.classList.toggle("on", box.checked);
      onToggleChange(el.dataset.id, box.checked);
    });
  });
  // 带展开页的开关：绑定各自的"选项"按钮和内部交互。
  toggle.forEach((t) => { if (t.ui === "arena") bindArenaWidget(t.id); });
  toggle.forEach((t) => { if (t.ui === "achievement") bindAchievementOptions(t.id); });
  toggle.forEach((t) => { if (t.ui === "redeem_code") bindRedeemCodeOptions(t.id); });
  toggle.forEach((t) => { if (t.ui === 'voting') bindVotingOptions(t.id); });
  toggle.forEach((t) => { if (t.ui === 'activity_store') bindActivityStoreOptions(t.id); });
  toggle.forEach((t) => { if (t.ui === 'anniversary') bindAnniversaryOptions(t.id); });
  toggle.forEach((t) => { if (t.ui === "mail") bindMailOptions(t.id); });
  toggle.forEach((t) => { if (t.wantsBuyTargets) bindShopFreeOptions(t.id); });
  renderNextClaims();
}

function mailClaimCfg(email = activeAccount) {
  const cfg = ACCOUNTS[email]?.params?.auto_claim_mail || {};
  const hours = parseInt(cfg.expiryHours, 10);
  return {
    reserveStamina: cfg.reserveStamina === true,
    expiryHours: Number.isFinite(hours) ? clampCount(Math.max(1, hours)) : 8,
  };
}

function renderMailOptions() {
  const cfg = mailClaimCfg();
  return `<div class="settings-row">
    <label class="settings-row-copy" for="mail-reserve-stamina"><b>体力只在快过期时领取</b></label>
    <label class="target-score-toggle">
      <input type="checkbox" role="switch" id="mail-reserve-stamina" aria-controls="mail-reserve-sub" ${cfg.reserveStamina ? "checked" : ""}>
      <span class="target-score-switch" aria-hidden="true"></span>
    </label>
  </div>
  <div id="mail-reserve-sub" class="mail-reserve-sub${cfg.reserveStamina ? "" : " hidden"}">
    <div class="settings-row">
      <label class="settings-row-copy" for="mail-expiry-hours"><b>距离过期时间</b></label>
      <div class="count-box">
        <button type="button" class="count-btn" data-d="-1" aria-label="减少小时数"><svg aria-hidden="true"><use href="#ui-minus"></use></svg></button>
        <input type="number" inputmode="numeric" min="1" max="999" step="1" class="count-in" id="mail-expiry-hours" value="${cfg.expiryHours}">
        <span class="count-unit">小时</span>
        <button type="button" class="count-btn" data-d="1" aria-label="增加小时数"><svg aria-hidden="true"><use href="#ui-plus"></use></svg></button>
      </div>
    </div>
    <div class="tdesc mail-reserve-status hidden" role="status"></div>
  </div>`;
}

function renderMailReserveStatus(root, claim, enabled) {
  const status = root.querySelector(".mail-reserve-status");
  if (!status) return;
  const visible = enabled && root.querySelector("#mail-reserve-stamina")?.checked
    && Number.isInteger(claim?.reservedCount);
  status.classList.toggle("hidden", !visible);
  const text = visible ? `已预留 ${claim.reservedCount} 封体力邮件` : "";
  if (status.textContent !== text) status.textContent = text;
}

function bindMailOptions(id) {
  const root = $(`auto-${id}`);
  if (!root) return;
  const email = activeAccount;
  const reserve = root.querySelector("#mail-reserve-stamina");
  const sub = root.querySelector("#mail-reserve-sub");
  const hours = root.querySelector("#mail-expiry-hours");
  const buttons = [...sub.querySelectorAll(".count-btn")];
  const controls = [reserve, hours, ...buttons];
  const save = async () => {
    const account = ACCOUNTS[email];
    if (!account) return;
    const previous = mailClaimCfg(email);
    const next = { reserveStamina: reserve.checked, expiryHours: clampCount(hours.value || previous.expiryHours) };
    hours.value = next.expiryHours;
    sub.classList.toggle("hidden", !next.reserveStamina);
    renderMailReserveStatus(root, account.nextClaims?.[id], account.toggles[id]);
    if (next.reserveStamina === previous.reserveStamina && next.expiryHours === previous.expiryHours) return;
    account.params = { ...account.params, [id]: next };
    controls.forEach(control => { control.disabled = true; });
    try {
      await api("/api/toggles", { account: email, toggles: null, params: { [id]: next } });
      await refreshAccountStatus(email);
    } catch (error) {
      account.params = { ...account.params, [id]: previous };
      reserve.checked = previous.reserveStamina;
      hours.value = previous.expiryHours;
      sub.classList.toggle("hidden", !previous.reserveStamina);
      logTo(email, `保存邮件选项失败：${error.message}`, "err");
    } finally {
      controls.forEach(control => { control.disabled = false; });
      renderMailReserveStatus(root, account.nextClaims?.[id], account.toggles[id]);
    }
  };
  reserve.addEventListener("change", save);
  hours.addEventListener("change", save);
  buttons.forEach(button => button.addEventListener("click", () => {
    hours.value = clampCount(Number(hours.value || mailClaimCfg(email).expiryHours) + Number(button.dataset.d));
    void save();
  }));
}

// The public list is shared by all accounts. Each account keeps its own rewards.
let redeemCodeRefreshing = false;

function redeemCodeState(email = activeAccount) {
  return ACCOUNTS[email]?.redeemCodes || { codes: [], lastUpdated: null, refreshError: null };
}

function applyRedeemCodes(email, state) {
  const account = ACCOUNTS[email];
  if (!account || !state || state.syncRevision < account.redeemCodes?.syncRevision) return;
  account.redeemCodes = state;
  if (email !== activeAccount) return;
  const body = $("auto-redeem_code")?.querySelector(".auto-body");
  if (body) {
    const scrollLeft = body.querySelector(".redeem-code-table")?.scrollLeft || 0;
    body.innerHTML = renderRedeemCodeOptions();
    if (scrollLeft) body.querySelector(".redeem-code-table").scrollLeft = scrollLeft;
    bindRedeemCodeOptions("redeem_code");
  }
}

function redeemCodeStatus(status) {
  if (status === "redeemed" || status === "already_redeemed") return "redeemed";
  if (status === "invalid") return "invalid";
  return status === "expired" ? "expired" : "pending";
}

function renderRedeemCodeOptions() {
  const state = redeemCodeState();
  const lastUpdated = Date.parse(state.lastUpdated || "");
  const updatedText = Number.isFinite(lastUpdated) ? fmtClock(lastUpdated) : "尚未更新";
  const rows = (state.codes || []).map((entry) => {
    const accountState = ACCOUNTS[activeAccount]?.params?.redeem_code?.codes?.[entry.code] || {};
    const status = redeemCodeStatus(entry.status ?? accountState.status);
    const statusText = { pending: "待兑换", redeemed: "已兑换", expired: "已过期", invalid: "无效" }[status];
    const record = entry.status != null ? entry : accountState;
    const content = status === "redeemed" ? record.detail || "" : "";
    return `<div class="redeem-code-row"><code>${filterEscape(entry.code || "")}</code><span>${filterEscape(entry.validUntil || "未注明")}</span><strong class="redeem-${status}">${statusText}</strong><span>${filterEscape(content)}</span></div>`;
  }).join("");
  const error = state.refreshError || state.sourceError;
  const empty = error ? "暂无可用的本地数据" : state.lastUpdated ? "当前没有可用兑换码" : "正在同步兑换码…";
  return `<div class="redeem-code-wrap">
    <div class="act-option-head">
      <span class="tdesc">最后更新日期：${filterEscape(updatedText)}</span>
      <button type="button" class="act-options-refresh redeem-code-refresh" title="刷新兑换码" aria-label="刷新兑换码">
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="#ui-rotate-cw"></use></svg>
      </button>
    </div>
    ${error ? `<div class="notice err" role="status">${filterEscape(error)}</div>` : ""}
    <div class="redeem-code-table"><div class="redeem-code-head"><span>兑换码</span><span>有效期</span><span>状态</span><span>内容</span></div>${rows || `<div class="tdesc">${empty}</div>`}</div></div>`;
}

function updateRedeemCodeRefreshButton() {
  const button = $("auto-redeem_code")?.querySelector(".redeem-code-refresh");
  if (!button) return;
  button.disabled = redeemCodeRefreshing;
  button.classList.toggle("loading", redeemCodeRefreshing);
  button.setAttribute("aria-busy", String(redeemCodeRefreshing));
}

function bindRedeemCodeOptions(id) {
  const button = $(`auto-${id}`)?.querySelector(".redeem-code-refresh");
  button?.addEventListener("click", refreshRedeemCodes);
  updateRedeemCodeRefreshButton();
}

async function refreshRedeemCodes() {
  const email = activeAccount, account = ACCOUNTS[email];
  if (!account || redeemCodeRefreshing) return;
  redeemCodeRefreshing = true;
  updateRedeemCodeRefreshButton();
  try {
    const { redeemCodes } = await api("/api/redeem-codes/refresh", { account: email });
    if (ACCOUNTS[email] !== account) return;
    if (!redeemCodes || !Array.isArray(redeemCodes.codes)) throw new Error("兑换码列表数据不完整");
    applyRedeemCodes(email, redeemCodes);
    if (activeAccount === email && account.redeemCodes === redeemCodes && !redeemCodes.refreshError && !redeemCodes.sourceError) {
      showMessageToast("兑换码列表已刷新", "ok");
    }
  } catch (error) {
    if (activeAccount === email && ACCOUNTS[email] === account) {
      showMessageToast(requestFailure("刷新兑换码失败", error), "err");
    }
  } finally {
    redeemCodeRefreshing = false;
    updateRedeemCodeRefreshButton();
  }
}

function achievementCfg(email = activeAccount) {
  const cfg = ACCOUNTS[email]?.params?.daily_achievement || {};
  return { daily: cfg.daily ?? true, weekly: cfg.weekly ?? true };
}

function renderAchievementOptions() {
  const cfg = achievementCfg();
  return `<div class="arena-wrap">
    <div class="bt-opts">
      <label class="bt-opt"><input type="checkbox" value="daily" ${cfg.daily ? "checked" : ""}>${checkboxUIHTML()}<span>每日成就</span></label>
      <label class="bt-opt"><input type="checkbox" value="weekly" ${cfg.weekly ? "checked" : ""}>${checkboxUIHTML()}<span>每周成就</span></label>
    </div>
    <div class="tdesc">可单选或同时勾选；均不勾选时不领取。仅在任务状态更新或更改选项时检测，不定时查询。</div>
  </div>`;
}

function bindAchievementOptions(id) {
  const root = $(`auto-${id}`);
  if (!root) return;
  const email = activeAccount;
  const body = root.querySelector(".auto-body");
  const inputs = [...body.querySelectorAll('input[type="checkbox"]')];
  inputs.forEach((input) => input.addEventListener("change", async () => {
    const account = ACCOUNTS[email];
    if (!account) return;
    const previous = { ...(account.params?.[id] || {}) };
    const selected = Object.fromEntries(inputs.map((entry) => [entry.value, entry.checked]));
    account.params = { ...account.params, [id]: { ...previous, ...selected } };
    inputs.forEach((entry) => { entry.disabled = true; });
    try {
      await api("/api/toggles", {
        account: email, toggles: account.toggles, params: { [id]: account.params[id] },
      });
      await refreshAccountStatus(email);
    } catch (error) {
      account.params = { ...account.params, [id]: previous };
      const restored = achievementCfg(email);
      inputs.forEach((entry) => { entry.checked = restored[entry.value]; });
      logTo(email, `保存成就选项失败：${error.message}`, "err");
    } finally {
      inputs.forEach((entry) => { entry.disabled = false; });
    }
  }));
}

function shopFreeEquipCfg(email = activeAccount) {
  const schemes = EQUIP_FILTER_SCHEMES_DATA;
  const fallbackId = schemes.find((scheme) => scheme.id === "plan-star-shop")?.id || schemes[0]?.id || "";
  const cfg = ACCOUNTS[email]?.params?.shop_free || {};
  const schemeId = schemes.some((scheme) => scheme.id === cfg.equipmentSchemeId)
    ? cfg.equipmentSchemeId : fallbackId;
  const storedScheme = cfg.equipmentScheme && cfg.equipmentScheme.id === schemeId
    ? cfg.equipmentScheme : null;
  return {
    legOn: !!cfg.equipmentEnabled,
    mode: cfg.equipmentMode === "auto" ? "auto" : "display",
    schemeId,
    scheme: storedScheme || schemes.find((scheme) => scheme.id === schemeId) || null,
  };
}

function setShopFreeEquipCfg(patch) {
  const a = activeAcc(); if (!a) return;
  const current = shopFreeEquipCfg();
  const nextSchemeId = patch.equipmentSchemeId || current.schemeId;
  const nextScheme = EQUIP_FILTER_SCHEMES_DATA.find((scheme) => scheme.id === nextSchemeId);
  const next = {
    ...a.params.shop_free, ...patch,
    equipmentSchemeId: nextSchemeId,
    equipmentScheme: nextScheme ? JSON.parse(JSON.stringify(nextScheme)) : null,
  };
  if (JSON.stringify(next) === JSON.stringify(a.params.shop_free)) return;
  a.params = { ...a.params, shop_free: next };
  syncToggles();
}

// 两个入口展示同一批未购商品，不依赖上一条日志，也不占用装备卡片的位置。
function renderShopHold() {
  const account = activeAcc();
  const hold = account?.nextClaims?.shop_free?.hold;
  document.querySelectorAll(".shop-hold").forEach(area => {
    area.classList.toggle("hidden", !hold);
    if (!hold) { area.replaceChildren(); return; }
    area.innerHTML = `<div><strong>已保留 ${filterEscape(hold.names)}</strong>
      <span>${filterEscape(hold.note)}</span></div>
      <button type="button" class="mini shop-hold-skip">跳过本次</button>`;
    const button = area.querySelector(".shop-hold-skip");
    button.disabled = !!account.shopReleasing;
    button.onclick = () => {
      if (activeAcc() === account && area.isConnected && account.nextClaims.shop_free?.hold === hold) {
        void releaseShopHold();
      }
    };
  });
}

async function releaseShopHold(wanted) {
  const email = activeAccount;
  const account = ACCOUNTS[email];
  const hold = account?.nextClaims?.shop_free?.hold;
  if (!hold || account.removing || account.refreshPending) return;
  if (account.shopReleasing) {
    if (wanted) account.shopReleaseWanted = wanted;
    return;
  }
  if (wanted && !hold.manualIds?.some(sid => !wanted.includes(sid))) return;
  const revision = account.stateRevision;
  const current = () => ACCOUNTS[email] === account && account.stateRevision === revision;
  account.shopReleasing = true;
  renderShopHold();
  try {
    const data = await api("/api/shop/release", {
      account:email, holdId:hold.id, wanted,
      shopRun: { epoch:account.inventoryTargetEpoch, revision }
    });
    if (!current() || data.cancelled) return;
    applyStatus(email, data.status, data.nextClaims);
    if (!wanted) logTo(email, "[秘密商店] 已跳过本次待购商品：" + filterEscape(hold.names));
  } catch (error) {
    if (current()) {
      logTo(email, "[秘密商店] " + filterEscape(error.message), "warn");
      void refreshAccountStatus(email);
    }
  } finally {
    account.shopReleasing = false;
    const latest = account.shopReleaseWanted;
    delete account.shopReleaseWanted;
    if (current() && email === activeAccount) {
      renderShopHold();
      if (latest) void releaseShopHold(latest);
    }
  }
}

function renderShopFreeOptions(id) {
  const equipCfg = shopFreeEquipCfg();
  return `<div class="shop-grid shop-free-grid">
    <div class="shop-left">
      <div class="shop-row col">
        <span class="shop-lbl">自动购买目标</span>
        ${renderShopBuyTargets(id, wantedIds())}
      </div>
      <div class="shop-row col shop-free-equip-options">
        <label class="bt-opt shop-free-equip-toggle">
          <input type="checkbox" class="free-equip-on" ${equipCfg.legOn ? "checked" : ""}>
          ${checkboxUIHTML()}
          <span>85级传说装备</span>
        </label>
        <div class="shop-free-equip-controls ${equipCfg.legOn ? "" : "hidden"}">
          <div class="shop-equip-scheme-wrap">
            ${dropdownHTML("shop-free-equip-scheme", starSourceSchemeOptions(), equipCfg.schemeId, "暂无筛选方案")}
          </div>
          <div class="shop-free-equip-modes" role="radiogroup" aria-label="85级传说装备处理方式">
            <label class="bt-opt"><input type="radio" name="shop-free-equip-mode-${id}" value="display" ${equipCfg.mode === "display" ? "checked" : ""}><span class="radio-box" aria-hidden="true"></span><span>仅显示</span></label>
            <label class="bt-opt"><input type="radio" name="shop-free-equip-mode-${id}" value="auto" ${equipCfg.mode === "auto" ? "checked" : ""}><span class="radio-box" aria-hidden="true"></span><span>自动购买</span></label>
          </div>
        </div>
      </div>
      <div class="shop-hold hidden" role="status"></div>
    </div>
    <div class="shop-right">
      <div class="card-area star-source-card-area shop-free-results" id="shop-free-results-${id}">
        ${freeShopResultHTML()}
      </div>
    </div>
  </div>`;
}

function bindShopFreeOptions(id) {
  const root = $(`auto-${id}`);
  if (!root) return;
  const body = root.querySelector(".auto-body");
  renderShopHold();
  bindShopBuyTargets(root, wantedIds, setWantedIds);
  const equipToggle = body.querySelector(".free-equip-on");
  const equipControls = body.querySelector(".shop-free-equip-controls");
  equipToggle?.addEventListener("change", () => {
    equipControls?.classList.toggle("hidden", !equipToggle.checked);
    setShopFreeEquipCfg({ equipmentEnabled: equipToggle.checked });
  });
  const schemeSlot = body.querySelector(".shop-free-equip-scheme");
  if (schemeSlot) bindDropdown(schemeSlot, (schemeId) => setShopFreeEquipCfg({ equipmentSchemeId: schemeId }));
  body.querySelectorAll('input[name^="shop-free-equip-mode-"]').forEach((input) => {
    input.addEventListener("change", () => {
      if (input.checked) setShopFreeEquipCfg({ equipmentMode: input.value });
    });
  });
  const previous = activeAcc()?.freeShopResult;
  if (previous?.id === id) renderFreeShopResult(id, previous);
}

const SHOP_FREE_TAG = "[秘密商店刷新(免费)]";

function freeShopResultHTML(state) {
  const cards = state?.legendaryMatches || [];
  if (!cards.length) {
    return `<div class="card-empty">
      <img class="star-source-empty-icon" src="/assets/ui/equipment.png" alt="">
      <div class="ce-text">命中筛选方案的<b>85级传说装备</b><br>会显示在这里</div>
    </div>`;
  }
  const cardStates = state.cardStates || {};
  return `<div class="shop-free-result-head"><span>命中筛选方案的85级传说装备</span><b>${cards.length} 件</b></div>
    <div class="shop-free-card-grid">${cards.map((card, cardIndex) => {
      const index = Number.isInteger(card.index) ? card.index : cardIndex;
      const status = cardStates[index] || "";
      const error = (state.cardErrors || {})[index];
      const label = status === "buying" ? "购买中…" : status === "bought" ? "已购买" : "购买";
      const tag = status === "bought" ? "buy" : "";
      return `<div class="shop-free-card-item">${equipCardHTML(card, tag)}
        <div class="shop-free-card-actions"><button type="button" class="btn primary shop-free-buy" data-shelf-index="${index}"${status === "buying" || status === "bought" ? " disabled" : ""}>${label}</button></div>
        ${error ? `<div class="shop-free-card-error">${filterEscape(error)}</div>` : ""}</div>`;
    }).join("")}</div>`;
}

function renderFreeShopResult(id, state, email = activeAccount) {
  const account = ACCOUNTS[email];
  if (account) account.freeShopResult = state ? { id, ...state } : null;
  if (email !== activeAccount) return;
  const area = $(`shop-free-results-${id}`);
  if (!area) return;
  area.classList.toggle("has-results", !!state?.legendaryMatches?.length);
  area.innerHTML = freeShopResultHTML(state);
  area.querySelectorAll(".shop-free-buy").forEach((button) => button.addEventListener("click", async () => {
    const shelfIndex = Number(button.dataset.shelfIndex);
    const current = account?.freeShopResult;
    if (!account || !Number.isInteger(shelfIndex) || !current?.legendaryMatches?.length) return;
    const cardStates = { ...(current.cardStates || {}), [shelfIndex]: "buying" };
    const cardErrors = { ...(current.cardErrors || {}) };
    delete cardErrors[shelfIndex];
    renderFreeShopResult(id, { ...current, cardStates, cardErrors }, email);
    try {
      const result = await api("/api/shop/buy", { account: email, index: shelfIndex,
        shopRun: { shelfId: current.shelfId, epoch: account.inventoryTargetEpoch, revision: account.stateRevision } });
      if (ACCOUNTS[email] !== account || account.freeShopResult?.shelfId !== current.shelfId) return;
      if (result.status) applyStatus(email, result.status, result.nextClaims);
      const latest = account.freeShopResult || current;
      const nextStates = { ...(latest.cardStates || {}) };
      const nextErrors = { ...(latest.cardErrors || {}) };
      if (result.ok) {
        nextStates[shelfIndex] = "bought";
        delete nextErrors[shelfIndex];
        logTo(email, `${SHOP_FREE_TAG} 已购买目标装备`, "ok");
      } else {
        delete nextStates[shelfIndex];
        nextErrors[shelfIndex] = result.detail || "购买失败";
        logTo(email, `${SHOP_FREE_TAG} ${nextErrors[shelfIndex]}`, "err");
      }
      renderFreeShopResult(id, { ...latest, cardStates: nextStates, cardErrors: nextErrors }, email);
    } catch (error) {
      if (ACCOUNTS[email] !== account || account.freeShopResult?.shelfId !== current.shelfId) return;
      const latest = account.freeShopResult || current;
      const nextStates = { ...(latest.cardStates || {}) };
      const nextErrors = { ...(latest.cardErrors || {}), [shelfIndex]: error.message };
      delete nextStates[shelfIndex];
      renderFreeShopResult(id, { ...latest, cardStates: nextStates, cardErrors: nextErrors }, email);
      logRequestFailure(email, `${SHOP_FREE_TAG} 购买出错`, error);
    }
  }));
}

function handleAutoTaskResult(result, prefix = "自动·", email = activeAccount, ts = null) {
  // 旧快照的日志仍然显示，但不能把已失效的货架重新放回购买区。
  if (result?.id === "shop_free" && result.stateRevision === ACCOUNTS[email]?.stateRevision
      && result.equipmentMode && Array.isArray(result.legendaryMatches)) {
    renderFreeShopResult("shop_free", result, email);
  }
  logResult(result, prefix, email, ts);
}

// ---------- 竞技场 NPC 展开页 ----------
// 10 个地狱级 NPC：名称 + 下次挑战时间/倒计时 + 勾选框，外加队伍下拉。
// 勾选与队伍存后端（ACCOUNTS[email].params.arena_npc），因为后台调度要用。
// 冷却只有"本工具扫荡过"的才知道（游戏快照区分不出难度，见后端 arena_state 注释），
// 未知的显示"可挑战"直接尝试。
function renderArenaBody(t) {
  return `<div class="arena-wrap">
    <div class="shop-row col">
      <span class="shop-lbl">出战队伍</span>
      <div class="dd-slot arena-team-slot"><div class="dd-loading">加载中…</div></div>
    </div>
    <label class="arena-row arena-all" id="arenaAll-${t.id}">
      <input type="checkbox" class="arena-pick-all">
      ${checkboxUIHTML()}
      <span class="arena-name">全选</span>
      <span class="arena-when arena-count"></span>
    </label>
    <div class="arena-list" id="arenaList-${t.id}">
      <div class="dd-loading">加载中…</div>
    </div>
  </div>`;
}

// 单个 NPC 行的档期文案（沿用自动任务面板的时间格式：绝对时刻在前、倒计时在括号内）
function arenaWhen(npc, flags = null) {
  if (npc.waiting) return { txt: npc.waiting, cls: "" };
  if (npc.waitingForLogin) return { txt: "等待登录同步刷新", cls: "" };
  const gate = Math.max(npc.nextMs || 0, npc.retryMs || 0);
  const diff = gate - Date.now();
  if (diff <= 0) {
    const waiting = flags == null ? npc.waitingForFlags : flags < 1;
    return waiting ? { txt: "等待旗帜恢复", cls: "" } : { txt: "可挑战", cls: "ready" };
  }
  const label = npc.retryMs && npc.retryMs >= (npc.nextMs || 0) ? "重试" : "下次挑战";
  return { txt: `${label}: ${fmtClock(gate)} (${fmtRemain(diff)})`, cls: "" };
}

function renderArenaList(taskId) {
  const box = $(`arenaList-${taskId}`);
  if (!box) return;
  const a = activeAcc();
  const st = (a && a.arena) || null;
  if (!st) return;
  const flags = resourceGaugeValue(a.resourceGauges?.flag || a.status?.flag || {},
    Date.now(), a.connection?.connected !== false, true).current;
  box.innerHTML = st.npcs
    .map((n) => {
      const w = arenaWhen(n, flags);
      return `<label class="arena-row ${n.picked ? "on" : ""}" data-n="${n.n}">
        <input type="checkbox" class="arena-pick" ${n.picked ? "checked" : ""}>
        ${checkboxUIHTML()}
        <span class="arena-name"><span class="arena-tier">地狱级 · </span>${n.name}</span>
        <span class="arena-when ${w.cls}">${w.txt}</span>
      </label>`;
    })
    .join("");
  box.querySelectorAll(".arena-pick").forEach((cb) =>
    cb.addEventListener("change", () => {
      const row = cb.closest(".arena-row");
      row.classList.toggle("on", cb.checked);
      saveArenaPicks(taskId);
    })
  );
  syncArenaAll(taskId);
}

// 全选行：勾选数 = 0/部分/全部 三态（部分用 indeterminate 表达）
function syncArenaAll(taskId) {
  const all = $(`arenaAll-${taskId}`);
  if (!all) return;
  const boxes = [...document.querySelectorAll(`#arenaList-${taskId} .arena-pick`)];
  const on = boxes.filter((b) => b.checked).length;
  const cb = all.querySelector(".arena-pick-all");
  cb.checked = boxes.length > 0 && on === boxes.length;
  cb.indeterminate = on > 0 && on < boxes.length;
  all.classList.toggle("on", cb.checked);
  all.classList.toggle("part", cb.indeterminate);
  const cnt = all.querySelector(".arena-count");
  if (cnt) cnt.textContent = boxes.length ? `已选 ${on}/${boxes.length}` : "";
}

function bindArenaAll(taskId) {
  const all = $(`arenaAll-${taskId}`);
  if (!all) return;
  const cb = all.querySelector(".arena-pick-all");
  cb.addEventListener("change", () => {
    // indeterminate（部分选中）时点一下当作"全选"，符合直觉
    const target = cb.indeterminate ? true : cb.checked;
    document.querySelectorAll(`#arenaList-${taskId} .arena-row`).forEach((row) => {
      const box = row.querySelector(".arena-pick");
      box.checked = target;
      row.classList.toggle("on", target);
    });
    syncArenaAll(taskId);
    saveArenaPicks(taskId);
  });
}

async function saveArenaPicks(taskId) {
  const email = activeAccount;
  const a = ACCOUNTS[email];
  if (!a) return;
  const picked = [...document.querySelectorAll(`#arenaList-${taskId} .arena-pick:checked`)]
    .map((cb) => parseInt(cb.closest(".arena-row").dataset.n));
  const teamId = (a.arena && a.arena.teamId) || "0";
  try {
    const st = await api("/api/arena/config", { account: email, picked, teamId });
    applyArenaConfig(email, st);
    // 后端保存勾选时会唤醒调度线程立刻开打（notify_config_changed），但日志轮询是
    // 每 8s 一次。开关已打开且确实勾了东西时，提前拉一次日志，让结果马上可见。
    if (picked.length && getToggles()[taskId]) setTimeout(pollAutoLogs, 700);
  } catch (e) {
    logTo(email, `保存竞技场勾选失败：${e.message}`, "err");
  }
}

// 把 /api/arena/config 的返回写回内存态。
// ⚠️ 必须同时更新 params 副本：勾选是存在 params.arena_npc 里的，而 syncToggles()
// 会把 a.params 整份 POST 给 /api/toggles。以前不更新，用户一拨开关就把刚存的勾选
// 用陈旧副本盖掉了（后端也已改成按 key 合并，两侧都堵上）。
function applyArenaConfig(email, st) {
  const a = ACCOUNTS[email];
  if (!a || !st) return;
  a.arena = { npcs: st.npcs, teamId: st.teamId, teams: st.teams };
  if (st.params) a.params = st.params;
}

// 拉 NPC 清单 + 队伍 + 冷却。返回是否成功（供调用方决定要不要盖"已加载"戳）。
async function loadArenaOptions(taskId) {
  const email = activeAccount;
  const root = $(`auto-${taskId}`);
  if (!root || !email) return false;
  const teamSlot = root.querySelector(".arena-team-slot");
  try {
    // 切回账号时复用已读取的队伍和 NPC 列表，避免无意义的重复查询。
    const st = ACCOUNTS[email]?.arena || await api(`/api/arena/options`);
    if (activeAccount !== email || !ACCOUNTS[email] || !root.isConnected) return false;
    ACCOUNTS[email].arena = st;
    const teamOpts = (st.teams || []).length
      ? st.teams.map((x) => ({ val: x.id, label: x.name }))
      : [{ val: "", label: "（无已保存的队伍）" }];
    const cur = st.teamId && st.teams.some((x) => x.id === st.teamId) ? st.teamId : teamOpts[0].val;
    teamSlot.innerHTML = dropdownHTML("arena-team", teamOpts, cur);
    bindArenaAll(taskId);
    bindDropdown(teamSlot.querySelector(".dropdown"), async (v) => {
      const a = ACCOUNTS[email];
      if (a && a.arena) a.arena.teamId = v;
      try {
        const s2 = await api("/api/arena/config", { account: email, teamId: v });
        applyArenaConfig(email, s2);
      } catch (e) { logTo(email, `保存竞技场队伍失败：${e.message}`, "err"); }
    });
    renderArenaList(taskId);
    return true;
  } catch (e) {
    if (activeAccount !== email || !root.isConnected) return false;
    teamSlot.innerHTML = `<div class="dd-loading err">加载失败</div>`;
    const list = $(`arenaList-${taskId}`);
    if (list) list.innerHTML = `<div class="dd-loading err">加载失败：${e.message}</div>`;
    return false;
  }
}

function bindArenaWidget(id) {
  const root = $(`auto-${id}`);
  if (!root) return;
  const body = root.querySelector(".auto-body");
  const btn = root.querySelector(".arena-toggle");
  bindAccountPanel(btn, body, `auto:${id}`, { onOpen: async () => {
    if (!root.dataset.loaded) {
      // 只有加载成功才盖"已加载"戳——否则一次失败(未登录/网络抖动)会把面板永久
      // 钉在"加载失败"上，用户重新展开也不再重试。
      if (await loadArenaOptions(id)) root.dataset.loaded = "1";
    }
  }, onRestore: async () => {
    if (ACCOUNTS[activeAccount]?.arena && !root.dataset.loaded) {
      if (await loadArenaOptions(id)) root.dataset.loaded = "1";
    }
  }});
}

// 组装 params：给需要购买目标的任务塞 wanted
function toggleParams(ids) {
  const p = {};
  ids.forEach((id) => {
    const meta = TOGGLE_TASKS.find((x) => x.id === id);
    if (meta?.ui === "achievement") p[id] = achievementCfg();
    if (meta && meta.wantsBuyTargets) {
      const equipCfg = shopFreeEquipCfg();
      const scheme = equipCfg.scheme;
      p[id] = {
        wanted: wantedIds(),
        equipmentScheme: equipCfg.legOn ? (scheme ? JSON.parse(JSON.stringify(scheme)) : null) : null,
        equipmentMode: equipCfg.mode,
      };
    }
  });
  return p;
}

// 执行指定 toggle 任务集（ids 为空则不发请求）
// quiet=true 时静默"未到时间/未满"的跳过项（skipped），只输出真正领到的——
// 供每小时巡检用，避免每次刷一堆"还需 N 小时，跳过"的噪音。
async function runToggleTasks(ids, prefix = "自动·", quiet = false) {
  if (!ids || !ids.length) return;
  // 竞技场和兑换码由后端逐项写日志，运行期间持续拉取已完成的结果。
  const streamsResults = ids.includes("arena_npc") || ids.includes("redeem_code") || ids.includes('activity_vote') || ids.includes('activity_store') || ids.includes('anniversary');
  const liveLogTimer = streamsResults ? setInterval(pollAutoLogs, 700) : null;
  try {
    const { results } = await api("/api/tasks/auto", { taskIds: ids, params: toggleParams(ids) });
    results.forEach((r) => {
      if (quiet && r.skipped) return;
      if (r.liveLogged) return;
      handleAutoTaskResult(r, prefix);
    });
  } catch (e) {
    logRequestFailure(activeAccount, "自动任务执行失败", e);
  } finally {
    if (liveLogTimer) {
      clearInterval(liveLogTimer);
      await pollAutoLogs();
    }
  }
}

// 开关变化：更新当前账号缓存 → 同步后端（后台调度据此执行）；开启时立即跑一次该任务。
// quiet=true：未到点而跳过的不记日志（只有真发了请求领到东西才记）。
function onToggleChange(id, on) {
  const a = activeAcc(); if (!a) return;
  a.toggles = { ...a.toggles, [id]: on };
  if (id === "auto_claim_mail" || id === "friend_support" || id === "shop_free" || id === "redeem_code") {
    const email = activeAccount;
    if (!on) renderNextClaims(id);
    void syncToggles().then(() => refreshAccountStatus(email));
    return;
  }
  syncToggles();
  if (on) {
    runToggleTasks([id], "开关·", true).then(() => refreshStatus(true));
  }
}

// 已开启的 toggle 任务 id（当前账号）
function enabledToggleIds() {
  const t = getToggles();
  return Object.keys(t).filter((k) => t[k]);
}

const clampCount = (v) => Math.min(999, Math.max(1, parseInt(v) || 1));

// 手动任务面板：普通任务=自带启动按钮的行；自定义 UI 任务(shop/sweep)=各自控件
function renderManualCard(t) {
  if (t.ui === "mail") return renderMailboxWidget(t);
  if (t.ui === "shop") return renderShopWidget(t);
  if (t.ui === "starshop") return renderStarSourceShopWidget(t);
  if (t.ui === "customizedequip") return renderCustomizedEquipWidget(t);
  if (t.ui === "sweep") return renderSweepWidget(t);
  if (t.ui === "main_story") return renderMainStoryWidget(t);
  if (t.ui === "activity") return renderActivityWidget(t);
  if (t.ui === "abyss") return renderAbyssWidget(t);
  if (t.ui === "storebuy") return renderStoreWidget(t);
  // 普通任务：名称+描述在左，启动按钮在右（不再多选+统一执行）
  return `<div class="task-row">
    <div class="ticon">${taskIconHTML(t.id)}</div>
    <div class="tinfo"><div class="tname">${t.name}</div><div class="tdesc">${t.desc}</div></div>
    <div class="tstate" id="ts-${t.id}"></div>
    <button type="button" class="mini task-run" data-id="${t.id}">启动</button>
  </div>`;
}

function renderMailboxWidget(t) {
  return `<div class="shop-widget story-options-layout mailbox-widget" id="mailbox-claim_mail" data-id="${t.id}">
    <div class="shop-head">
      <div class="ticon">${taskIconHTML(t.id)}</div>
      <div class="tinfo"><div class="tname">${t.name}</div><div class="tdesc">${t.desc}</div></div>
      <button type="button" class="mini shop-toggle" aria-controls="mailbox-options">选项 ▸</button>
    </div>
    <div class="shop-body hidden" id="mailbox-options">
      <div class="mailbox-toolbar">
        <div class="mailbox-feedback" role="status"></div>
        <button type="button" class="mini mailbox-retry hidden">同步失败 · 重试</button>
        <button type="button" class="mini mailbox-sort">
          <span>最新在前</span><svg viewBox="0 0 24 24" aria-hidden="true"><use href="#ui-arrow-left"></use></svg>
        </button>
      </div>
      <div class="mailbox-list"></div>
      <div class="story-panel-actions"><button type="button" class="btn primary mailbox-claim" disabled>一键领取</button></div>
    </div>
  </div>`;
}

function bindMailboxWidget(root) {
  const email = activeAccount;
  const account = ACCOUNTS[email];
  const body = root.querySelector(".shop-body");
  const list = root.querySelector(".mailbox-list");
  const feedback = root.querySelector(".mailbox-feedback");
  const retry = root.querySelector(".mailbox-retry");
  const sort = root.querySelector(".mailbox-sort");
  const claim = root.querySelector(".mailbox-claim");
  const options = root.querySelector(".shop-toggle");
  const cache = accountOptionCache("mailbox", email) || {
    data: null, pending: null, claiming: null, error: "", lastReadRevision: null, oldestFirst: false,
  };
  setAccountOptionCache("mailbox", cache, email);
  const isCurrent = () => activeAccount === email && ACCOUNTS[email] === account && root.isConnected;
  let renderedData = null;
  let renderedCount = -1;
  let renderedOrder, renderedDisabled, renderedClaim;
  const render = () => {
    if (!isCurrent()) return;
    const now = Date.now();
    const rows = (cache.data?.mails || []).filter(mail => mail.expiryMs == null || mail.expiryMs > now);
    const disabled = account.connection?.connected === false || !!cache.pending || !!cache.claiming;
    const changed = renderedData !== cache.data || renderedCount !== rows.length || renderedOrder !== cache.oldestFirst;
    if (changed) {
      renderedData = cache.data;
      renderedCount = rows.length;
      renderedOrder = cache.oldestFirst;
      const order = cache.oldestFirst ? "最早在前" : "最新在前";
      sort.querySelector("span").textContent = order;
      sort.classList.toggle("asc", cache.oldestFirst);
      sort.title = `按发件时间排序，当前${order}，点击切换`;
      sort.setAttribute("aria-label", sort.title);
      sort.disabled = rows.length < 2;
      rows.sort((a, b) => cache.oldestFirst ? a.sentMs - b.sentMs : b.sentMs - a.sentMs);
      list.innerHTML = rows.map((mail, index) => {
        const rewards = (mail.items || []).map(item => `<span class="mailbox-reward" title="${filterEscape(item.name)}">
          <img src="${filterEscape(itemIcon(item.id))}" alt="" loading="lazy"><span>${filterEscape(item.name)} ×${fmtNum(item.count)}</span>
        </span>`).join("");
        const expiry = mail.expiryMs == null ? "有效期未知" : `有效期至 ${fmtClock(mail.expiryMs)}`;
        const message = filterEscape(mail.message);
        return `<div class="mailbox-row">
          <div class="mailbox-row-head"><strong id="mailbox-message-${index}" title="${message}">${message}</strong><small class="mailbox-expiry tdesc">${expiry}</small></div>
          <div class="mailbox-row-bottom"><div class="mailbox-rewards">${rewards}</div>
            <button type="button" class="mini mailbox-state" data-mail-id="${filterEscape(mail.id)}" title="领取该邮件" aria-describedby="mailbox-message-${index}">待领取</button>
          </div>
        </div>`;
      }).join("");
    }
    if (changed || renderedDisabled !== disabled || renderedClaim !== cache.claiming) {
      renderedDisabled = disabled;
      renderedClaim = cache.claiming;
      list.querySelectorAll(".mailbox-state").forEach(button => {
        const receiving = cache.claiming?.mailId === button.dataset.mailId;
        button.disabled = disabled;
        button.setAttribute("aria-busy", String(receiving));
        button.textContent = receiving ? "领取中" : "待领取";
      });
    }
    let status = "";
    if (cache.pending && !cache.claiming) status = cache.data ? "正在同步邮箱…" : "加载中…";
    else if (!cache.error && cache.data) status = rows.length ? `待领取 ${rows.length} 封` : "暂无待领取邮件";
    if (feedback.textContent !== status) feedback.textContent = status;
    retry.classList.toggle("hidden", !cache.error || !!cache.pending);
    retry.disabled = !!cache.claiming;
    retry.title = cache.error;
    claim.disabled = disabled || !rows.length;
    const label = cache.claiming?.mailId === null ? "领取中…" : "一键领取";
    if (claim.textContent !== label) claim.textContent = label;
  };
  const load = (refresh = false) => {
    if (cache.pending) return cache.pending;
    if (refresh && cache.claiming) return;
    cache.error = "";
    cache.pending = (async () => {
      try {
        const query = `/api/mail/options?account=${encodeURIComponent(email)}`;
        if (refresh && !cache.data) {
          cache.data = await api(query);
          render();
        }
        const data = await api(query + (refresh ? "&refresh=1" : ""));
        cache.data = data;
        cache.error = data.refreshError || "";
      } catch (error) {
        cache.error = error.message || "邮箱加载失败";
      } finally {
        cache.pending = null;
        root._renderMailbox?.();
        if (activeAccount === email && ACCOUNTS[email] === account) {
          const current = $("mailbox-claim_mail");
          if (current !== root) current?._renderMailbox?.();
        }
      }
    })();
    render();
    return cache.pending;
  };
  root._renderMailbox = render;
  root._updateMailbox = revision => {
    if (!isCurrent() || body.classList.contains("hidden")) return;
    if (!cache.pending && !cache.claiming && cache.data?.revision !== revision
        && cache.lastReadRevision !== revision) {
      cache.lastReadRevision = revision;
      void load(false);
    } else render();
  };
  bindAccountPanel(options, body, accountPanelKey(root, "manual"), {
    onOpen: () => load(true),
    onRestore: render,
  });
  retry.addEventListener("click", () => void load(true));
  sort.addEventListener("click", () => {
    cache.oldestFirst = !cache.oldestFirst;
    render();
    list.scrollTop = 0;
  });
  const receive = async mailId => {
    if (!isCurrent() || cache.claiming || cache.pending || account.connection?.connected === false) return;
    cache.claiming = { mailId };
    render();
    try {
      const params = mailId === null ? {} : { claim_mail: { mailId } };
      const { results } = await api("/api/tasks/run", { account: email, taskIds: ["claim_mail"], params });
      if (ACCOUNTS[email] !== account) return;
      const result = results?.[0] || { ok: false, detail: "无返回", name: "邮件领取" };
      logResult(result, "", email);
      await load(false);
      if (ACCOUNTS[email] === account) void refreshAccountStatus(email);
    } catch (error) {
      if (ACCOUNTS[email] !== account) return;
      logRequestFailure(email, "领取邮件失败", error);
      await load(false);
    } finally {
      cache.claiming = null;
      if (activeAccount === email && ACCOUNTS[email] === account) $("mailbox-claim_mail")?._renderMailbox?.();
    }
  };
  claim.addEventListener("click", () => void receive(null));
  list.addEventListener("click", event => {
    const button = event.target.closest(".mailbox-state");
    if (button?.dataset.mailId && !button.disabled) void receive(button.dataset.mailId);
  });
  render();
}

function renderMainStoryWidget(t) {
  return `<div class="shop-widget sweep-host story-options-layout main-story-widget" id="main_story">
    <div class="shop-head">
      <div class="ticon">${taskIconHTML(t.id)}</div>
      <div class="tinfo"><div class="tname">${t.name}</div><div class="tdesc">${t.desc}</div></div>
      <button type="button" class="mini shop-toggle" aria-controls="main-story-options">选项 ▸</button>
    </div>
    <div class="shop-body hidden" id="main-story-options">
      <div class="settings-row">
        <div class="settings-row-copy"><b>当前关卡</b></div>
        <div class="settings-row-content main-story-stage-content" aria-live="polite">
          <div class="main-story-stage">—</div>
          <div class="main-story-stage-feedback dd-loading hidden">检测中…</div>
          <button type="button" class="main-story-stage-feedback act-options-retry hidden">加载失败 · 重试</button>
        </div>
      </div>
      <div class="settings-row">
        <div class="settings-row-copy" id="main-story-team-label"><b>队伍</b></div>
        <div class="settings-row-content dd-slot main-story-team" role="group" aria-labelledby="main-story-team-label">
          <div class="dd-loading">等待加载</div>
        </div>
      </div>
      <div class="settings-row">
        <div class="settings-row-copy" id="main-story-support-label"><b>助战好友</b></div>
        <div class="settings-row-content" role="group" aria-labelledby="main-story-support-label">
          ${supportSelectionHTML("main-story")}
        </div>
      </div>
      <div class="settings-row">
        <div class="settings-row-copy" id="main-story-side-label"><b>清理支线关卡</b></div>
        <label class="target-score-toggle main-story-side-toggle">
          <input type="checkbox" role="switch" class="main-story-side" aria-labelledby="main-story-side-label">
          <span class="target-score-switch" aria-hidden="true"></span>
        </label>
      </div>
      <div class="settings-row">
        <div class="settings-row-copy" id="main-story-replay-label"><b>清理未三星关卡</b></div>
        <label class="target-score-toggle">
          <input type="checkbox" role="switch" class="main-story-replay" aria-labelledby="main-story-replay-label">
          <span class="target-score-switch" aria-hidden="true"></span>
        </label>
      </div>
      <div class="settings-row">
        <div class="settings-row-copy" id="main-story-sale-label"><b>装备自动分解</b></div>
        <label class="target-score-toggle">
          <input type="checkbox" role="switch" class="auto-equipment-sale" aria-labelledby="main-story-sale-label">
          <span class="target-score-switch" aria-hidden="true"></span>
        </label>
      </div>
      <div class="story-panel-actions">
        <div class="abyss-actions main-story-buttons">
          <button type="button" class="btn abyss-rewards main-story-rewards" disabled><svg viewBox="0 0 24 24" aria-hidden="true"><use href="#ui-gift"></use></svg><span>奖励领取</span></button>
          <button type="button" class="btn primary main-story-start" disabled>▶ 开始推关</button>
        </div>
      </div>
      <div class="main-story-battle abyss-battle-progress hidden" aria-label="主线战斗进度"></div>
    </div>
  </div>`;
}

function bindMainStoryWidget(root) {
  const email = activeAccount;
  const key = `ark_main_story_support::${email}`;
  const teamKey = `ark_main_story_team::${email}`;
  const sideKey = `ark_main_story_side::${email}`;
  const replayKey = `ark_main_story_replay_incomplete::${email}`;
  const saleKey = `ark_main_story_auto_sale::${email}`;
  const stage = root.querySelector(".main-story-stage");
  const detecting = root.querySelector(".main-story-stage-feedback.dd-loading");
  const retry = root.querySelector(".main-story-stage-feedback.act-options-retry");
  const team = root.querySelector(".main-story-team");
  const support = root.querySelector(".support-open");
  const sideToggle = root.querySelector(".main-story-side");
  const replayToggle = root.querySelector(".main-story-replay");
  const saleToggle = root.querySelector(".auto-equipment-sale");
  const button = root.querySelector(".main-story-start");
  const rewards = root.querySelector(".main-story-rewards");
  const battleHost = root.querySelector(".main-story-battle");
  const toggle = root.querySelector(".shop-toggle");
  const body = root.querySelector(".shop-body");
  const route = "/api/main-story";
  const isCurrent = () => activeAccount === email && root.isConnected;
  let includeSide = frontendStorageGet(sideKey) !== "0";
  let replayIncomplete = frontendStorageGet(replayKey) !== "0";
  const optionParams = () => new URLSearchParams({
    account: email, includeSide: includeSide ? "1" : "0", replayIncomplete: replayIncomplete ? "1" : "0",
  }).toString();
  const cached = accountOptionCache("mainStoryOptions", email);
  let options = cached?.data;
  let optionsStale = cached?.query !== optionParams();
  const live = accountOptionCache("mainStoryLive", email);
  let teamId = frontendStorageGet(teamKey) || "";
  let pendingLoad;
  let runPending = false;
  let running = live?.running ?? !!options?.running;
  let liveStage = live?.stage;
  let stopping = false;
  let loadError = false;
  let selection = {};
  sideToggle.checked = includeSide;
  replayToggle.checked = replayIncomplete;
  saleToggle.checked = frontendStorageGet(saleKey) === "1";
  saleToggle.addEventListener("change", () => frontendStorageSet(saleKey, saleToggle.checked ? "1" : "0"));
  try { selection = JSON.parse(frontendStorageGet(key)) || {}; } catch { /* 旧配置损坏时使用默认项 */ }
  const supportPicker = bindSupportPicker(root, () => selection, value => {
    selection = value;
    frontendStorageSet(key, JSON.stringify(value));
  });
  const report = (message, tone) => {
    if (activeAccount === email && message) showMessageToast(message, tone);
  };
  const canStart = () => !pendingLoad && !optionsStale && !loadError
    && !!(options?.stage && teamId && !options.pending);
  const renderState = () => {
    const rewarding = !!accountOptionCache("mainStoryRewarding", email);
    const busy = runPending || running || rewarding;
    const starting = runPending && !running;
    const selected = (running && liveStage) || options?.stage;
    if (!running && options?.pending) stage.textContent = "战斗结算待同步";
    else if (selected) stage.textContent = `${selected.name}${selected.replay ? " · 补三星" : ""}`;
    else stage.textContent = options?.detail || (pendingLoad || loadError ? "" : "—");
    detecting.classList.toggle("hidden", running || !pendingLoad);
    retry.classList.toggle("hidden", running || !!pendingLoad || !loadError);
    retry.textContent = options ? "更新失败 · 重试" : "加载失败 · 重试";
    retry.disabled = busy;
    button.classList.toggle("task-stop-button", running);
    button.disabled = rewarding || (running ? stopping : starting || !canStart());
    button.textContent = starting ? "启动中…" : running ? (stopping ? "停止中…" : "停止") : "▶ 开始推关";
    rewards.disabled = busy || !email;
    rewards.querySelector("span").textContent = rewarding ? "领取中…" : "奖励领取";
    const dropdown = team.querySelector(".dd-btn");
    if (dropdown) dropdown.disabled = busy || !teamId;
    support.disabled = busy;
    sideToggle.disabled = busy || !!pendingLoad;
    replayToggle.disabled = busy || !!pendingLoad;
    saleToggle.disabled = busy;
  };
  root._renderMainStoryState = renderState;
  const install = (data, nextRunning = !!data.running) => {
    if (!isCurrent()) return;
    const oldTeams = options?.teams;
    options = data;
    running = nextRunning;
    supportPicker.installFavorites(data.supportFavorites || []);
    if (!running) {
      stopping = false;
      renderStoryBattle(battleHost, null);
    }
    if (!team.querySelector(".dropdown") || JSON.stringify(oldTeams) !== JSON.stringify(data.teams)) {
      const teams = (data.teams || []).map(entry => ({ val: entry.id, label: filterEscape(entry.name) }));
      teamId = teams.some(entry => entry.val === teamId) ? teamId : (teams[0]?.val || "");
      team.innerHTML = dropdownHTML("main-story-picker", teams, teamId, "没有可用队伍");
      bindDropdown(team.querySelector(".dropdown"), value => {
        teamId = value;
        frontendStorageSet(teamKey, value);
        renderState();
      });
    }
    renderState();
  };
  const load = () => {
    if (!isCurrent() || pendingLoad) return pendingLoad;
    optionsStale = false;
    const query = optionParams();
    const requestedLive = accountOptionCache("mainStoryLive", email);
    pendingLoad = api(`${route}/options?${query}`)
      .then(data => {
        if (!isCurrent() || optionsStale) return;
        setAccountOptionCache("mainStoryOptions", { query, data }, email);
        loadError = false;
        const liveChanged = requestedLive !== accountOptionCache("mainStoryLive", email);
        install(data, liveChanged ? running : !!data.running);
      })
      .catch(error => {
        if (!isCurrent() || optionsStale) return;
        loadError = true;
        logRequestFailure(email, "[主线关卡] 检测关卡失败", error);
      })
      .finally(() => {
        pendingLoad = null;
        if (!isCurrent()) return;
        if (optionsStale && !body.classList.contains("hidden")) void load();
        else renderState();
      });
    renderState();
    return pendingLoad;
  };
  const refreshOptions = () => {
    if (!isCurrent()) return;
    optionsStale = true;
    if (!body.classList.contains("hidden")) return load();
  };
  root._refreshMainStoryOptions = refreshOptions;
  retry.addEventListener("click", load);
  root._syncMainStoryProgress = ({ running: next, battle, stage: nextStage }) => {
    if (!isCurrent()) return;
    renderStoryBattle(battleHost, next ? battle : null, battle?.stageName);
    if (next === running && nextStage?.id === liveStage?.id && nextStage?.replay === liveStage?.replay) return;
    const wasRunning = running;
    running = next;
    liveStage = nextStage;
    if (wasRunning && !next && !runPending) {
      stopping = false;
      void refreshOptions();
    }
    renderState();
  };
  if (options) install(options, running);
  else renderState();
  if (live) root._syncMainStoryProgress(live);
  const changeStageOptions = () => {
    if (runPending || running) {
      sideToggle.checked = includeSide;
      replayToggle.checked = replayIncomplete;
      return;
    }
    includeSide = sideToggle.checked;
    replayIncomplete = replayToggle.checked;
    frontendStorageSet(sideKey, includeSide ? "1" : "0");
    frontendStorageSet(replayKey, replayIncomplete ? "1" : "0");
    void refreshOptions();
  };
  sideToggle.addEventListener("change", changeStageOptions);
  replayToggle.addEventListener("change", changeStageOptions);
  rewards.addEventListener("click", async () => {
    if (!isCurrent() || rewards.disabled) return;
    setAccountOptionCache("mainStoryRewarding", true, email);
    renderState();
    try {
      const result = await api(`${route}/rewards`, { account: email });
      if (result.status) applyStatus(email, result.status, result.nextClaims);
      report(result.detail, result.skipped ? "info" : result.ok ? "ok" : "err");
      logResult({ ...result, name: "主线奖励" }, "", email);
    } catch (error) {
      const detail = requestFailure("主线奖励领取失败", error);
      logTo(email, filterEscape(detail), "err");
      report(detail, "err");
    } finally {
      setAccountOptionCache("mainStoryRewarding", null, email);
      if (email === activeAccount) $(root.id)?._renderMainStoryState?.();
    }
  });
  button.addEventListener("click", async () => {
    if (!isCurrent() || accountOptionCache("mainStoryRewarding", email)) return;
    if (running) {
      if (stopping) return;
      stopping = true;
      renderState();
      try {
        const result = await api(`${route}/cancel`, { account: email });
        if (!result.running) {
          stopping = false;
          await refreshOptions();
        }
      } catch (error) {
        stopping = false;
        logTo(email, error.message, "err");
        report(error.message, "err");
        if (isCurrent()) renderState();
      }
      return;
    }
    if (runPending || !canStart()) return;
    runPending = true;
    const status = taskLog.start(email, "主线自动推关");
    applyMainStoryProgress(email, false, null);
    renderState();
    try {
      const result = await api(`${route}/run`, {
        account: email, teamId, supportCuid: selection.cuid || null, includeSide, replayIncomplete,
        ...(saleToggle.checked && {saleRule: saleRule(email)}),
      });
      if (result.status) applyStatus(email, result.status, result.nextClaims);
      const tone = result.ok ? "ok" : "warn";
      logStorySummary(email, "主线关卡", result);
      report(result.detail, tone);
    } catch (error) {
      logStageSummary(email, "主线关卡", error.message, "err", true);
      report(error.message, "err");
    } finally {
      status.finish();
      applyMainStoryProgress(email, false, null);
      runPending = false;
      if (isCurrent()) {
        void refreshOptions();
      } else {
        setAccountOptionCache("mainStoryOptions", null, email);
        reloadMainStoryAfterStateSync(email);
      }
    }
  });
  bindAccountPanel(toggle, body, `manual:${root.id}`, {
    onOpen: () => { void load(); supportPicker.preload(); },
    onRestore: () => { supportPicker.resume(); return load(); },
  });
}

function applyMainStoryProgress(email, running, battle, stage = null) {
  const live = { running, battle: running ? battle : null, stage: running ? stage : null };
  setAccountOptionCache("mainStoryLive", live, email);
  if (email === activeAccount) $("main_story")?._syncMainStoryProgress?.(live);
}

function reloadMainStoryAfterStateSync(email) {
  if (email !== activeAccount) {
    setAccountOptionCache("mainStoryOptions", null, email);
    return;
  }
  void $("main_story")?._refreshMainStoryOptions?.();
}

function renderManualPanel(tasks) {
  const rendered = [];
  $("taskList").innerHTML = tasks.map(t => {
    try {
      const html = renderManualCard(t);
      rendered.push(t);
      return html;
    } catch (error) {
      console.error("主动任务卡片加载失败", t.id, error);
      return `<div class="task-row"><div class="tinfo"><div class="tname">${filterEscape(t.name)}</div>
        <div class="tdesc">卡片加载失败，请刷新页面</div></div></div>`;
    }
  }).join("");
  // 所有标准主动任务卡片统一绑定展开状态；功能 bind 只负责专属交互和选项加载。
  bindStandardAccountPanels($("taskList"), "manual");
  const mailbox = $("mailbox-claim_mail");
  if (mailbox) bindMailboxWidget(mailbox);
  const mainStory = $("main_story");
  if (mainStory) bindMainStoryWidget(mainStory);
  document.querySelectorAll("#taskList .task-run").forEach((b) =>
    b.addEventListener("click", () => runSingleTask(b.dataset.id, b))
  );
  rendered.forEach((t) => {
    if (t.ui === "shop") bindShopWidget(t.id);
    if (t.ui === "starshop") bindStarSourceShopWidget(t.id);
    if (t.ui === "customizedequip") bindCustomizedEquipWidget(t.id);
    if (t.ui === "sweep") bindSweepWidget(t.id);
    if (t.ui === "activity") bindActivityWidget(t.id);
    if (t.ui === "abyss") bindAbyssWidget(t.id);
    if (t.ui === "storebuy") bindStoreWidget(t.id);
  });
}

// 单个普通任务：点自己的按钮直接执行
async function runSingleTask(id, btn) {
  const meta = TASKS.find((x) => x.id === id) || {};
  const params = {};
  if (meta.wantsBuyTargets) params.wanted = wantedIds();
  const state = $(`ts-${id}`);
  btn.disabled = true; btn.textContent = "运行中…";
  if (state) { state.textContent = "运行中"; state.className = "tstate run"; }
  try {
    const { results } = await api("/api/tasks/run", { taskIds: [id], params: { [id]: params } });
    const r = results[0] || { ok: false, detail: "无返回" };
    if (state) { state.textContent = r.ok ? "✓ 完成" : "✗ 失败"; state.className = "tstate " + (r.ok ? "ok" : "err"); }
    logResult(r);
    refreshStatus();
  } catch (e) {
    logRequestFailure(activeAccount, "执行出错", e);
    if (state) { state.textContent = "✗ 失败"; state.className = "tstate err"; }
  } finally {
    btn.disabled = false; btn.textContent = "启动";
  }
}

// ---------- 秘密商店刷新(钻石) 自定义控件 ----------
// 配置按账号命名空间（不同账号刷商店偏好独立）
const SHOP_LS = "ark_shop_diamond_cfg";  // {count, wantedIds:[StaticID], legOn, schemeId}
const shopLsKey = () => `${SHOP_LS}::${activeAccount || "_"}`;
// 缺省全选：从后端下发的目标表推导，别再写死 key 列表
// （后端加/改目标项时这里会自动跟上，不会悄悄漏掉新项）
function getShopCfg() {
  const schemes = EQUIP_FILTER_SCHEMES_DATA;
  const fallbackId = schemes.find((scheme) => scheme.id === "plan-star-shop")?.id || schemes[0]?.id || "";
  try {
    const v = JSON.parse(frontendStorageGet(shopLsKey())) || {};
    return {
      count: v.count || 10,
      // 旧版 wanted 保存目标 key；首次读取时展开为 ID，旧芯片选项仍表示全部部位。
      wantedIds: Array.isArray(v.wantedIds) ? v.wantedIds.map(String)
        : Array.isArray(v.wanted) ? BUY_TARGETS.filter((target) => v.wanted.includes(target.key)).flatMap((target) => target.ids)
        : defaultShopWantedIds(),
      legOn: !!v.legOn,
      schemeId: schemes.some((scheme) => scheme.id === v.schemeId) ? v.schemeId : fallbackId,
    };
  } catch {
    return { count: 10, wantedIds: defaultShopWantedIds(), legOn: false, schemeId: fallbackId };
  }
}
function setShopCfg(patch) {
  frontendStorageSet(shopLsKey(), JSON.stringify({ ...getShopCfg(), ...patch }));
}
function shopWantedIds() {
  return getShopCfg().wantedIds;
}

function renderShopWidget(t) {
  const cfg = getShopCfg();
  return `<div class="shop-widget" id="shop-${t.id}">
    <div class="shop-head">
      <div class="ticon">${taskIconHTML(t.id, "💎")}</div>
      <div class="tinfo"><div class="tname">${t.name}</div><div class="tdesc">${t.desc}</div></div>
      <button type="button" class="mini shop-toggle">选项 ▸</button>
    </div>
    <div class="shop-body hidden">
      <div class="shop-grid">
        <div class="shop-left">
          <div class="shop-row">
            <span class="shop-lbl">刷新次数</span>
            <div class="count-box">
              <button type="button" class="count-btn" data-d="-1" aria-label="减少刷新次数"><svg aria-hidden="true"><use href="#ui-minus"></use></svg></button>
              <input type="text" inputmode="numeric" class="count-in shop-count" value="${cfg.count}">
              <span class="count-unit">次</span>
              <button type="button" class="count-btn" data-d="1" aria-label="增加刷新次数"><svg aria-hidden="true"><use href="#ui-plus"></use></svg></button>
            </div>
          </div>
          <div class="shop-row col">
            <span class="shop-lbl">自动购买目标</span>
            ${renderShopBuyTargets(t.id, cfg.wantedIds)}
          </div>
          <div class="shop-row col">
            <label class="bt-opt"><input type="checkbox" class="leg-on" ${cfg.legOn ? "checked" : ""}>${checkboxUIHTML()}<span>85级传说装备</span></label>
            <div class="shop-equip-scheme-wrap ${cfg.legOn ? "" : "hidden"}">
              ${dropdownHTML("shop-equip-scheme", starSourceSchemeOptions(), cfg.schemeId, "暂无筛选方案")}
            </div>
          </div>
          <div class="shop-hold hidden" role="status"></div>
          <button type="button" class="btn primary shop-start">▶ 开始刷新</button>
        </div>
        <div class="shop-right">
          <div class="card-area star-source-card-area" id="cardArea-${t.id}">
            ${secretShopStateHTML()}
          </div>
        </div>
      </div>
    </div>
  </div>`;
}

function bindShopWidget(id) {
  const root = $(`shop-${id}`);
  if (!root) return;
  const cntIn = root.querySelector(".shop-count");
  cntIn.addEventListener("input", () => { cntIn.value = cntIn.value.replace(/[^0-9]/g, "").slice(0, 3); });
  cntIn.addEventListener("blur", () => { cntIn.value = clampCount(cntIn.value); setShopCfg({ count: parseInt(cntIn.value) }); });
  root.querySelectorAll(".count-btn").forEach((btn) =>
    btn.addEventListener("click", () => {
      cntIn.value = clampCount((parseInt(cntIn.value) || 10) + parseInt(btn.dataset.d));
      setShopCfg({ count: parseInt(cntIn.value) });
    })
  );
  renderShopHold();
  bindShopBuyTargets(root, shopWantedIds, (wantedIds) => {
    setShopCfg({ wantedIds });
    void releaseShopHold(wantedIds);
  });
  const legOn = root.querySelector(".leg-on");
  const schemeWrap = root.querySelector(".shop-equip-scheme-wrap");
  legOn.addEventListener("change", () => {
    schemeWrap.classList.toggle("hidden", !legOn.checked);
    setShopCfg({ legOn: legOn.checked });
  });
  bindDropdown(root.querySelector(".shop-equip-scheme"), (schemeId) => setShopCfg({ schemeId }));
  shopRefresh.bind(root, id, false, () => shopRefresh.start(id, false, getShopCfg()));
}

// 一轮刷新的产出统计：把后端 bought({StaticID:数量}) 按购买目标分组累加。
// 六个部位的下级强化芯片合并成一项（用户只关心总数）。
function addShopGain(total, bought) {
  Object.entries(bought || {}).forEach(([sid, cnt]) => {
    const t = BUY_TARGETS.find((b) => b.ids.includes(String(sid)));
    const key = t ? t.key : `sid:${sid}`;   // 不在目标表里的照样计，不静默丢
    total[key] = (total[key] || 0) + (parseInt(cnt) || 0);
  });
}

// "共获取 3招募契约、1下级强化芯片"；数量为 0 的项不出现，全为 0 返回空串（收尾日志只留前半句）
function shopGainSummary(total) {
  const parts = [];
  BUY_TARGETS.forEach((b) => {
    const n = total[b.key] || 0;
    if (n > 0) parts.push(`${n}${b.stat || b.label}`);
  });
  Object.entries(total).forEach(([k, n]) => {
    if (k.startsWith("sid:") && n > 0) parts.push(`${n}道具#${k.slice(4)}`);
  });
  return parts.length ? `共获取 ${parts.join("、")}` : "";
}

function secretShopStateHTML(state) {
  return shopRefresh.resultHTML(state, false);
}

// ---------- 星源商店刷新 ----------
const STAR_SOURCE_SHOP_LS = "ark_star_source_shop_cfg";
const starSourceShopLsKey = () => STAR_SOURCE_SHOP_LS + "::" + (activeAccount || "_");
function starSourceSchemeOptions() {
  return EQUIP_FILTER_SCHEMES_DATA.map((scheme) => ({
    val: scheme.id,
    label: filterEscape(scheme.name),
  }));
}

function getStarSourceShopCfg() {
  const schemes = EQUIP_FILTER_SCHEMES_DATA;
  const fallbackId = schemes.find((scheme) => scheme.id === "plan-star-shop")?.id || schemes[0]?.id || "";
  try {
    const value = JSON.parse(frontendStorageGet(starSourceShopLsKey())) || {};
    const schemeId = schemes.some((scheme) => scheme.id === value.schemeId) ? value.schemeId : fallbackId;
    return { count: clampCount(value.count || 10), schemeId };
  } catch {
    return { count: 10, schemeId: fallbackId };
  }
}

function setStarSourceShopCfg(patch) {
  frontendStorageSet(
    starSourceShopLsKey(),
    JSON.stringify({ ...getStarSourceShopCfg(), ...patch }),
  );
}

function starSourceStateHTML(state) {
  return shopRefresh.resultHTML(state, true);
}

function renderStarSourceShopWidget(task) {
  const cfg = getStarSourceShopCfg();
  const options = starSourceSchemeOptions();
  return '<div class="shop-widget star-source-widget" id="starshop-' + task.id + '">'
    + '<div class="shop-head">'
    + '<div class="ticon">' + taskIconHTML(task.id, "🌈") + '</div>'
    + '<div class="tinfo"><div class="tname">' + task.name + '</div><div class="tdesc">' + task.desc + '</div></div>'
    + '<button type="button" class="mini shop-toggle">选项 ▸</button></div>'
    + '<div class="shop-body hidden"><div class="shop-grid"><div class="shop-left">'
    + '<div class="shop-row"><span class="shop-lbl">刷新次数</span><div class="count-box">'
    + '<button type="button" class="count-btn" data-d="-1" aria-label="减少刷新次数"><svg aria-hidden="true"><use href="#ui-minus"></use></svg></button>'
    + '<input type="text" inputmode="numeric" class="count-in star-source-count" value="' + cfg.count + '">'
    + '<span class="count-unit">次</span><button type="button" class="count-btn" data-d="1" aria-label="增加刷新次数"><svg aria-hidden="true"><use href="#ui-plus"></use></svg></button>'
    + '</div></div><div class="shop-row col"><span class="shop-lbl">筛选方案</span>'
    + dropdownHTML("star-source-scheme", options, cfg.schemeId, "暂无筛选方案")
    + '</div><button type="button" class="btn primary star-source-start">▶ 开始刷新</button></div>'
    + '<div class="shop-right"><div class="card-area star-source-card-area" id="starSourceArea-' + task.id + '">'
    + starSourceStateHTML() + '</div></div></div></div></div>';
}

function bindStarSourceShopWidget(id) {
  const root = $("starshop-" + id);
  if (!root) return;
  const countInput = root.querySelector(".star-source-count");
  countInput.addEventListener("input", () => {
    countInput.value = countInput.value.replace(/[^0-9]/g, "").slice(0, 3);
  });
  countInput.addEventListener("blur", () => {
    countInput.value = clampCount(countInput.value);
    setStarSourceShopCfg({ count: parseInt(countInput.value) });
  });
  root.querySelectorAll(".count-btn").forEach((button) => {
    button.addEventListener("click", () => {
      countInput.value = clampCount((parseInt(countInput.value) || 10) + parseInt(button.dataset.d));
      setStarSourceShopCfg({ count: parseInt(countInput.value) });
    });
  });
  bindDropdown(root.querySelector(".star-source-scheme"), (schemeId) => {
    setStarSourceShopCfg({ schemeId });
  });
  shopRefresh.bind(root, id, true, () => {
    countInput.value = clampCount(countInput.value);
    setStarSourceShopCfg({ count: parseInt(countInput.value) });
    return runStarSourceShop(id);
  });
}

function starSourceSchemeCanMatch(scheme) {
  return EQUIP_FILTER_SLOTS.some((slot) =>
    (scheme?.slots?.[slot.id] || []).some((rule) => Array.isArray(rule.sets) && rule.sets.length),
  );
}

function runStarSourceShop(id) {
  return shopRefresh.start(id, true, getStarSourceShopCfg());
}

// ---------- 装备活动刷新 ----------
const CUSTOMIZED_EQUIP_LS = "ark_customized_equip_cfg";
const customizedEquipLsKey = () => `${CUSTOMIZED_EQUIP_LS}::${activeAccount || "_"}`;

// 只接受当前登录会话仍挂载的面板事件；后台轮次始终使用启动时捕获的账号。
function customizedEquipOwner(root) {
  const account = activeAcc();
  return root?.isConnected && root._customizedAccount === activeAccount
    && root._customizedOwner === account ? account : null;
}

function getCustomizedEquipCfg() {
  const schemes = EQUIP_FILTER_SCHEMES_DATA;
  const fallbackId = schemes.find((scheme) => scheme.id === "plan-star-shop")?.id || schemes[0]?.id || "";
  try {
    const saved = JSON.parse(frontendStorageGet(customizedEquipLsKey())) || {};
    return {
      count: clampCount(saved.count || 20),
      schemeId: schemes.some((scheme) => scheme.id === saved.schemeId) ? saved.schemeId : fallbackId,
    };
  } catch {
    return { count: 20, schemeId: fallbackId };
  }
}

function setCustomizedEquipCfg(patch) {
  frontendStorageSet(customizedEquipLsKey(), JSON.stringify({ ...getCustomizedEquipCfg(), ...patch }));
}

function customizedEquipSchemeOptions() {
  return EQUIP_FILTER_SCHEMES_DATA.map((scheme) => ({ val: scheme.id, label: filterEscape(scheme.name) }));
}

// 方案只决定能否开始刷新和刷新后的命中判断，不改变游戏里的制作进度。
function bindCustomizedEquipScheme(root) {
  bindDropdown(root.querySelector(".customized-scheme"), (schemeId) => {
    if (!customizedEquipOwner(root) || schemeId === getCustomizedEquipCfg().schemeId) return;
    setCustomizedEquipCfg({ schemeId });
    syncCustomizedEquipControls(root, true);
  });
}

// 过滤器方案变更后，主动任务卡片可能仍在 DOM 中（用户从工具箱返回时不会重建整页）。
// 这里只替换下拉框本身，保留任务状态与当前已选方案，并重新绑定自定义下拉交互。
function refreshFilterSchemeDropdowns() {
  const replaceDropdown = (slot, html) => {
    const template = document.createElement("template");
    template.innerHTML = html.trim();
    const replacement = template.content.firstElementChild;
    if (!replacement) return null;
    slot.replaceWith(replacement);
    return replacement;
  };

  const customizedRoots = document.querySelectorAll(".customized-equip-widget");
  customizedRoots.forEach((root) => {
    const slot = root.querySelector(".customized-scheme");
    if (!slot) return;
    const cfg = getCustomizedEquipCfg();
    const replacement = replaceDropdown(
      slot,
      dropdownHTML("customized-scheme", customizedEquipSchemeOptions(), cfg.schemeId, "暂无筛选方案"),
    );
    if (!replacement) return;
    bindCustomizedEquipScheme(root);
    syncCustomizedEquipControls(root, slot.dataset.val !== cfg.schemeId);
  });

  const starRoots = document.querySelectorAll('[id^="starshop-"]');
  starRoots.forEach((root) => {
    const slot = root.querySelector(".star-source-scheme");
    if (!slot) return;
    const cfg = getStarSourceShopCfg();
    const replacement = replaceDropdown(
      slot,
      dropdownHTML("star-source-scheme", starSourceSchemeOptions(), cfg.schemeId, "暂无筛选方案"),
    );
    if (!replacement) return;
    bindDropdown(replacement, (schemeId) => {
      setStarSourceShopCfg({ schemeId });
    });
  });

  document.querySelectorAll('[id^="shop-"]').forEach((root) => {
    const slot = root.querySelector(".shop-equip-scheme");
    if (!slot) return;
    const cfg = getShopCfg();
    const replacement = replaceDropdown(
      slot,
      dropdownHTML("shop-equip-scheme", starSourceSchemeOptions(), cfg.schemeId, "暂无筛选方案"),
    );
    if (!replacement) return;
    bindDropdown(replacement, (schemeId) => setShopCfg({ schemeId }));
  });

  document.querySelectorAll('[id^="auto-"]').forEach((root) => {
    const slot = root.querySelector(".shop-free-equip-scheme");
    if (!slot) return;
    const cfg = shopFreeEquipCfg();
    const replacement = replaceDropdown(
      slot,
      dropdownHTML("shop-free-equip-scheme", starSourceSchemeOptions(), cfg.schemeId, "暂无筛选方案"),
    );
    if (!replacement) return;
    bindDropdown(replacement, (schemeId) => setShopFreeEquipCfg({ equipmentSchemeId: schemeId }));
  });
}

function customizedEquipPartOptions() {
  return EQUIP_FILTER_SLOTS.map(({ part, label, icon }) => ({
    val: part,
    label: `<img class="dd-stat-icon" src="/assets/slots/${icon}" alt=""><span>${filterEscape(label)}</span>`,
  }));
}

function customizedEquipMainOptions(slot) {
  return filterMainStatsForSlot(slot).map((stat) => ({
    val: stat.id,
    label: `${filterStatIconHTML(stat)}<span>${filterEscape(stat.label)}</span>`,
  }));
}

function customizedEquipRuleStatus(state, schemeId = getCustomizedEquipCfg().schemeId) {
  if (!state?.slot || !state?.set) return { valid: false, message: "请先完成套装与部位选择" };
  if (!state?.main) return { valid: false, message: "请先选择主属性" };
  const scheme = EQUIP_FILTER_SCHEMES_DATA.find((item) => item.id === schemeId);
  if (!scheme) return { valid: false, message: "请选择有效的副属性方案" };
  const rules = scheme.slots?.[state.slot] || [];
  const valid = rules.some((rule) =>
    rule.sets?.includes(state.set) && (!rule.main || rule.main === state.main || rule.forceScoreEnabled),
  );
  return valid
    ? { valid: true, message: `当前组合可使用“${scheme.name}”` }
    : { valid: false, message: "当前套装、部位与主属性在该方案中没有适用细则" };
}

// 活动装备的系列图标兜底：同一晶石系列在六个部位使用同一组基础资源。
const CUSTOMIZED_EQUIP_CRYSTAL_IMAGES = Object.freeze({
  Critical: { weapon: "E0061", helmet: "E0062", armor: "E0063", necklace: "E0064", ring: "E0065", boots: "E0066" },
  Hit: { weapon: "E0061", helmet: "E0062", armor: "E0063", necklace: "E0064", ring: "E0065", boots: "E0066" },
  Speed: { weapon: "E0061", helmet: "E0062", armor: "E0063", necklace: "E0064", ring: "E0065", boots: "E0066" },
  Attack: { weapon: "E0121", helmet: "E0122", armor: "E0123", necklace: "E0124", ring: "E0125", boots: "E0126" },
  Health: { weapon: "E0121", helmet: "E0122", armor: "E0123", necklace: "E0124", ring: "E0125", boots: "E0126" },
  Defense: { weapon: "E0121", helmet: "E0122", armor: "E0123", necklace: "E0124", ring: "E0125", boots: "E0126" },
  Resist: { weapon: "E0181", helmet: "E0182", armor: "E0183", necklace: "E0184", ring: "E0185", boots: "E0186" },
  Destruction: { weapon: "E0181", helmet: "E0182", armor: "E0183", necklace: "E0184", ring: "E0185", boots: "E0186" },
  Lifesteal: { weapon: "E0181", helmet: "E0182", armor: "E0183", necklace: "E0184", ring: "E0185", boots: "E0186" },
  Counter: { weapon: "E0181", helmet: "E0182", armor: "E0183", necklace: "E0184", ring: "E0185", boots: "E0186" },
  Pinch: { weapon: "E0241", helmet: "E0242", armor: "E0243", necklace: "E0244", ring: "E0245", boots: "E0246" },
  Immunity: { weapon: "E0241", helmet: "E0242", armor: "E0243", necklace: "E0244", ring: "E0245", boots: "E0246" },
  Rage: { weapon: "E0241", helmet: "E0242", armor: "E0243", necklace: "E0244", ring: "E0245", boots: "E0246" },
  Revenge: { weapon: "E0301", helmet: "E0302", armor: "E0303", necklace: "E0304", ring: "E0305", boots: "E0306" },
  Injury: { weapon: "E0301", helmet: "E0302", armor: "E0303", necklace: "E0304", ring: "E0305", boots: "E0306" },
  Penetration: { weapon: "E0301", helmet: "E0302", armor: "E0303", necklace: "E0304", ring: "E0305", boots: "E0306" },
  Torrent: { weapon: "E0301", helmet: "E0302", armor: "E0303", necklace: "E0304", ring: "E0305", boots: "E0306" },
});

function customizedEquipCardWithImage(card, state) {
  if (!card) return null;
  if (card.img) return card;
  const imageId = CUSTOMIZED_EQUIP_CRYSTAL_IMAGES[state?.set]?.[state?.slot];
  return imageId ? { ...card, img: `/assets/equip/${imageId}.png` } : card;
}

function customizedEquipCardHTML(state) {
  const current = customizedEquipCardWithImage(state?.currentCard, state);
  const candidate = customizedEquipCardWithImage(state?.candidateCard, state);
  if (current && (candidate || state.stage === "RefreshSubProp" || state.stage === "ChooseSubProp")) {
    const preview = candidate || { ...current, subProps: [], auxScore: null };
    return `<div class="customized-equip-choices">
      <div class="customized-equip-choice">
        <div class="customized-choice-title">当前装备</div>
        <div class="customized-card-shell">${equipCardHTML(current, "current")}</div>
        <button type="button" class="btn ghost customized-choice-btn" data-customized-choice="current">保留当前</button>
      </div>
      <div class="customized-equip-choice">
        <div class="customized-choice-title">候选装备</div>
        <div class="customized-card-shell">${equipCardHTML(preview, "candidate", "等待刷新")}</div>
        <button type="button" class="btn primary customized-choice-btn" data-customized-choice="candidate">采用候选</button>
      </div>
    </div>`;
  }
  const card = current || customizedEquipCardWithImage(state?.card, state);
  if (card) {
    return `<div class="customized-card-single"><div class="customized-card-shell">${equipCardHTML(card, state?.hasCandidate ? "candidate" : "")}</div></div>`;
  }
  return "";
}

function renderCustomizedEquipCards(root, state) {
  const area = root.querySelector(".customized-equip-card-area");
  const comparing = state.stage === "RefreshSubProp" || state.stage === "ChooseSubProp";
  const current = state.currentCard;
  if (!comparing || !current) {
    area._comparison = null;
    area.innerHTML = comparing || customizedEquipIsRewarded(state) ? customizedEquipCardHTML(state) : "";
    return;
  }
  // 放弃候选后，下一次刷新返回前仅保留预览。可选状态仍以真实的制作进度为准。
  const candidate = state.candidateCard ?? root._customizedOwner.customizedEquipRun?.preview ?? null;
  const previous = area._comparison;
  const target = JSON.stringify([state.set, state.slot, state.main, current.staticID, current.mainProp]);
  const stats = card => card && JSON.stringify([card.subProps, card.auxScore]);
  const next = { target, current: stats(current), candidate: stats(candidate) };
  if (previous?.target !== target) {
    area.innerHTML = customizedEquipCardHTML({ ...state, candidateCard: candidate });
  } else {
    // 第一次刷新可能直接生成当前副属性；之后通常只有候选副属性和分数变化。
    if (previous.current !== next.current) {
      updateEquipCardStats(area.querySelector(".customized-equip-choice:first-child"), current);
    }
    if (previous.candidate !== next.candidate) {
      updateEquipCardStats(area.querySelector(".customized-equip-choice:last-child"), candidate, "等待刷新");
    }
  }
  area._comparison = next;
}

// 客户端 CustomizedEquipPanel 在选择时收取制作点。重置后需重新选择后续项目。
const CUSTOMIZED_EQUIP_FIELDS = [
  { key: "set", name: "套装", stage: "ChooseSet", cost: 500 },
  { key: "part", name: "部位", stage: "ChoosePart", cost: 400 },
  { key: "main", name: "主属性", stage: "ChooseProp", cost: 300 },
];
const CUSTOMIZED_REFRESH_COST = 50;

function renderCustomizedEquipInfo(info, root = document.querySelector(".customized-equip-widget")) {
  if (!root || root._customizedAccount !== activeAccount) return;
  root.querySelector(".customized-points").textContent = fmtNum(info?.points);
  const end = root.querySelector(".customized-end");
  const ms = info?.endTime;
  end.textContent = Number.isFinite(ms) && ms > 0 ? `${fmtClock(ms)} 结束` : "结束时间 —";
}

function customizedEquipCostHTML(cost, action) {
  const label = `${action}消耗 ${cost} 制作点`;
  return `<span class="customized-cost" role="img" aria-label="${label}" title="${label}"><img src="/assets/items/CEAP.png" alt="">×${cost}</span>`;
}

function customizedEquipTargetHTML(id, { key, name, cost }) {
  return `<div class="settings-row customized-field" data-customized-field="${key}">
    <div class="settings-row-copy">
      <b id="${id}-${key}-label">${name}</b>
      ${customizedEquipCostHTML(cost, `选择${name}`)}
    </div>
    <div class="settings-row-content customized-control" role="group" aria-labelledby="${id}-${key}-label">
      <div class="dd-slot customized-${key}-slot"></div>
      <button type="button" class="customized-reset hidden" data-customized-reset="${key}" title="重置${name}" aria-label="重置${name}" disabled>
        <svg viewBox="0 0 24 24" aria-hidden="true"><use href="#ui-rotate-ccw"></use></svg>
      </button>
    </div>
  </div>`;
}

function renderCustomizedEquipWidget(task) {
  const cfg = getCustomizedEquipCfg();
  const id = `customizedequip-${task.id}`;
  return `<div class="shop-widget sweep-host story-options-layout customized-equip-widget" id="${id}">
    <div class="shop-head">
      <div class="ticon">${taskIconHTML(task.id, "🔧")}</div>
      <div class="tinfo"><div class="tname">${task.name}</div><div class="tdesc">${task.desc}</div></div>
      <button type="button" class="mini customized-equip-toggle" aria-controls="${id}-options">选项 ▸</button>
    </div>
    <div class="shop-body hidden" id="${id}-options">
      <div class="customized-info">
        <span><img src="/assets/items/CEAP.png" alt="">制作点 <b class="customized-points">—</b></span>
        <span><svg aria-hidden="true"><use href="#ui-timer"></use></svg><time class="customized-end">结束时间 —</time></span>
      </div>
      ${CUSTOMIZED_EQUIP_FIELDS.map(field => customizedEquipTargetHTML(id, field)).join("")}
      <div class="settings-row customized-scheme-field">
        <div class="settings-row-copy"><b id="${id}-scheme-label">副属性方案</b></div>
        <div class="settings-row-content dd-slot" role="group" aria-labelledby="${id}-scheme-label">
          ${dropdownHTML("customized-scheme", customizedEquipSchemeOptions(), cfg.schemeId, "暂无筛选方案")}
        </div>
      </div>
      <div class="settings-row">
        <label class="settings-row-copy" for="${id}-count"><b>刷新次数</b>${customizedEquipCostHTML(CUSTOMIZED_REFRESH_COST, "每次刷新")}</label>
        <div class="count-box">
          <button type="button" class="count-btn" data-d="-1" aria-label="减少刷新次数"><svg aria-hidden="true"><use href="#ui-minus"></use></svg></button>
          <input type="number" inputmode="numeric" min="1" max="999" step="1" class="count-in customized-equip-count" id="${id}-count" value="${cfg.count}">
          <span class="count-unit">次</span>
          <button type="button" class="count-btn" data-d="1" aria-label="增加刷新次数"><svg aria-hidden="true"><use href="#ui-plus"></use></svg></button>
        </div>
      </div>
      <div class="customized-equip-card-area"></div>
      <div class="customized-rule-hint" role="status"></div>
      <div class="story-panel-actions customized-start-row">
        <button type="button" class="btn ghost customized-equip-reward" disabled>领取装备</button>
        <button type="button" class="btn primary customized-equip-start" disabled>▶ 开始刷新</button>
      </div>
    </div>
  </div>`;
}

function customizedEquipIsRewarded(state) {
  return String(state?.stage || "").toLowerCase() === "rewarded";
}

function syncCustomizedEquipControls(root, schemeChanged = false) {
  const state = root._customizedState || {};
  const { stage } = state;
  const run = root._customizedOwner.customizedEquipRun;
  const running = !!run;
  const stopping = !!run?.stopRequested;
  const rewarded = customizedEquipIsRewarded(state);
  const busy = root.classList.contains("busy") || running;
  const choosing = stage === "ChooseSubProp" || !!state.hasCandidate;
  const canRefresh = stage === "RefreshSubProp" && !choosing;
  for (const field of CUSTOMIZED_EQUIP_FIELDS) {
    const row = root.querySelector(`[data-customized-field="${field.key}"]`);
    const editable = !busy && stage === field.stage;
    row.querySelector(".dd-btn").disabled = !editable;
    row.querySelector(".customized-reset").disabled = busy || rewarded || choosing || !state[field.key];
    if (!editable) {
      const dropdown = row.querySelector(".dropdown");
      dropdown.classList.remove("open");
      dropdown.querySelector(".dd-btn").setAttribute("aria-expanded", "false");
      dropdown.querySelector(".dd-menu")?.classList.add("hidden");
    }
  }
  root.querySelectorAll(".count-box button, .customized-equip-count").forEach((control) => {
    control.disabled = busy || rewarded;
  });
  root.querySelector(".customized-scheme .dd-btn").disabled = busy || rewarded || !EQUIP_FILTER_SCHEMES_DATA.length;
  const start = root.querySelector(".customized-equip-start");
  start.classList.toggle("task-stop-button", running);
  start.textContent = running ? (stopping ? "停止中…" : "停止") : "▶ 开始刷新";
  const rule = canRefresh && !busy ? customizedEquipRuleStatus(state) : null;
  start.disabled = running ? stopping : !rule?.valid;
  // 清除上一方案的结果，但不覆盖加载重试、运行进度或候选装备的操作提示。
  if (rule) {
    const hint = root.querySelector(".customized-rule-hint");
    if (schemeChanged || hint.classList.contains("warn") || (!rule.valid && !hint.classList.contains("err"))) {
      hint.className = rule.valid ? "customized-rule-hint" : "customized-rule-hint warn";
      hint.textContent = rule.valid ? "" : rule.message;
    }
  }
  const reward = root.querySelector(".customized-equip-reward");
  reward.textContent = rewarded ? "已领取" : "领取装备";
  reward.classList.toggle("is-rewarded", rewarded);
  reward.disabled = busy || !canRefresh || state.currentCard?.subProps?.length !== 4;
  root.querySelectorAll(".customized-choice-btn").forEach((control) => {
    control.disabled = busy || stage !== "ChooseSubProp" || !state.candidateCard;
  });
}

function setCustomizedEquipBusy(root, busy) {
  root.classList.toggle("busy", busy);
  syncCustomizedEquipControls(root);
}

function customizedEquipSetHTML(value, editable) {
  const selected = CUSTOMIZED_EQUIP_SETS.find(set => set.id === value);
  const image = set => `<img src="/assets/sets/${set.icon}.png" alt="${set.label}套装">`;
  const options = editable ? CUSTOMIZED_EQUIP_SETS.map(set =>
    `<button type="button" class="dd-opt" data-val="${set.id}" title="${set.label}套装">${image(set)}</button>`
  ).join("") : "";
  return `<div class="dropdown customized-set" data-val="${selected?.id || ""}">
    <button type="button" class="dd-btn" ${editable ? "" : "disabled"}>
      <span class="dd-cur">${selected ? image(selected) : "选择套装"}</span><span class="dd-caret">▾</span>
    </button>
    ${editable ? `<div class="dd-menu hidden">${options}</div>` : ""}
  </div>`;
}

function renderCustomizedTargets(root, state) {
  const step = CUSTOMIZED_EQUIP_FIELDS.findIndex(field => field.stage === state.stage);
  const finished = customizedEquipIsRewarded(state);
  CUSTOMIZED_EQUIP_FIELDS.forEach(({ key, name }, index) => {
    const row = root.querySelector(`[data-customized-field="${key}"]`);
    const slot = row.querySelector(".dd-slot");
    const editable = step === index;
    // 制作中的空白装备可能带有默认主属性，只有已经走过的步骤才有选中值。
    const value = (step < 0 || index < step) ? (state[key] || "") : "";
    row.querySelector(".customized-cost").classList.toggle("hidden", finished);
    row.querySelector(".customized-reset").classList.toggle("hidden", !value || finished);
    row.classList.toggle("is-set", !!value);
    const signature = JSON.stringify([editable, value, key === "main" ? state.slot : null]);
    if (slot.dataset.rendered === signature && slot.firstElementChild?.dataset.val === value) return;
    slot.dataset.rendered = signature;
    if (key === "set") {
      slot.innerHTML = customizedEquipSetHTML(value, editable);
    } else {
      const options = key === "part" ? customizedEquipPartOptions() : customizedEquipMainOptions(state.slot);
      const label = options.find(option => option.val === value)?.label || (value ? filterEscape(value) : `选择${name}`);
      if (editable) {
        slot.innerHTML = dropdownHTML(`customized-${key}`, options, value);
        slot.firstElementChild.dataset.val = "";
        slot.querySelector(".dd-cur").textContent = `选择${name}`;
      } else {
        slot.innerHTML = `<div class="dropdown customized-${key}" data-val="${filterEscape(value)}">
          <button type="button" class="dd-btn" disabled><span class="dd-cur">${label}</span><span class="dd-caret">▾</span></button>
        </div>`;
      }
    }
    if (editable) bindDropdown(slot.firstElementChild, (choice) => {
      if (key === "set") customizedEquipAction(root, "chooseSet", { set: choice });
      else if (key === "part") customizedEquipAction(root, "choosePart", { part: choice });
      else customizedEquipAction(root, "chooseMain", { part: state.part, main: choice });
    });
  });
}

function updateCustomizedEquipWidget(rootId, state, message, email, error = false) {
  if (state.stage) {
    const { stage, set, slot, part, main, currentCard, candidateCard, hasCandidate } = state;
    setAccountOptionCache("customizedEquip", { stage, set, slot, part, main, currentCard, candidateCard, hasCandidate }, email);
  }
  const root = $(rootId);
  if (activeAccount !== email || !customizedEquipOwner(root)) return;
  root._customizedState = state;
  renderCustomizedTargets(root, state);
  renderCustomizedEquipCards(root, state);
  const hint = root.querySelector(".customized-rule-hint");
  hint.className = `customized-rule-hint${error ? " err" : ""}`;
  hint.textContent = message;
  root.classList.toggle("rewarded", customizedEquipIsRewarded(state));
  syncCustomizedEquipControls(root);
}

async function confirmCustomizedReset(root, button) {
  if (!customizedEquipOwner(root)) return;
  const state = root._customizedState;
  const level = button.dataset.customizedReset;
  const index = CUSTOMIZED_EQUIP_FIELDS.findIndex(field => field.key === level);
  const { name } = CUSTOMIZED_EQUIP_FIELDS[index];
  const next = CUSTOMIZED_EQUIP_FIELDS.findIndex(field => field.stage === state.stage);
  const previous = CUSTOMIZED_EQUIP_FIELDS.slice(index, next < 0 ? undefined : next);
  const cost = previous.reduce((sum, field) => sum + field.cost, 0);
  const cleared = previous.map(field => field.name);
  if (state.currentCard?.subProps?.length) cleared.push("副属性");
  const confirmed = await openConfirmDialog({
    title: `重置${name}？`, icon: "ui-rotate-ccw", tone: "warning", confirmLabel: "确认重置",
    message: `将清空${cleared.join("、")}。重新选择共需 ${fmtNum(cost)} 制作点。`
      + (cleared.includes("副属性") ? `刷新副属性另计，每次 ${CUSTOMIZED_REFRESH_COST} 点。` : ""),
    returnFocus: button,
  });
  if (confirmed && root._customizedState === state && !button.disabled) {
    await customizedEquipAction(root, "reset", { level });
  }
}

async function customizedEquipAction(root, action, data = {}) {
  const account = customizedEquipOwner(root);
  if (!account || account.removing || account.customizedEquipPending || account.customizedEquipRun) return;
  const email = root._customizedAccount;
  const revision = account.stateRevision;
  account.customizedEquipPending = true;
  if (action === "query" && !root._customizedState.stage) {
    root.querySelector(".customized-rule-hint").textContent = "加载中…";
  }
  setCustomizedEquipBusy(root, true);
  try {
    const result = await api("/api/customized-equip/action", { account: email, action, ...data });
    if (ACCOUNTS[email] !== account || account.stateRevision !== revision) return;
    if (result.status) applyStatus(email, result.status, result.nextClaims);
    if (!result.ok) throw new Error(result.error || "操作失败");
    updateCustomizedEquipWidget(root.id, result, "", email);
  } catch (error) {
    if (ACCOUNTS[email] === account && account.stateRevision === revision) {
      const summary = action === "query" ? "制作进度查询失败" : "装备制作操作失败";
      const message = error.networkError ? requestFailure(summary, error) : error.message;
      updateCustomizedEquipWidget(root.id, root._customizedState, message, email, true);
      const current = $(root.id);
      if (action === "query" && customizedEquipOwner(current) === account && !current._customizedState.stage) {
        showOptionLoadFeedback(current.querySelector(".customized-rule-hint"), message,
          () => customizedEquipAction(current, "query"));
      }
    }
  } finally {
    account.customizedEquipPending = false;
    const current = $(root.id);
    if (customizedEquipOwner(current) === account) {
      setCustomizedEquipBusy(current, false);
      if (account.stateRevision !== revision) current._reloadCustomizedEquip();
    }
  }
}

function bindCustomizedEquipWidget(id) {
  const root = $(`customizedequip-${id}`);
  const account = activeAcc();
  if (!root || !account) return;
  const email = activeAccount;
  root._customizedAccount = email;
  root._customizedOwner = account;
  const body = root.querySelector(".shop-body");
  const toggle = root.querySelector(".customized-equip-toggle");
  renderCustomizedEquipInfo(account.status?.customizedEquip, root);
  updateCustomizedEquipWidget(root.id, accountOptionCache("customizedEquip") || {},
    account.customizedEquipRun?.message || "", email);
  if (account.customizedEquipPending || account.customizedEquipRun) setCustomizedEquipBusy(root, true);
  const load = () => {
    if (!root._customizedState.stage) customizedEquipAction(root, "query");
  };
  root._reloadCustomizedEquip = () => {
    updateCustomizedEquipWidget(root.id, {}, "", email);
    if (!body.classList.contains("hidden")) load();
  };
  bindAccountPanel(toggle, body, `manual:${id}`, { onOpen: load });
  root.querySelectorAll("[data-customized-reset]").forEach((button) => {
    button.addEventListener("click", () => confirmCustomizedReset(root, button));
  });
  root.querySelector(".customized-equip-card-area").addEventListener("click", (event) => {
    const option = event.target.closest("[data-customized-choice]");
    if (option && !option.disabled) customizedEquipAction(root, "chooseSub", {
      accept: option.dataset.customizedChoice === "candidate",
    });
  });
  bindCustomizedEquipScheme(root);
  const count = root.querySelector(".customized-equip-count");
  const changeCount = (delta = 0) => {
    if (!customizedEquipOwner(root)) return;
    count.value = clampCount(clampCount(count.value) + delta);
    setCustomizedEquipCfg({ count: Number(count.value) });
  };
  count.addEventListener("input", () => { count.value = count.value.replace(/[^0-9]/g, "").slice(0, 3); });
  count.addEventListener("blur", () => changeCount());
  root.querySelectorAll(".count-btn").forEach((button) => {
    button.addEventListener("click", () => changeCount(Number(button.dataset.d)));
  });
  root.querySelector(".customized-equip-start").addEventListener("click", () => {
    if (!customizedEquipOwner(root)) return;
    if (account.customizedEquipRun) {
      account.customizedEquipRun.stopRequested = true;
      syncCustomizedEquipControls(root);
    } else runCustomizedEquip(root);
  });
  root.querySelector(".customized-equip-reward").addEventListener("click", () => customizedEquipAction(root, "reward"));
}

async function runCustomizedEquip(root) {
  const account = customizedEquipOwner(root);
  if (!account || account.removing || account.customizedEquipPending || account.customizedEquipRun) return;
  const email = root._customizedAccount;
  const revision = account.stateRevision;
  const isCurrent = () => ACCOUNTS[email] === account && account.stateRevision === revision;
  const cfg = getCustomizedEquipCfg();
  const scheme = EQUIP_FILTER_SCHEMES_DATA.find((item) => item.id === cfg.schemeId);
  let state = root._customizedState || {};
  if (state.stage !== "RefreshSubProp" || state.hasCandidate) return;
  const validation = customizedEquipRuleStatus(state, cfg.schemeId);
  if (!scheme || !validation.valid) {
    updateCustomizedEquipWidget(root.id, state, validation.message, email);
    return;
  }
  const schemeSnapshot = JSON.parse(JSON.stringify(scheme));
  const run = account.customizedEquipRun = { stopRequested: false, preview: null, message: "" };
  const status = taskLog.start(email, "装备制作活动", cfg.count);
  const render = (message, error = false) => {
    run.message = message;
    updateCustomizedEquipWidget(root.id, state, message, email, error);
  };
  setCustomizedEquipBusy(root, true);
  render("正在刷新…");
  let statusUpdated = false;
  const applyRoundStatus = (result) => {
    statusUpdated = !!result.status;
    if (statusUpdated) applyStatus(email, result.status, result.nextClaims);
  };
  logTo(email, `[装备制作活动] 开始刷新：${cfg.count} 次，方案“${scheme.name}”`);
  try {
    let completed = 0;
    let stopped = false;
    for (let round = 1; round <= cfg.count; round++) {
      await waitRequestDelayBetweenIterations(round, () => !isCurrent() || run.stopRequested);
      if (!isCurrent()) return;
      if (run.stopRequested) {
        stopped = true;
        render("已停止，保留当前副属性");
        break;
      }
      status.progress(round);
      const result = await api("/api/customized-equip/action", {
        account: email, action: "refresh", scheme: schemeSnapshot,
      });
      if (!isCurrent()) return;
      applyRoundStatus(result);
      if (!result.ok) throw new Error(result.error || "刷新失败");
      completed = round;
      state = result;
      run.preview = state.candidateCard;
      render(`第 ${round} / ${cfg.count} 次刷新${state.matches ? "，已命中" : ""}`);
      if (run.stopRequested) {
        stopped = true;
        render(state.hasCandidate ? "已停止，保留当前与候选装备" : "已停止，保留当前副属性");
        break;
      }
      const last = round === cfg.count;
      if (!state.hasCandidate) {
        if (state.matches) {
          render(`第 ${round} 次生成的副属性已命中`);
          logTo(email, `[装备制作活动] 第 ${round} 次生成的副属性命中方案`, "ok");
          break;
        }
        if (last) {
          render(`已完成 ${completed} 次刷新，保留当前副属性`);
          logTo(email, `[装备制作活动] 已完成 ${completed} 次，保留当前副属性`, "warn");
          break;
        }
        continue;
      }
      if (state.matches || last) {
        render(state.matches
          ? `第 ${round} 次刷新已命中，请选择当前或候选装备`
          : `已完成 ${completed} 次刷新，请选择当前或候选装备`);
        logTo(email, state.matches
          ? `[装备制作活动] 第 ${round} 次命中方案，等待选择当前或候选装备`
          : `[装备制作活动] 已完成 ${completed} 次，等待选择当前或候选装备`, state.matches ? "ok" : "warn");
        break;
      }
      const rejected = await api("/api/customized-equip/action", {
        account: email, action: "chooseSub", accept: false,
      });
      if (!isCurrent()) return;
      applyRoundStatus(rejected);
      if (!rejected.ok) throw new Error(rejected.error || "放弃副属性失败");
      state = rejected;
      render(run.message);
    }
    if (stopped) logTo(email, "[装备制作活动] 已停止，未继续后续请求", "warn");
  } catch (error) {
    if (!isCurrent()) return;
    statusUpdated = false;
    const message = error.networkError ? requestFailure("副属性刷新中断", error) : error.message;
    render(message, true);
    logTo(email, `[装备制作活动] ${filterEscape(message)}`, "err");
  } finally {
    status.finish();
    account.customizedEquipRun = null;
    const current = $(root.id);
    if (customizedEquipOwner(current) === account) {
      if (isCurrent()) renderCustomizedEquipCards(current, state);
      setCustomizedEquipBusy(current, false);
      if (!isCurrent()) current._reloadCustomizedEquip();
    }
    if (isCurrent() && !statusUpdated) refreshAccountStatus(email);
  }
}

// ---------- 扫荡自定义控件（讨伐扫荡 / 元素扫荡共用） ----------
// 配置按 任务id + 账号 双重命名空间（多个扫荡任务各自独立；队伍 ID 各账号不同）
const SWEEP_LS = "ark_sweep_cfg"; // {count, element, sceneId, teamId, quick}
const sweepLsKey = (id) => `${SWEEP_LS}::${id}::${activeAccount || "_"}`;
function getSweepCfg(id) {
  try {
    const v = JSON.parse(frontendStorageGet(sweepLsKey(id))) || {};
    return {
      count: v.count || 5, element: v.element || "", sceneId: v.sceneId || "", teamId: v.teamId || "",
      autoSale: v.autoSale === true,
      quick: v.quick !== false,  // 默认勾选：使用快速战斗券
    };
  } catch {
    return { count: 5, element: "", sceneId: "", teamId: "", quick: true };
  }
}
function setSweepCfg(id, patch) {
  frontendStorageSet(sweepLsKey(id), JSON.stringify({ ...getSweepCfg(id), ...patch }));
}
// 元素 -> 主题色（讨伐与元素探索属性下拉的色点）
const ELEMENT_COLOR = {
  fire: "#ff6b4a", water: "#5cd0ff", wood: "#4ce68a", dark: "#b98cff", light: "#ffd84a",
};

// 自定义下拉：options=[{val,label,element?}]。返回 HTML 串。
function dropdownHTML(cls, options, curVal, placeholder = "请选择") {
  const cur = options.find((o) => o.val === curVal) || options[0];
  const disabled = !options.length;
  const dot = (el) => (el ? `<span class="dd-dot" style="background:${ELEMENT_COLOR[el] || "var(--accent)"}"></span>` : "");
  const curLabel = cur ? `${dot(cur.element)}${cur.label}` : placeholder;
  const opts = options
    .map(
      (o) => `<div class="dd-opt ${o.val === curVal ? "sel" : ""}" data-val="${filterEscape(o.val)}">${dot(o.element)}<span>${o.label}</span></div>`
    )
    .join("");
  return `<div class="dropdown ${cls}" data-val="${filterEscape(cur ? cur.val : "")}">
    <button type="button" class="dd-btn" ${disabled ? "disabled" : ""}><span class="dd-cur">${curLabel}</span><span class="dd-caret">▾</span></button>
    <div class="dd-menu hidden">${opts}</div>
  </div>`;
}

// 根据视口和祖先裁剪区域选择展开方向，避免菜单超出选项卡片或滚动页。
function positionDropdown(root) {
  const btn = root.querySelector(".dd-btn"), menu = root.querySelector(".dd-menu");
  if (!btn || !menu || menu.classList.contains("hidden")) return;
  const viewport = window.visualViewport;
  let top = (viewport?.offsetTop || 0) + 8;
  let bottom = (viewport?.offsetTop || 0) + (viewport?.height || window.innerHeight) - 8;
  for (let parent = root.parentElement; parent; parent = parent.parentElement) {
    if (!/^(auto|scroll|hidden|clip)$/.test(getComputedStyle(parent).overflowY)) continue;
    const rect = parent.getBoundingClientRect();
    top = Math.max(top, rect.top + parent.clientTop + 8);
    bottom = Math.min(bottom, rect.top + parent.clientTop + parent.clientHeight - 8);
  }
  const rect = btn.getBoundingClientRect();
  if (rect.bottom <= top || rect.top >= bottom) {
    menu.classList.add("hidden");
    root.classList.remove("open");
    btn.setAttribute("aria-expanded", "false");
    return;
  }
  const above = Math.max(0, rect.top - top - 6), below = Math.max(0, bottom - rect.bottom - 6);
  menu.style.maxHeight = "260px";
  const desired = Math.min(260, menu.scrollHeight + 2);
  const upward = below < desired && above > below;
  menu.style.top = upward ? "auto" : "";
  menu.style.bottom = upward ? "calc(100% + 6px)" : "";
  menu.style.maxHeight = `${Math.floor(Math.min(260, upward ? above : below))}px`;
}

// 绑定一个下拉的交互：onPick(val) 回调
function bindDropdown(root, onPick) {
  const btn = root.querySelector(".dd-btn");
  const menu = root.querySelector(".dd-menu");
  if (!btn || !menu) return;
  // Some controls (such as the equipment filter) keep the root node while
  // replacing its menu markup. Remove the previous button handler first.
  if (root._ddButtonRef && root._ddButtonHandler) {
    root._ddButtonRef.removeEventListener("click", root._ddButtonHandler);
  }
  root._ddButtonRef = btn;
  root._ddOnPick = onPick;
  root._ddButtonHandler = (e) => {
    e.stopPropagation();
    document.querySelectorAll(".dd-menu").forEach((m) => { if (m !== menu) m.classList.add("hidden"); });
    document.querySelectorAll(".dropdown.open").forEach((d) => {
      if (d !== root) {
        d.classList.remove("open");
        d.querySelector(".dd-btn")?.setAttribute("aria-expanded", "false");
      }
    });
    const open = menu.classList.toggle("hidden");
    root.classList.toggle("open", !open);
    btn.setAttribute("aria-expanded", String(!open));
    if (!open) {
      positionDropdown(root);
      const selected = menu.querySelector(".dd-opt.sel");
      // 只滚动菜单本身，避免 scrollIntoView 将整个任务页带走。
      if (selected) menu.scrollTop = selected.offsetTop - (menu.clientHeight - selected.offsetHeight) / 2;
    }
  };
  btn.addEventListener("click", root._ddButtonHandler);
  btn.setAttribute("aria-expanded", String(!menu.classList.contains("hidden")));
  menu.querySelectorAll(".dd-opt").forEach((opt) =>
    opt.addEventListener("click", () => {
      const val = opt.dataset.val;
      root.dataset.val = val;
      root.querySelector(".dd-cur").innerHTML = opt.innerHTML;
      menu.querySelectorAll(".dd-opt").forEach((o) => {
        const selected = o === opt;
        o.classList.toggle("sel", selected);
        o.setAttribute("aria-selected", String(selected));
      });
      menu.classList.add("hidden");
      root.classList.remove("open");
      btn.setAttribute("aria-expanded", "false");
      root._ddOnPick?.(val);
    })
  );
}

function repositionDropdowns(event) {
  document.querySelectorAll(".dropdown.open").forEach((root) => {
    // 菜单内部滚动不影响它的展开位置。
    if (!(event.target instanceof Node && root.querySelector(".dd-menu")?.contains(event.target))) positionDropdown(root);
  });
}
document.addEventListener("scroll", repositionDropdowns, { capture: true, passive: true });
window.addEventListener("resize", repositionDropdowns);
window.visualViewport?.addEventListener("resize", repositionDropdowns);
window.visualViewport?.addEventListener("scroll", repositionDropdowns);

function renderSweepWidget(t) {
  const cfg = getSweepCfg(t.id);
  const key = `sweep-${t.id}`;
  return `<div class="shop-widget sweep-host story-options-layout" id="${key}" data-sweep-task="${t.id}" data-kind="${t.sweepKind || "hunt"}">
    <div class="shop-head">
      <div class="ticon">${taskIconHTML(t.id, "⚔️")}</div>
      <div class="tinfo"><div class="tname">${t.name}</div><div class="tdesc">${t.desc}</div></div>
      <button type="button" class="mini sweep-toggle" aria-controls="${key}-options">选项 ▸</button>
    </div>
    <div class="shop-body hidden" id="${key}-options">
      <div class="settings-row">
        <div class="settings-row-copy"><b id="${key}-element-label">属性</b></div>
        <div class="settings-row-content dd-slot sweep-element-slot" role="group" aria-labelledby="${key}-element-label"><div class="dd-loading">加载中…</div></div>
      </div>
      <div class="settings-row">
        <div class="settings-row-copy"><b id="${key}-scene-label">关卡</b><div class="sweep-option-update" role="status"></div></div>
        <div class="settings-row-content dd-slot sweep-scene-slot" role="group" aria-labelledby="${key}-scene-label" aria-live="polite"><div class="dd-loading">加载中…</div></div>
      </div>
      <div class="settings-row">
        <div class="settings-row-copy"><b id="${key}-team-label">队伍</b></div>
        <div class="settings-row-content dd-slot sweep-team-slot" role="group" aria-labelledby="${key}-team-label"><div class="dd-loading">加载中…</div></div>
      </div>
      <div class="settings-row">
        <label class="settings-row-copy" for="${key}-count"><b>扫荡次数</b></label>
        <div class="count-box">
          <button type="button" class="count-btn" data-d="-1" aria-label="减少扫荡次数"><svg aria-hidden="true"><use href="#ui-minus"></use></svg></button>
          <input type="number" inputmode="numeric" min="1" max="999" step="1" class="count-in sweep-count" id="${key}-count" value="${cfg.count}">
          <span class="count-unit">次</span>
          <button type="button" class="count-btn" data-d="1" aria-label="增加扫荡次数"><svg aria-hidden="true"><use href="#ui-plus"></use></svg></button>
        </div>
      </div>
      <div class="settings-row">
        <label class="settings-row-copy" for="${key}-quick"><b>使用快速战斗券</b></label>
        <label class="target-score-toggle">
          <input type="checkbox" role="switch" class="sweep-quick" id="${key}-quick" ${cfg.quick ? "checked" : ""}>
          <span class="target-score-switch" aria-hidden="true"></span>
        </label>
      </div>
      <div class="settings-row">
        <label class="settings-row-copy" for="${key}-sale"><b>装备自动分解</b></label>
        <label class="target-score-toggle">
          <input type="checkbox" role="switch" class="auto-equipment-sale" id="${key}-sale" ${cfg.autoSale ? "checked" : ""}>
          <span class="target-score-switch" aria-hidden="true"></span>
        </label>
      </div>
      <div class="story-panel-actions"><button type="button" class="btn primary sweep-start" disabled>▶ 开始扫荡</button></div>
      <div class="sweep-summary" id="sweepSummary-${t.id}"></div>
    </div>
  </div>`;
}

async function bindSweepWidget(id) {
  const root = $(`sweep-${id}`);
  if (!root) return;
  root._sweepAccount = activeAccount;
  const body = root.querySelector(".shop-body");
  const toggle = root.querySelector(".sweep-toggle");
  const load = () => loadSweepOptions(root);
  bindAccountPanel(toggle, body, `manual:${id}`, { onOpen: load, onRestore: load });

  const cntIn = root.querySelector(".sweep-count");
  cntIn.addEventListener("input", () => { cntIn.value = cntIn.value.replace(/[^0-9]/g, "").slice(0, 3); });
  cntIn.addEventListener("blur", () => { cntIn.value = clampCount(cntIn.value); setSweepCfg(id, { count: parseInt(cntIn.value) }); });
  root.querySelectorAll(".count-btn").forEach((btn) =>
    btn.addEventListener("click", () => {
      cntIn.value = clampCount((parseInt(cntIn.value) || 5) + parseInt(btn.dataset.d));
      setSweepCfg(id, { count: parseInt(cntIn.value) });
    })
  );

  root.querySelector(".auto-equipment-sale").onchange = e => setSweepCfg(id, {autoSale: e.target.checked});
  const quick = root.querySelector(".sweep-quick");
  if (quick) quick.addEventListener("change", () => setSweepCfg(id, { quick: quick.checked }));

  root.querySelector(".sweep-start").addEventListener("click", () => {
    if (ACCOUNTS[activeAccount]?.sweepRuns?.[id]) return requestSweepStop(id, activeAccount);
    if (root.dataset.loaded) runSweep(id);
  });
  updateSweepButton(root);
}

function renderSweepOptions(root, { elements = [], scenes = [], teams = [] }) {
  const id = root.dataset.sweepTask;
  const elementSlot = root.querySelector(".sweep-element-slot");
  const sceneSlot = root.querySelector(".sweep-scene-slot");
  const teamSlot = root.querySelector(".sweep-team-slot");
  const cfg = getSweepCfg(id);
  const teamOpts = teams.length
    ? teams.map((t) => ({ val: t.id, label: t.name }))
    : [{ val: "", label: "（无已保存的队伍）" }];
  const teamVal = teams.some((t) => t.id === cfg.teamId) ? cfg.teamId : teamOpts[0].val;
  const elementOpts = elements.map((e) => ({ val: e.id, label: e.name, element: e.id }));
  const savedScene = scenes.find((scene) => scene.id === cfg.sceneId);
  const elementVal = elements.some((e) => e.id === cfg.element)
    ? cfg.element : savedScene?.element || elementOpts[0]?.val || "";

  const renderSceneSelect = (element, preferredScene = "") => {
    const sceneOpts = elements.length
      ? scenes.filter((s) => s.element === element).map((s) => ({ val: s.id, label: s.name }))
      : scenes.map((s) => ({ val: s.id, label: s.name, element: s.element }));
    const sceneVal = sceneOpts.some((s) => s.val === preferredScene) ? preferredScene : sceneOpts[0]?.val || "";
    sceneSlot.innerHTML = dropdownHTML("sweep-scene", sceneOpts, sceneVal, "暂无已解锁关卡");
    bindDropdown(sceneSlot.querySelector(".dropdown"), (value) => setSweepCfg(id, { sceneId: value }));
    setSweepCfg(id, { ...(elements.length && { element }), sceneId: sceneVal });
  };

  elementSlot.innerHTML = dropdownHTML("sweep-element", elementOpts, elementVal, "暂无可选属性");
  bindDropdown(elementSlot.querySelector(".dropdown"), (value) => renderSceneSelect(value));
  renderSceneSelect(elementVal, cfg.sceneId);
  teamSlot.innerHTML = dropdownHTML("sweep-team", teamOpts, teamVal);
  bindDropdown(teamSlot.querySelector(".dropdown"), (value) => setSweepCfg(id, { teamId: value }));
  setSweepCfg(id, { teamId: teamVal });
  root.dataset.loaded = "1";
  updateSweepButton(root);
}

function reloadSweepAfterStateSync(email) {
  setAccountOptionCache("sweepOptionsVersion", {}, email);
  if (email !== activeAccount) return;
  document.querySelectorAll("[data-sweep-task]").forEach((root) => {
    if (!root.querySelector(".shop-body").classList.contains("hidden")) void loadSweepOptions(root);
  });
}

async function loadSweepOptions(root) {
  const email = root._sweepAccount;
  const isCurrent = () => root.isConnected && activeAccount === email;
  if (!isCurrent() || root.dataset.loading) return;
  const cacheKey = `sweep:${root.dataset.sweepTask}`;
  const cacheVersion = () => accountOptionCache("sweepOptionsVersion", email);
  const version = cacheVersion();
  const cached = accountOptionCache(cacheKey, email);
  if (cached && !root.dataset.loaded) renderSweepOptions(root, cached.options);
  if (cached && cached.version === version) return;

  const sceneSlot = root.querySelector(".sweep-scene-slot");
  const update = root.querySelector(".sweep-option-update");
  const hasOptions = !!root.dataset.loaded;
  root.dataset.loading = "1";
  if (!hasOptions) {
    for (const slot of root.querySelectorAll(".dd-slot")) showOptionLoadFeedback(slot, "加载中…");
  } else if (update.childElementCount) {
    showOptionLoadFeedback(update, "加载中…");
  }
  try {
    const options = await api(`/api/sweep/options?kind=${encodeURIComponent(root.dataset.kind)}&account=${encodeURIComponent(email)}`);
    if (!isCurrent() || version !== cacheVersion()) return;
    renderSweepOptions(root, options);
    setAccountOptionCache(cacheKey, { options, version }, email);
    showOptionLoadFeedback(update, "");
  } catch (e) {
    if (!isCurrent() || version !== cacheVersion()) return;
    const retry = () => loadSweepOptions(root);
    if (hasOptions) {
      showOptionLoadFeedback(update, "更新失败", retry, true);
    } else {
      showOptionLoadFeedback(sceneSlot, "加载失败", retry);
      for (const slot of root.querySelectorAll(".sweep-element-slot, .sweep-team-slot")) {
        showOptionLoadFeedback(slot, "等待重新加载");
      }
    }
    logRequestFailure(email, "加载扫荡选项失败", e);
  } finally {
    delete root.dataset.loading;
    if (isCurrent() && version !== cacheVersion() && !root.querySelector(".shop-body").classList.contains("hidden")) {
      void loadSweepOptions(root);
    }
  }
}

// 同一账号的讨伐和元素独立运行，按钮和分解批次跟随发起时的账号及任务。
function stopAccountSweeps(email) {
  for (const id of Object.keys(ACCOUNTS[email]?.sweepRuns || {})) requestSweepStop(id, email);
}

// 与基本信息页共用发起账号的最新体力，包含自然恢复和紧急任务最终清理的消耗。
function logStageSummary(email, name, detail, tone, lastKnown = false) {
  const account = ACCOUNTS[email];
  if (!account) return;
  const gauge = account.resourceGauges?.stamina ?? account.status?.stamina;
  const connected = account.connection?.connected !== false;
  let balance = "剩余体力待同步";
  if (Number.isFinite(gauge?.current)) {
    const { current } = resourceGaugeValue(gauge, Date.now(), connected && !lastKnown);
    balance = `剩余体力 ${current}` + (lastKnown || !connected ? "（上次同步）" : "");
  }
  logTo(email, `[${name}] ${filterEscape(detail)}，${balance}`, tone);
}

function logStorySummary(email, name, result) {
  if (result.lines?.length) logResult({ ...result, name }, "", email);
  const detail = result.detail || (result.ok ? "自动推关完成" : "自动推关已停止");
  const cleared = result.completedScenes;
  const count = Array.isArray(cleared) ? `，本次通关 ${cleared.length} 关` : "";
  logStageSummary(email, name, detail + count, result.ok ? "ok" : "warn");
}

function logSweepRound(email, name, index, result) {
  if (result.precheckStop) return { detail: result.detail, tone: "warn" };
  if (result.ok || result.lines?.length) logResult({ ...result, name }, `第${index}次·`, email);
  if (!result.ok) {
    return { detail: `第 ${index} 次：${result.detail || "未获得掉落，停止扫荡"}`, tone: "err" };
  }
  return null;
}

function logSweepSummary(email, name, summary, done, total, stop) {
  const count = `${done}/${total} 次`;
  if (summary && email === activeAccount) summary.textContent = `完成 ${count}`;
  const reason = stop?.detail || (done < total ? "已停止扫荡" : "");
  const detail = [reason, `已完成 ${count}`].filter(Boolean).join("，");
  logStageSummary(email, name, detail, stop?.tone || (reason ? "warn" : "ok"), stop?.lastKnown);
}

function sweepFailure(error) {
  const detail = requestFailure(error.networkError ? "扫荡失败" : "扫荡出错", error);
  return { detail, tone: "err", lastKnown: true };
}

function updateSweepButton(root) {
  const email = root._sweepAccount;
  const running = ACCOUNTS[email]?.sweepRuns?.[root.dataset.sweepTask];
  const stopping = running?.stopRequested;
  const button = root.querySelector(".sweep-start");
  button.disabled = running ? !!stopping : !root.dataset.loaded;
  button.classList.toggle("task-stop-button", !!running);
  button.textContent = stopping ? "停止中…" : running ? "停止" : "▶ 开始扫荡";
}

async function runSweep(id) {
  const email = activeAccount;
  const account = ACCOUNTS[email];
  if (!account || account.removing || account.refreshPending || account.sweepRuns?.[id]) return;
  const cfg = getSweepCfg(id);
  if (!cfg.sceneId || !cfg.teamId) return log("请先选择关卡和队伍", "err");
  const root = $(`sweep-${id}`);
  const taskName = (TASKS.find((x) => x.id === id) || {}).name || "扫荡";
  const summary = $(`sweepSummary-${id}`);
  const runs = account.sweepRuns ||= Object.create(null);
  const status = taskLog.start(email, root.dataset.kind === "elf" ? "元素探索" : "讨伐扫荡", cfg.count);
  const run = runs[id] = { stopRequested: false, requestId: null, revision: account.stateRevision };
  const current = () => ACCOUNTS[email] === account && runs[id] === run && run.revision === account.stateRevision;
  const stopped = () => run.stopRequested || !current();
  updateSweepButton(root);
  const sceneName = (root.querySelector(".sweep-scene .dd-cur")?.textContent || cfg.sceneId).trim();
  logTo(email, `开始${taskName}：${sceneName} × ${cfg.count} 次`);
  let batchId;
  let done = 0;
  let stop = null;
  try {
    if (cfg.autoSale) batchId = await startSaleBatch(email);
    for (let i = 1; i <= cfg.count; i++) {
      await waitRequestDelayBetweenIterations(i, stopped);
      if (stopped()) break;
      status.progress(i);
      run.requestId = Array.from(crypto.getRandomValues(new Uint32Array(2)), n => n.toString(16).padStart(8, "0")).join("");
      const r = await api("/api/sweep/run", { account: email, sceneId: cfg.sceneId, teamId: cfg.teamId, quick: cfg.quick,
        sweepRun: { kind: root.dataset.kind, requestId: run.requestId, round: i,
          epoch: account.inventoryTargetEpoch, revision: run.revision }, ...(batchId && {batchId}) });
      run.requestId = null;
      if (!current() || r.cancelled) break;
      if (r.status) applyStatus(email, r.status, r.nextClaims);
      stop = logSweepRound(email, taskName, i, r);
      if (stop) break;
      done++;
      if (stopped()) break;
    }
  } catch (e) {
    stop = sweepFailure(e);
  } finally {
    if (batchId) {
      status.progress(null, "装备自动分解");
      await finishSaleBatch(email, batchId);
    }
    status.finish();
    if (current()) logSweepSummary(email, taskName, summary, done, cfg.count, stop);
    delete runs[id];
    if (ACCOUNTS[email] === account) {
      const currentRoot = $("sweep-" + id);
      if (email === activeAccount && currentRoot?._sweepAccount === email) updateSweepButton(currentRoot);
      refreshAccountStatus(email);
    }
  }
}

function requestSweepStop(id, email) {
  const run = ACCOUNTS[email]?.sweepRuns?.[id];
  if (!run || run.stopRequested) return;
  run.stopRequested = true;
  if (run.requestId) {
    void api("/api/tasks/cancel-wait", { account: email, requestIds: [run.requestId] }).catch(() => {});
  }
  const root = $(`sweep-${id}`);
  if (root?._sweepAccount === email) updateSweepButton(root);
}

// ---------- 虚构深渊：两波自由配队 ----------
// 这里只保存角色引用；开始时由后端按当前登录快照补齐装备/神器等战斗字段。
const ABYSS_LS = "ark_abyss_cfg";
const ABYSS_FIRST_SCENE = "MysteriousRealm_1";
const ABYSS_DEFAULT_REPEAT_COUNT = 1500;
const abyssModeKey = (email = activeAccount) => `ark_abyss_page::${email || "_"}`;
const abyssMode = () => frontendStorageGet(abyssModeKey()) === "repeat" ? "repeat" : "challenge";
const abyssLsKey = (mode = abyssMode()) => `${mode === "repeat" ? "ark_abyss_repeat" : ABYSS_LS}::${activeAccount || "_"}`;
const abyssRunning = {};
const abyssCancelling = {};
const abyssBattleState = {};
const abyssRequests = {};
const abyssRepeatProgress = {};
const abyssRewarding = {};
const abyssState = {};
const abyssPickerFilters = new Map();
let abyssPickerState = null;

function storedAbyssCfg(mode) {
  try { return JSON.parse(frontendStorageGet(abyssLsKey(mode))) || {}; } catch { return {}; }
}
function getAbyssCfg(mode = abyssMode(), savedRepeat = {}) {
  const value = storedAbyssCfg(mode);
  const wave = key => Array.from({length: 4}, (_, i) => (value?.[key] ?? savedRepeat.waves?.[key])?.[i] || null);
  const repeatCount = value?.repeatCount ?? savedRepeat.repeatCount;
  return {
    sceneId: mode === "repeat" ? ABYSS_FIRST_SCENE : value?.sceneId || "",
    upper: wave("upper"), lower: wave("lower"), autoAdvance: mode === "challenge" && value?.autoAdvance === true,
    ...(mode === "repeat" && {
      repeatCount: Number.isSafeInteger(repeatCount) && repeatCount > 0 ? repeatCount : ABYSS_DEFAULT_REPEAT_COUNT,
      stopWhenAffinityMaxed: (value?.stopWhenAffinityMaxed ?? savedRepeat.stopWhenAffinityMaxed) !== false,
    }),
  };
}
function setAbyssCfg(patch, mode = abyssMode()) {
  frontendStorageSet(abyssLsKey(mode), JSON.stringify({ ...storedAbyssCfg(mode), ...patch }));
}
function abyssRoleId(role) {
  const raw = role?.roleId ?? role?._id ?? role?.id ?? role?.RoleID ?? "";
  if (raw && typeof raw === "object") return String(raw.$oid ?? raw.oid ?? raw.id ?? "");
  return String(raw);
}
function abyssRoleName(role) { return role?.name || role?.Name || role?.id || role?._id || "未知角色"; }
function abyssRoleAvatar(role) { return role?.avatar || role?.Avatar || role?.icon || role?.Icon || ""; }
function abyssRoleList(data) {
  const source = data?.roles ?? data?.heroes ?? data?.characters ?? data?.roster?.heroes ?? activeAcc()?.roster?.heroes;
  return Array.isArray(source) ? source.filter((role) => abyssRoleId(role)) : [];
}
function abyssAffinityDisplay(intimacy) {
  const { level, points, next } = intimacy || {};
  const known = Number.isInteger(level) && level > 0 && Number.isFinite(points) && Number.isFinite(next) && next >= 0;
  const label = known ? `亲密度 ${level} 级，${next === 0 ? "已满级" : `${points}/${next}`}` : "亲密度暂无数据";
  const fill = !known ? 0 : next === 0 ? 100 : Math.min(100, Math.max(0, 100 * points / next));
  const semantics = known
    ? `role="meter" aria-label="亲密度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(fill)}" aria-valuetext="${label}"`
    : `role="img" aria-label="${label}"`;
  const html = `<span class="abyss-affinity" ${semantics} title="${label}">
    <svg class="abyss-affinity-heart" viewBox="0 0 24 24" aria-hidden="true"><use href="#nav-heart"></use><text x="12" y="10.26">${known ? level : "—"}</text></svg>
    <span class="abyss-affinity-bar" aria-hidden="true"><i style="width:${fill}%"></i></span></span>`;
  return { label, html };
}
function abyssRoleCard(role, selected, disabled, position = "", training = false) {
  const id = abyssRoleId(role), name = abyssRoleName(role), avatar = abyssRoleAvatar(role);
  const wave = position ? (position.startsWith("上") ? "upper" : "lower") : "";
  const affinity = training ? abyssAffinityDisplay(role.intimacy) : null;
  const label = [name, role.level != null ? `等级 ${role.level}` : "", role.grade ? `潜能 ${role.grade}` : "", affinity?.label, position ? `已编入${position}，再次点击移除` : "", disabled ? "暂不可选择" : ""].filter(Boolean).join("，");
  return `<button type="button" class="hero-card abyss-role-option${selected ? " selected" : ""}" data-role-id="${filterEscape(id)}" data-abyss-wave="${wave}" aria-label="${filterEscape(label)}" title="${filterEscape(label)}" aria-pressed="${selected}" ${disabled ? "disabled" : ""}>
    ${heroPortraitHTML({ ...role, id, name, avatar })}${selected ? `<span class="abyss-role-check${position ? " has-position" : ""}" aria-hidden="true">${filterEscape(position || "✓")}</span>` : ''}
    ${training ? `<span class="abyss-role-name">${filterEscape(name)}</span>${affinity.html}` : ""}
  </button>`;
}
function renderAbyssWidget(t) {
  const cfg = getAbyssCfg();
  const running = abyssRunning[activeAccount], cancelling = abyssCancelling[activeAccount], rewarding = abyssRewarding[activeAccount];
  return `<div class="shop-widget abyss-widget" id="abyss-${t.id}">
    <div class="shop-head"><div class="ticon">${taskIconHTML(t.id, "🌌")}</div>
      <div class="tinfo"><div class="tname">${t.name}</div><div class="tdesc">${t.desc}</div></div>
      <button type="button" class="mini abyss-toggle">选项 ▸</button></div>
    <div class="shop-body hidden">
      <div class="abyss-page-head"><div class="b-tabs act-tabs" role="tablist" aria-label="虚构深渊模式">
        <button type="button" class="b-tab" role="tab" data-abyss-mode="challenge">关卡挑战</button>
        <button type="button" class="b-tab" role="tab" data-abyss-mode="repeat">重复战斗</button>
      </div><button type="button" class="act-options-refresh abyss-options-refresh" title="重新加载深渊选项" aria-label="重新加载深渊选项"><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="#ui-rotate-cw"></use></svg></button></div>
      <div class="abyss-repeat-head" data-abyss-page="repeat">
        <p class="abyss-repeat-intro">重复挑战第一关，提升团员亲密度。</p>
        <button type="button" class="mini abyss-autofill" title="按亲密度从高到低填入未满的培养团员">自动填入</button>
      </div>
      <div class="shop-row col" data-abyss-page="challenge"><span class="shop-lbl">深渊关卡</span>
        <div class="dd-slot abyss-scene-slot"><div class="dd-loading">展开时加载…</div></div></div>
      <details class="abyss-effects hidden" ${window.innerWidth > 680 ? "open" : ""}>
        <summary><span>关卡特殊效果</span><span class="abyss-effects-scene"></span><svg class="abyss-effects-chevron" viewBox="0 0 24 24" aria-hidden="true"><use href="#ui-chevron-down"></use></svg></summary>
        <div class="abyss-effects-content" aria-live="polite"></div>
      </details>
      <div class="abyss-team-grid">
        ${abyssWaveHTML(t.id, "upper", "上半", cfg.upper)}
        ${abyssWaveHTML(t.id, "lower", "下半", cfg.lower)}
      </div>
      <label class="quick-ticket-toggle target-score-toggle abyss-auto-row" data-abyss-page="challenge">
        <input type="checkbox" role="switch" class="abyss-auto-advance" ${cfg.autoAdvance ? "checked" : ""} ${running || rewarding ? "disabled" : ""}>
        <span class="target-score-switch" aria-hidden="true"></span><span>自动推关</span>
      </label>
      <div class="abyss-repeat-settings story-options-layout" data-abyss-page="repeat">
        <div class="settings-row">
          <label class="settings-row-copy" for="abyss-count-${t.id}"><b>重复次数</b></label>
          <div class="count-box">
            <button type="button" class="count-btn" data-d="-1" aria-label="减少重复次数"><svg aria-hidden="true"><use href="#ui-minus"></use></svg></button>
            <input type="number" inputmode="numeric" min="1" step="1" class="count-in abyss-repeat-count" id="abyss-count-${t.id}">
            <span class="count-unit">次</span>
            <button type="button" class="count-btn" data-d="1" aria-label="增加重复次数"><svg aria-hidden="true"><use href="#ui-plus"></use></svg></button>
          </div>
        </div>
        <div class="settings-row">
          <label class="settings-row-copy" for="abyss-stop-affinity-${t.id}"><b>亲密满后自动停止</b></label>
          <label class="target-score-toggle">
            <input type="checkbox" role="switch" class="abyss-stop-affinity" id="abyss-stop-affinity-${t.id}">
            <span class="target-score-switch" aria-hidden="true"></span>
          </label>
        </div>
      </div>
      <div class="abyss-repeat-status" data-abyss-page="repeat" role="status"></div>
      <div class="abyss-actions">
        <button type="button" class="btn abyss-rewards" data-abyss-page="challenge" ${running || rewarding ? "disabled" : ""}><svg viewBox="0 0 24 24" aria-hidden="true"><use href="#ui-gift"></use></svg><span>${rewarding ? "领取中…" : "奖励领取"}</span></button>
        <button type="button" class="btn primary abyss-start${running ? " task-stop-button" : ""}" ${cancelling || rewarding ? "disabled" : ""}>${cancelling ? "中止中…" : running ? "中止挑战" : "▶ 开始挑战"}</button>
      </div>
      <div class="sweep-summary abyss-summary" id="abyssSummary-${t.id}"></div>
      <div class="abyss-battle-progress${abyssBattleState[activeAccount] ? "" : " hidden"}" aria-label="战斗进度">${abyssBattleHTML(abyssBattleState[activeAccount])}</div>
    </div>
  </div>`;
}
function renderAbyssEffects(id) {
  const root = $(`abyss-${id}`);
  const host = root?.querySelector(".abyss-effects");
  if (!host) return;
  const state = abyssState[id];
  const scene = state?.account === activeAccount
    && abyssMode() === "challenge" ? state.scenes?.find((item) => item.id === getAbyssCfg("challenge").sceneId) : null;
  host.classList.toggle("hidden", !scene);
  const content = host.querySelector(".abyss-effects-content");
  host.querySelector(".abyss-effects-scene").textContent = scene?.name || "";
  if (!scene) { content.innerHTML = ""; return; }
  if (!scene.effects) {
    content.innerHTML = '<p class="abyss-effect-empty">关卡效果暂未提供</p>';
    return;
  }
  content.innerHTML = [ ["upper", "上半"], ["lower", "下半"] ].map(([wave, label]) => {
    const groups = scene.effects[wave] || {};
    return `<section class="abyss-effect-wave" aria-label="${label}特殊效果"><h4>${label}</h4>
      ${[ ["bonuses", "增益"], ["restrictions", "限制"] ].map(([group, title]) => {
        const effects = groups[group] || [];
        return `<div class="abyss-effect-group ${group}" role="group" aria-label="${title}">
          ${effects.length ? `<ul>${effects.map((effect) => `<li${effect.descriptionMissing ? ` class="abyss-effect-missing" title="效果编号：${filterEscape(effect.id)}"` : ""}>${filterEscape(effect.description)}</li>`).join("")}</ul>` : '<p class="abyss-effect-empty">无</p>'}
        </div>`;
      }).join("")}</section>`;
  }).join("");
}
function abyssBattleHTML(progress, labels = {}) {
  if (!progress) return "";
  const cards = (members) => (members || []).map((member) => {
    const value = Number(member.hpPercent);
    const percent = member.dead || !Number.isFinite(value) ? 0 : Math.max(0, Math.min(100, value));
    const name = member.name || member.staticId || "未知角色";
    const label = `${name}，生命 ${percent}%${member.dead ? "，已死亡" : ""}`;
    return `<div class="abyss-battle-member${member.dead ? " dead" : ""}" data-unit-id="${filterEscape(member.id)}" title="${filterEscape(label)}">
      ${heroPortraitHTML({ name: member.avatar ? name : "?", avatar: member.avatar })}
      <div class="abyss-hp-bar" role="progressbar" aria-label="${filterEscape(label)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span style="width:${percent}%"></span></div>
      <span class="abyss-hp-percent">${percent}%</span>
    </div>`;
  }).join("");
  const stage = /^MysteriousRealm_(\d+)$/.exec(String(progress.sceneId || ""));
  const sceneLabel = labels.sceneLabel ?? (stage ? `第 ${Number(stage[1])} 关` : "");
  const waveLabel = labels.waveLabel ?? (Number(progress.wave) === 1 ? "下半" : "上半");
  return `${sceneLabel ? `<div class="abyss-battle-scene">${filterEscape(sceneLabel)}</div>` : ""}<div class="abyss-battle-wave" aria-live="polite">${filterEscape(waveLabel)}</div>
    <div class="abyss-battle-side enemies"><span class="abyss-battle-label">敌方</span><div class="abyss-battle-members">${cards(progress.enemies)}</div></div>
    <div class="abyss-battle-side allies"><span class="abyss-battle-label">我方</span><div class="abyss-battle-members">${cards(progress.allies)}</div></div>`;
}

function renderStoryBattle(host, battle, stageName = "") {
  const html = battle ? abyssBattleHTML(battle, { sceneLabel: stageName, waveLabel: `第 ${Number(battle.wave) + 1} 波` }) : "";
  if (host._battleHTML !== html) {
    host.innerHTML = html;
    host._battleHTML = html;
  }
  host.classList.toggle("hidden", !battle);
}

function abyssAverageTimeText(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  const total = Math.round(seconds);
  const minutes = Math.floor(total / 60);
  const duration = minutes ? `${minutes}分${String(total % 60).padStart(2, "0")}秒` : `${total}秒`;
  return ` · 场均耗时 ${duration}`;
}
function renderAbyssBattle(id) {
  const root = $(`abyss-${id}`);
  if (!root) return;
  const mode = abyssMode(), repeat = mode === "repeat";
  const busy = !!(abyssRunning[activeAccount] || abyssRewarding[activeAccount]);
  const filling = root.dataset.autofill === "1";
  const state = abyssState[id], counter = abyssRepeatProgress[activeAccount];
  let teamChanged = false;
  if (repeat && state?.account === activeAccount && counter?.members) {
    for (const member of counter.members) {
      const role = state.roleMap[member.roleId];
      if (!role || (role.level === member.level && role.intimacy?.level === member.intimacy?.level
        && role.intimacy?.points === member.intimacy?.points && role.intimacy?.next === member.intimacy?.next)) continue;
      role.level = member.level;
      role.intimacy = member.intimacy;
      teamChanged = true;
    }
  }
  if (root.dataset.mode !== mode) {
    root.dataset.mode = mode;
    root.querySelectorAll("[data-abyss-page]").forEach(el => el.classList.toggle("hidden", el.dataset.abyssPage !== mode));
    root.querySelectorAll("[data-abyss-mode]").forEach(tab => {
      const selected = tab.dataset.abyssMode === mode;
      tab.classList.toggle("active", selected);
      tab.setAttribute("aria-selected", String(selected));
    });
    root.querySelector(".abyss-summary").textContent = "";
    renderAbyssEffects(id);
    teamChanged = true;
  }
  if (teamChanged) renderAbyssSlots(id);
  const firstOpen = state?.account === activeAccount && state.scenes.some(scene => scene.id === ABYSS_FIRST_SCENE);
  const note = root.querySelector(".abyss-repeat-status");
  const total = counter?.repeatCount == null ? "" : `/${counter.repeatCount}`;
  const nextNote = !repeat ? "" : counter && abyssRunning[activeAccount] ? `已完成 ${counter.completed}${total} 场${counter.maxedTargets == null ? "" : ` · 亲密已满 ${counter.maxedTargets}/6 人`}${abyssAverageTimeText(counter.avgBattleSeconds)}`
    : root.dataset.loadError ? "关卡读取失败，可点击右上角刷新" : root.dataset.loaded && !firstOpen ? "第一关尚未开放" : "";
  if (note.textContent !== nextNote) note.textContent = nextNote;
  root.querySelectorAll("[data-abyss-mode], .abyss-slot").forEach(el => el.disabled = busy || filling);
  root.querySelector(".abyss-autofill").disabled = busy || filling || root.dataset.loading === "1";
  const progress = abyssBattleState[activeAccount];
  const host = root.querySelector(".abyss-battle-progress");
  const html = abyssBattleHTML(progress);
  if (host && host._battleHTML !== html) {
    host.innerHTML = html;
    host._battleHTML = html;
    host.classList.toggle("hidden", !progress);
  }
  const button = root.querySelector(".abyss-start");
  if (button) {
    button.disabled = !!(abyssCancelling[activeAccount] || abyssRewarding[activeAccount] || (repeat && !busy && (!firstOpen || filling)));
    button.classList.toggle("task-stop-button", !!abyssRunning[activeAccount]);
    button.textContent = abyssCancelling[activeAccount] ? "中止中…" : abyssRunning[activeAccount] ? "中止挑战" : repeat ? "▶ 开始重复战斗" : "▶ 开始挑战";
  }
  const rewards = root.querySelector(".abyss-rewards");
  if (rewards) {
    rewards.disabled = !!(abyssRunning[activeAccount] || abyssRewarding[activeAccount]);
    rewards.querySelector("span").textContent = abyssRewarding[activeAccount] ? "领取中…" : "奖励领取";
  }
  const autoAdvance = root.querySelector(".abyss-auto-advance");
  if (autoAdvance) {
    autoAdvance.checked = getAbyssCfg().autoAdvance;
    autoAdvance.disabled = !!(abyssRunning[activeAccount] || abyssRewarding[activeAccount]);
  }
  if (repeat) {
    const cfg = getAbyssCfg("repeat");
    const count = root.querySelector(".abyss-repeat-count");
    if (document.activeElement !== count || busy) count.value = counter?.repeatCount ?? cfg.repeatCount;
    root.querySelector(".abyss-stop-affinity").checked = counter?.stopWhenAffinityMaxed ?? cfg.stopWhenAffinityMaxed;
    root.querySelectorAll(".abyss-repeat-settings :is(button, input)").forEach(el => el.disabled = busy);
  }
}
function applyAbyssBattle(email, battle) {
  if (!battle || typeof battle.running !== "boolean") return;
  const externalRepeatEnded = !battle.running && abyssRepeatProgress[email] && !abyssRequests[email];
  abyssRunning[email] = !!(battle.running || abyssRequests[email]);
  if (battle.running) {
    const mode = battle.mode === "repeat" ? "repeat" : "challenge";
    if (frontendStorageGet(abyssModeKey(email)) !== mode) frontendStorageSet(abyssModeKey(email), mode);
    if (mode === "repeat") abyssRepeatProgress[email] = {
      repeatCount: battle.repeatCount ?? abyssRepeatProgress[email]?.repeatCount,
      stopWhenAffinityMaxed: battle.stopWhenAffinityMaxed ?? abyssRepeatProgress[email]?.stopWhenAffinityMaxed,
      completed: battle.completed ?? 0, maxedTargets: battle.maxedTargets, members: battle.members,
      avgBattleSeconds: battle.avgBattleSeconds,
    };
    if (abyssPickerState?.account === email) closeAbyssPicker(false);
  } else if (!abyssRunning[email]) delete abyssRepeatProgress[email];
  if (!abyssRunning[email]) abyssCancelling[email] = false;
  if (battle.running && battle.progress) abyssBattleState[email] = battle.progress;
  else delete abyssBattleState[email];
  if (email === activeAccount) document.querySelectorAll(".abyss-widget").forEach((root) => renderAbyssBattle(root.id.slice(6)));
  if (externalRepeatEnded) {
    setAccountOptionCache("abyss:abyss_auto", null, email);
    const root = email === activeAccount && $("abyss-abyss_auto");
    if (root) {
      delete root.dataset.loaded;
      if (!root.querySelector(".shop-body").classList.contains("hidden")) void loadAbyssOptions("abyss_auto", true);
    }
  }
}
function abyssSceneStarsHTML(scene) {
  const stars = Array.isArray(scene?.stars) ? scene.stars : [];
  const earned = Array.from({ length: 4 }, (_, index) => stars[index] === true || Number(stars[index]) > 0);
  const count = earned.filter(Boolean).length;
  return `<span class="abyss-scene-stars" aria-label="通关星级 ${count} / 4">${earned.map((hasStar) => `<span class="${hasStar ? "earned" : "unearned"}" aria-hidden="true">${hasStar ? "★" : "☆"}</span>`).join("")}</span>`;
}
function abyssSlotHTML(id, wave, index, roleId) {
  const role = roleId ? ((abyssState[id]?.account === activeAccount && abyssState[id].roleMap?.[roleId])
    || activeAcc()?.roster?.heroes?.find((item) => abyssRoleId(item) === roleId)) : null;
  const name = role ? abyssRoleName(role) : roleId || "空槽";
  const roleMarkup = roleId
    ? heroPortraitHTML({ ...role, id: roleId, name: role ? name : "?", avatar: abyssRoleAvatar(role) })
    : '<span class="abyss-slot-plus">＋</span>';
  const detail = role ? [role.level != null ? `等级 ${role.level}` : "", role.grade ? `潜能 ${role.grade}` : ""].filter(Boolean).join("，") : "";
  const purpose = index ? `培养 ${index}` : "主力";
  const repeat = abyssMode() === "repeat";
  const affinity = repeat && roleId ? abyssAffinityDisplay(role?.intimacy) : null;
  const label = [`${wave === "upper" ? "上半" : "下半"}${repeat ? purpose : `位置 ${index + 1}`}：${name}`, detail, affinity?.label].filter(Boolean).join("，");
  const slot = `<button type="button" class="abyss-slot${roleId ? " filled" : ""}" data-wave="${wave}" data-index="${index}" data-role-id="${filterEscape(roleId || "")}" aria-label="${filterEscape(label)}" title="${filterEscape(label)}">${roleMarkup}</button>`;
  return repeat ? `<div class="abyss-training-slot"><span>${purpose}</span>${slot}${affinity?.html || ""}</div>` : slot;
}
function abyssWaveHTML(id, wave, label, picks) {
  return `<section class="abyss-wave" data-wave="${wave}"><div class="abyss-wave-title"><span>${label}</span></div><div class="abyss-slots">${picks.map((roleId, index) => abyssSlotHTML(id, wave, index, roleId)).join("")}</div></section>`;
}
function abyssPicks(cfg) { return [...cfg.upper, ...cfg.lower].filter(Boolean); }
function abyssPayload(cfg) {
  return { sceneId: cfg.sceneId, scene_id: cfg.sceneId, upper: cfg.upper, lower: cfg.lower,
    waves: { upper: cfg.upper, lower: cfg.lower }, autoAdvance: cfg.autoAdvance };
}
function abyssEnsurePicker() {
  let modal = $("abyssRolePicker");
  if (modal) return modal;
  modal = document.createElement("div");
  modal.id = "abyssRolePicker";
  modal.className = "abyss-picker-modal hidden";
  modal.setAttribute("role", "dialog");
  modal.setAttribute("aria-modal", "true");
  modal.setAttribute("aria-labelledby", "abyssPickerTitle");
  modal.innerHTML = `<button type="button" class="abyss-picker-backdrop" data-abyss-close tabindex="-1" aria-label="关闭角色选择"></button>
    <div class="abyss-picker-dialog">
      <div class="abyss-picker-head"><h3 id="abyssPickerTitle">编辑深渊队伍</h3><button type="button" class="scheme-import-close" data-abyss-close title="关闭" aria-label="关闭角色选择"><svg aria-hidden="true"><use href="#ui-x"></use></svg></button></div>
      <div class="abyss-picker-top">
      <div class="abyss-picker-teams" aria-label="上下半队伍"></div>
      ${ownedCharacterFiltersHTML("abyss", "abyss-picker-filters")}
      </div>
      <div class="abyss-picker-list"></div>
      <div class="abyss-picker-footer"><p class="abyss-picker-hint" role="status" aria-live="polite"></p><div class="abyss-picker-actions"><button type="button" class="btn primary" data-abyss-close>完成</button></div></div>
    </div>`;
  document.body.appendChild(modal);
  bindCharacterSearchInput(modal.querySelector("[data-abyss-search]"), modal.querySelector("[data-abyss-search-clear]"), value => {
    if (abyssPickerState?.mode !== "repeat") return;
    abyssPickerState.filters.query = value;
    renderAbyssPicker();
  });
  modal.addEventListener("click", (event) => {
    if (Date.now() < (abyssPickerState?.suppressClickUntil || 0)) { event.preventDefault(); return; }
    if (event.target.closest("[data-abyss-close]")) return closeAbyssPicker();
    const context = abyssPickerState;
    if (!context || context.account !== activeAccount) return closeAbyssPicker(false);
    const remove = event.target.closest("[data-abyss-remove-slot]");
    if (remove) {
      const cfg = getAbyssCfg();
      cfg[remove.dataset.wave][Number(remove.dataset.index)] = null;
      context.wave = remove.dataset.wave;
      context.index = Number(remove.dataset.index);
      commitAbyssPicker(cfg);
      return;
    }
    const slot = event.target.closest("[data-abyss-team-slot]");
    if (slot) {
      const target = { wave: slot.dataset.wave, index: Number(slot.dataset.index) };
      context.wave = target.wave;
      context.index = target.index;
      renderAbyssPicker();
      modal.querySelector(`[data-abyss-team-slot][data-wave="${target.wave}"][data-index="${target.index}"]`)?.focus();
      return;
    }
    const filter = event.target.closest("[data-abyss-filter]");
    if (filter && !filter.disabled) {
      updateCharacterFilter(context.filters, filter.dataset.abyssFilter, filter.dataset.value);
      renderAbyssPicker();
      modal.querySelector(`[data-abyss-filter="${filter.dataset.abyssFilter}"][data-value="${filter.dataset.value}"]`)?.focus();
      return;
    }
    if (event.target.closest("[data-abyss-filter-retry]")) return void loadAbyssPickerFilters(context);
    const status = event.target.closest("[data-abyss-status-filter]");
    if (status && !status.disabled) {
      openCharacterStatusFilter({ trigger: status, ui: context.ui, statuses: context.filters.statuses, onApply: (statuses) => {
        if (abyssPickerState !== context || context.account !== activeAccount) return;
        context.filters.statuses = statuses;
        renderAbyssPicker();
      } });
      return;
    }
    const button = event.target.closest(".abyss-role-option[data-role-id]");
    if (!button || button.disabled || !$(`abyss-${context.id}`)?.isConnected) return;
    const next = button.dataset.roleId;
    if (!(abyssState[context.id]?.roles || []).some((role) => abyssRoleId(role) === next)) return;
    const updated = getAbyssCfg();
    const occupied = ["upper", "lower"].find((wave) => updated[wave].includes(next));
    if (occupied) {
      context.wave = occupied;
      context.index = updated[occupied].indexOf(next);
      updated[context.wave][context.index] = null;
    } else {
      if (context.index == null) return;
      updated[context.wave][context.index] = next;
      advanceAbyssPickerSlot(context, updated);
    }
    commitAbyssPicker(updated);
    modal.querySelector(`.abyss-role-option[data-role-id="${next}"]`)?.focus({ preventScroll: true });
  });
  modal.addEventListener("dragstart", (event) => event.preventDefault());
  modal.addEventListener("pointerdown", (event) => {
    const context = abyssPickerState;
    if (!context || context.account !== activeAccount || !event.isPrimary || event.button !== 0 || context.drag
      || event.target.closest("[data-abyss-remove-slot]")) return;
    const slot = event.target.closest("[data-abyss-team-slot]");
    if (!slot || !getAbyssCfg()[slot.dataset.wave][Number(slot.dataset.index)]) return;
    context.drag = { source: { wave: slot.dataset.wave, index: Number(slot.dataset.index) }, slot,
      pointerId: event.pointerId, startX: event.clientX, startY: event.clientY, rect: slot.getBoundingClientRect() };
    slot.setPointerCapture(event.pointerId);
  });
  modal.addEventListener("pointermove", (event) => {
    const context = abyssPickerState, drag = context?.drag;
    if (!drag || event.pointerId !== drag.pointerId) return;
    if (!drag.preview && Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) < 8) return;
    event.preventDefault();
    if (!drag.preview) {
      const preview = drag.preview = drag.slot.cloneNode(true);
      preview.classList.add("abyss-drag-preview");
      preview.removeAttribute("data-abyss-team-slot");
      preview.removeAttribute("aria-pressed");
      preview.setAttribute("aria-hidden", "true");
      preview.tabIndex = -1;
      preview.style.width = `${drag.rect.width}px`;
      preview.style.height = `${drag.rect.height}px`;
      modal.appendChild(preview);
      drag.slot.classList.add("dragging");
    }
    drag.preview.style.left = `${event.clientX - (drag.startX - drag.rect.left)}px`;
    drag.preview.style.top = `${event.clientY - (drag.startY - drag.rect.top)}px`;
    const hit = document.elementFromPoint(event.clientX, event.clientY);
    const slot = hit?.closest(".abyss-editor-cell")?.querySelector("[data-abyss-team-slot]");
    modal.querySelectorAll(".drag-over").forEach((el) => el.classList.remove("drag-over"));
    drag.target = slot && modal.contains(slot) ? { wave: slot.dataset.wave, index: Number(slot.dataset.index) } : null;
    slot?.classList.add("drag-over");
  });
  modal.addEventListener("pointerup", (event) => {
    const context = abyssPickerState, drag = context?.drag;
    if (!drag || event.pointerId !== drag.pointerId) return;
    const moved = !!drag.preview, target = drag.target;
    cancelAbyssPickerDrag(context);
    if (!moved) return;
    event.preventDefault();
    context.suppressClickUntil = Date.now() + 250;
    if (target) moveAbyssPickerSlot(drag.source, target);
  });
  for (const type of ["pointercancel", "lostpointercapture"]) modal.addEventListener(type, (event) => {
    if (abyssPickerState?.drag?.pointerId === event.pointerId) cancelAbyssPickerDrag();
  });
  document.addEventListener("keydown", (event) => {
    if (modal.classList.contains("hidden") || !$("encyclopediaStatusModal")?.classList.contains("hidden")) return;
    if (event.key === "Escape") { event.preventDefault(); closeAbyssPicker(); }
    else if (event.key === "Tab") {
      const controls = [...modal.querySelectorAll(".abyss-picker-dialog button:not(:disabled)")].filter((el) => el.getClientRects().length);
      const first = controls[0], last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if ((!event.shiftKey && document.activeElement === last) || !modal.contains(document.activeElement)) { event.preventDefault(); first?.focus(); }
    }
  });
  return modal;
}
function openAbyssPicker(id, wave, index) {
  if (abyssRunning[activeAccount] || abyssRewarding[activeAccount]) return;
  const modal = abyssEnsurePicker();
  const mode = abyssMode(), key = JSON.stringify([activeAccount, mode]);
  modal.classList.toggle("abyss-training-picker", mode === "repeat");
  modal.querySelector("#abyssPickerTitle").textContent = mode === "repeat" ? "重复战斗队伍" : "编辑深渊队伍";
  if (!abyssPickerFilters.has(key)) abyssPickerFilters.set(key, mode === "repeat"
    ? { statuses: [], query: "" } : { element: "ALL", job: "ALL", statuses: [] });
  const context = abyssPickerState = { id, mode, wave, index, originWave: wave, originIndex: index, account: activeAccount,
    filters: abyssPickerFilters.get(key), returnFocus: document.activeElement, ...ownedCharacterCatalog() };
  renderAbyssPicker();
  modal.classList.remove("hidden");
  document.body.classList.add("abyss-picker-open");
  modal.querySelector(".scheme-import-close")?.focus();
  void loadAbyssPickerFilters(context);
}
function closeAbyssPicker(restoreFocus = true) {
  const context = abyssPickerState;
  cancelAbyssPickerDrag(context);
  if (ENCYCLOPEDIA_STATE.statusContext?.trigger?.closest("#abyssRolePicker")) closeEncyclopediaStatusFilter(false);
  $("abyssRolePicker")?.classList.add("hidden");
  document.body.classList.remove("abyss-picker-open");
  abyssPickerState = null;
  if (restoreFocus && context) {
    const slot = $(`abyss-${context.id}`)?.querySelector(`.abyss-slot[data-wave="${context.originWave}"][data-index="${context.originIndex}"]`);
    (slot || (context.returnFocus?.isConnected ? context.returnFocus : null))?.focus();
  }
}
async function loadAbyssPickerFilters(context) {
  context.loading = true;
  context.error = false;
  renderAbyssPicker();
  try {
    const index = await loadEncyclopediaIndex({ collection: "characters" });
    Object.assign(context, ownedCharacterCatalog(index));
  } catch (error) {
    context.error = true;
    console.warn("读取深渊角色筛选资料失败：", error);
  } finally {
    context.loading = false;
    if (abyssPickerState === context && context.account === activeAccount) renderAbyssPicker();
  }
}
function renderAbyssPicker() {
  const context = abyssPickerState, modal = $("abyssRolePicker");
  if (!context || !modal || context.account !== activeAccount) return;
  cancelAbyssPickerDrag(context);
  const { id } = context;
  const roles = abyssState[id]?.account === activeAccount ? abyssState[id].roles : [];
  const cfg = getAbyssCfg(), positions = new Map();
  for (const wave of ["upper", "lower"]) cfg[wave].forEach((roleId, index) => {
    if (roleId) positions.set(roleId, `${wave === "upper" ? "上" : "下"}${index + 1}`);
  });
  renderAbyssPickerTeams();
  const repeat = context.mode === "repeat";
  modal.querySelector("[data-abyss-search-row]").classList.toggle("hidden", !repeat);
  const filtered = filterOwnedCharacters(modal, "abyss", roles, context, repeat ? null : ["element", "job"]);
  modal.querySelector(".abyss-picker-list").innerHTML = filtered.length
    ? filtered.map((role) => abyssRoleCard(role, positions.has(abyssRoleId(role)), context.index == null && !positions.has(abyssRoleId(role)), positions.get(abyssRoleId(role)), context.mode === "repeat")).join("")
    : `<div class="roster-empty abyss-picker-empty">${roles.length ? "暂无符合筛选条件的角色" : "暂无可用角色，请先刷新账号数据"}</div>`;
}

function advanceAbyssPickerSlot(context, cfg) {
  const next = Array.from({ length: 4 }, (_, offset) => (context.index + 1 + offset) % 4).find((index) => !cfg[context.wave][index]);
  if (next != null) { context.index = next; return; }
  const other = context.wave === "upper" ? "lower" : "upper";
  const otherIndex = cfg[other].findIndex((roleId) => !roleId);
  if (otherIndex >= 0) { context.wave = other; context.index = otherIndex; }
  else context.index = null;
}

function commitAbyssPicker(cfg) {
  const context = abyssPickerState;
  if (!context || context.account !== activeAccount) return;
  setAbyssCfg({ upper: cfg.upper, lower: cfg.lower });
  renderAbyssSlots(context.id);
  renderAbyssPicker();
}

function moveAbyssPickerSlot(source, target) {
  const context = abyssPickerState;
  if (!context || context.account !== activeAccount) return;
  const cfg = getAbyssCfg();
  const roleId = cfg[source.wave][source.index];
  if (!roleId) return;
  cfg[source.wave][source.index] = cfg[target.wave][target.index];
  cfg[target.wave][target.index] = roleId;
  context.wave = target.wave;
  context.index = target.index;
  commitAbyssPicker(cfg);
}

function cancelAbyssPickerDrag(context = abyssPickerState) {
  const drag = context?.drag;
  if (!drag) return;
  context.drag = null;
  drag.preview?.remove();
  drag.slot.classList.remove("dragging");
  $("abyssRolePicker")?.querySelectorAll(".drag-over").forEach((el) => el.classList.remove("drag-over"));
  if (drag.slot.hasPointerCapture(drag.pointerId)) drag.slot.releasePointerCapture(drag.pointerId);
}

function renderAbyssPickerTeams() {
  const context = abyssPickerState, modal = $("abyssRolePicker");
  if (!context || !modal || context.account !== activeAccount) return;
  const cfg = getAbyssCfg();
  modal.querySelector(".abyss-picker-teams").innerHTML = ["upper", "lower"].map((wave) => {
    const label = wave === "upper" ? "上半" : "下半";
    return `<section class="abyss-editor-wave" data-abyss-wave="${wave}"><div class="abyss-editor-wave-title"><strong>${label}</strong><small>${cfg[wave].filter(Boolean).length} / 4</small></div><div class="abyss-editor-slots">${cfg[wave].map((roleId, index) => {
      const role = abyssState[context.id]?.roleMap?.[roleId];
      const active = context.wave === wave && context.index === index;
      const name = role ? abyssRoleName(role) : roleId || "空槽";
      const position = context.mode === "repeat" ? (index ? `培养${index}` : "主力") : index + 1;
      return `<div class="abyss-editor-cell"><button type="button" class="abyss-editor-slot${roleId ? " filled" : ""}${active ? " active" : ""}" data-abyss-team-slot data-wave="${wave}" data-index="${index}" aria-pressed="${active}" aria-label="${filterEscape(`${label}位置 ${position}，${name}`)}" title="${filterEscape(name)}">${role ? heroPortraitHTML({ ...role, name, avatar: abyssRoleAvatar(role) }) : roleId ? `<span class="abyss-slot-label">${filterEscape(roleId)}</span>` : '<span class="abyss-slot-plus">＋</span>'}<span class="abyss-editor-position" aria-hidden="true">${position}</span></button>${roleId ? `<button type="button" class="abyss-editor-remove" data-abyss-remove-slot data-wave="${wave}" data-index="${index}" aria-label="${filterEscape(`移除${label}位置 ${position}的${name}`)}" title="移除角色"><svg aria-hidden="true"><use href="#ui-x"></use></svg></button>` : ""}</div>`;
    }).join("")}</div></section>`;
  }).join("");
  const hint = modal.querySelector(".abyss-picker-hint");
  hint.textContent = context.index != null && context.mode === "repeat"
    ? `${context.wave === "upper" ? "上半" : "下半"} · ${context.index === 0 ? "选择一位高练度主力" : `选择培养团员 ${context.index}`}`
    : context.index == null ? "两队已满。可拖动调整位置，或点击已选角色移除。"
    : `${context.wave === "upper" ? "上半" : "下半"} ${context.index + 1}：${cfg[context.wave][context.index] ? "点击角色替换" : "点击角色加入"}；拖动队伍头像调整位置。`;
}
function renderAbyssSlots(id) {
  const root = $(`abyss-${id}`); if (!root) return;
  const cfg = getAbyssCfg();
  root.querySelectorAll(".abyss-wave").forEach((waveEl) => {
    const wave = waveEl.dataset.wave;
    waveEl.querySelector(".abyss-slots").innerHTML = cfg[wave].map((roleId, index) => abyssSlotHTML(id, wave, index, roleId)).join("");
  });
  root.querySelectorAll(".abyss-slot").forEach((slot) => slot.addEventListener("click", () => openAbyssPicker(id, slot.dataset.wave, Number(slot.dataset.index))));
}
async function autofillAbyssTraining(id) {
  const root = $(`abyss-${id}`), account = activeAccount;
  if (!root || abyssMode() !== "repeat" || root.dataset.autofill || abyssRunning[account] || abyssRewarding[account]) return;
  root.dataset.autofill = "1";
  renderAbyssBattle(id);
  try {
    const state = await loadAbyssOptions(id, true);
    if (!state || !root.isConnected || activeAccount !== account || abyssMode() !== "repeat"
        || abyssRunning[account] || abyssRewarding[account]) return;
    const cfg = getAbyssCfg("repeat");
    const mains = [cfg.upper[0], cfg.lower[0]];
    // 同一团员的多个实例共享亲密度，只占一个培养位；主力也会获得亲密度。
    const used = new Set(mains.map(roleId => state.roleMap[roleId]?.staticId));
    const candidates = state.roles.filter(role => role.staticId && role.intimacy?.next > 0)
      .sort((a, b) => b.intimacy.level - a.intimacy.level || b.intimacy.points - a.intimacy.points);
    const picks = [];
    for (const role of candidates) {
      if (used.has(role.staticId) || mains.includes(abyssRoleId(role))) continue;
      used.add(role.staticId);
      picks.push(abyssRoleId(role));
      if (picks.length === 6) break;
    }
    for (const [index, wave] of ["upper", "lower"].entries()) {
      for (let slot = 1; slot <= 3; slot++) cfg[wave][slot] = picks[index * 3 + slot - 1] ?? null;
    }
    setAbyssCfg({ upper: cfg.upper, lower: cfg.lower }, "repeat");
    renderAbyssSlots(id);
    if (picks.length < 6) showMessageToast(`已填入 ${picks.length}/6 位培养团员，剩余位置可手动选择`, "info");
  } finally {
    delete root.dataset.autofill;
    if (root.isConnected && activeAccount === account) renderAbyssBattle(id);
  }
}
async function loadAbyssOptions(id, refresh = false) {
  const root = $(`abyss-${id}`); if (!root || (root.dataset.loading === "1" && !refresh)) return;
  const account = activeAccount;
  const cacheKey = `abyss:${id}`;
  const cached = !refresh && accountOptionCache(cacheKey, account);
  const request = root._abyssOptionsRequest = {};
  root.dataset.loading = "1";
  root.querySelector(".abyss-autofill").disabled = true;
  const sceneSlot = root.querySelector(".abyss-scene-slot"), refreshBtn = root.querySelector(".abyss-options-refresh");
  if (refreshBtn) { refreshBtn.disabled = true; refreshBtn.classList.add("loading"); }
  try {
    const data = cached || await api("/api/abyss/options");
    if (activeAccount !== account || !root.isConnected || root._abyssOptionsRequest !== request) return;
    if (!cached) setAccountOptionCache(cacheKey, data, account);
    const scenes = Array.isArray(data.scenes) ? data.scenes : (Array.isArray(data.levels) ? data.levels : []);
    const cfg = getAbyssCfg("challenge");
    // 账号配置也保存在后端，首次在新设备打开时用后端快照恢复本地配队。
    // 已存在本地配置时优先保留用户当前浏览器里的编辑内容。
    const saved = data?.config;
    if (frontendStorageGet(abyssLsKey("challenge")) == null) cfg.autoAdvance = saved?.autoAdvance === true;
    if (!cfg.sceneId && saved?.sceneId) cfg.sceneId = saved.sceneId;
    if (!cfg.upper.some(Boolean) && Array.isArray(saved?.waves?.upper)) {
      cfg.upper = Array.from({ length: 4 }, (_, i) => saved.waves.upper[i] || null);
    }
    if (!cfg.lower.some(Boolean) && Array.isArray(saved?.waves?.lower)) {
      cfg.lower = Array.from({ length: 4 }, (_, i) => saved.waves.lower[i] || null);
    }
    setAbyssCfg(cfg, "challenge");
    if (data.repeatConfig) setAbyssCfg(getAbyssCfg("repeat", data.repeatConfig), "repeat");
    const autoAdvance = root.querySelector(".abyss-auto-advance");
    if (autoAdvance) autoAdvance.checked = cfg.autoAdvance;
    const sceneOpts = scenes.map((scene) => ({
      val: scene.id || scene.sceneId || scene.StaticID,
      label: `<span class="abyss-scene-label"><span class="abyss-scene-name">${filterEscape(scene.name || scene.label || scene.id)}</span>${abyssSceneStarsHTML(scene)}</span>`,
    }));
    const sceneVal = cfg.sceneId && sceneOpts.some((s) => s.val === cfg.sceneId) ? cfg.sceneId : sceneOpts[0]?.val || "";
    setAbyssCfg({ sceneId: sceneVal }, "challenge");
    sceneSlot.innerHTML = dropdownHTML("abyss-scene", sceneOpts, sceneVal, "暂无已解锁的虚构深渊关卡");
    bindDropdown(sceneSlot.querySelector(".dropdown"), (value) => {
      setAbyssCfg({ sceneId: value }, "challenge");
      renderAbyssEffects(id);
    });
    const roles = abyssRoleList(data);
    const roleMap = Object.fromEntries(roles.map((role) => [abyssRoleId(role), role]));
    abyssState[id] = { roles, roleMap, scenes, account };
    renderAbyssEffects(id);
    renderAbyssSlots(id);
    root.dataset.loaded = "1";
    delete root.dataset.loadError;
    return abyssState[id];
  } catch (error) {
    if (activeAccount !== account || !root.isConnected || root._abyssOptionsRequest !== request) return;
    root.dataset.loadError = "1";
    delete root.dataset.loaded;
    sceneSlot.innerHTML = `<div class="dd-loading err">加载失败：${filterEscape(error.message)}</div>`;
    const roles = activeAcc()?.roster?.heroes || [];
    abyssState[id] = { roles, roleMap: Object.fromEntries(roles.map((role) => [abyssRoleId(role), role])), scenes: [], account };
    renderAbyssEffects(id);
    renderAbyssSlots(id);
    logRequestFailure(activeAccount, "加载虚构深渊选项失败", error);
  } finally {
    if (root._abyssOptionsRequest === request) {
      root.dataset.loading = "0";
      if (refreshBtn) { refreshBtn.disabled = false; refreshBtn.classList.remove("loading"); }
      if (activeAccount === account && root.isConnected) {
        renderAbyssBattle(id);
        if (abyssPickerState?.id === id) renderAbyssPicker();
      }
    }
  }
}
function bindAbyssWidget(id) {
  const root = $(`abyss-${id}`); if (!root) return;
  const body = root.querySelector(".shop-body"), toggle = root.querySelector(".abyss-toggle");
  const load = async () => {
    if (!root.dataset.loaded) await loadAbyssOptions(id);
  };
  bindAccountPanel(toggle, body, `manual:${id}`, { onOpen: load, onRestore: load });
  root.querySelector(".abyss-options-refresh")?.addEventListener("click", () => loadAbyssOptions(id, true));
  root.querySelector(".abyss-autofill").addEventListener("click", () => autofillAbyssTraining(id));
  root.querySelector(".abyss-start")?.addEventListener("click", () => runAbyss(id));
  root.querySelector(".abyss-rewards")?.addEventListener("click", () => claimAbyssRewards(id));
  root.querySelectorAll("[data-abyss-mode]").forEach(tab => tab.addEventListener("click", () => {
    if (abyssRunning[activeAccount] || abyssRewarding[activeAccount]) return;
    frontendStorageSet(abyssModeKey(), tab.dataset.abyssMode);
    renderAbyssBattle(id);
  }));
  root.querySelector(".abyss-auto-advance")?.addEventListener("change", (event) => setAbyssCfg({ autoAdvance: event.target.checked }));
  const count = root.querySelector(".abyss-repeat-count");
  const saveCount = (delta = 0) => {
    const current = getAbyssCfg("repeat").repeatCount;
    const value = count.valueAsNumber;
    const next = Math.max(1, (Number.isSafeInteger(value) ? value : current) + delta);
    count.value = Number.isSafeInteger(next) ? next : current;
    setAbyssCfg({ repeatCount: count.valueAsNumber }, "repeat");
  };
  count.addEventListener("change", () => saveCount());
  root.querySelectorAll(".abyss-repeat-settings .count-btn").forEach(btn =>
    btn.addEventListener("click", () => saveCount(Number(btn.dataset.d))));
  root.querySelector(".abyss-stop-affinity").addEventListener("change", event =>
    setAbyssCfg({ stopWhenAffinityMaxed: event.target.checked }, "repeat"));
  renderAbyssBattle(id);
}
async function claimAbyssRewards(id) {
  const email = activeAccount;
  if (!email || abyssRunning[email] || abyssRewarding[email]) return;
  abyssRewarding[email] = true;
  renderAbyssBattle(id);
  try {
    const result = await api("/api/abyss/rewards", { account: email });
    if (result.status) applyStatus(email, result.status, result.nextClaims);
    logResult({ ...result, name: "深渊奖励" }, "", email);
    if (activeAccount === email) {
      const summary = $(`abyss-${id}`)?.querySelector(".abyss-summary");
      if (summary) summary.textContent = result.detail || (result.ok ? "奖励领取完成" : "奖励领取失败");
    }
  } catch (error) {
    logRequestFailure(email, "深渊奖励领取失败", error);
    if (activeAccount === email) {
      const summary = $(`abyss-${id}`)?.querySelector(".abyss-summary");
      if (summary) summary.textContent = "奖励领取失败";
    }
  } finally {
    delete abyssRewarding[email];
    if (activeAccount === email) renderAbyssBattle(id);
  }
}
async function runAbyss(id) {
  const email = activeAccount; if (!email) return;
  if (abyssRewarding[email]) return;
  if (abyssRunning[email]) {
    if (abyssCancelling[email]) return;
    abyssCancelling[email] = true;
    const button = $(`abyss-${id}`)?.querySelector(".abyss-start");
    if (button) { button.disabled = true; button.textContent = "中止中…"; }
    try {
      const result = await api("/api/abyss/cancel", { account: email });
      if (!result.running) {
        abyssCancelling[email] = false;
        logTo(email, "挑战正在启动或已结束，请稍后确认运行状态", "info");
      }
    }
    catch (error) {
      abyssCancelling[email] = false;
      logRequestFailure(email, "中止深渊失败", error);
    } finally {
      if (activeAccount === email && !abyssCancelling[email]) renderAbyssBattle(id);
    }
    return;
  }
  const cfg = getAbyssCfg();
  const repeat = abyssMode() === "repeat";
  if (repeat && (cfg.upper.includes(null) || cfg.lower.includes(null))) {
    return showMessageToast("请为上半和下半各选择 1 位主力和 3 位培养团员", "warn");
  }
  if (!cfg.sceneId) return logTo(email, "请先选择深渊关卡", "err");
  if (!cfg.upper.some(Boolean) || !cfg.lower.some(Boolean)) return logTo(email, "上半和下半都至少需要 1 名角色", "err");
  const picks = abyssPicks(cfg); if (new Set(picks).size !== picks.length) return logTo(email, "上下半不能使用重复角色", "err");
  const root = $(`abyss-${id}`), button = root?.querySelector(".abyss-start"), summary = root?.querySelector(".abyss-summary");
  const request = {};
  abyssRequests[email] = request;
  if (repeat) {
    abyssRepeatProgress[email] = { completed: 0, repeatCount: cfg.repeatCount, stopWhenAffinityMaxed: cfg.stopWhenAffinityMaxed };
    logTo(email, `[深渊重复战斗] 开始挑战第一关，最多 ${cfg.repeatCount} 场，亲密满后自动停止${cfg.stopWhenAffinityMaxed ? "已开启" : "已关闭"}`);
  }
  delete abyssBattleState[email];
  if (summary) summary.textContent = "";
  abyssRunning[email] = true; if (button) { button.disabled = false; button.textContent = "中止挑战"; button.classList.add("task-stop-button"); }
  renderAbyssBattle(id);
  const status = taskLog.start(email, repeat ? "深渊重复战斗" : cfg.autoAdvance ? "深渊自动推关" : "虚构深渊");
  try {
    const result = await api("/api/abyss/run", { ...abyssPayload(cfg), account: email,
      ...(repeat && { mode: "repeat", repeatCount: cfg.repeatCount, stopWhenAffinityMaxed: cfg.stopWhenAffinityMaxed }) });
    if (result.status) applyStatus(email, result.status, result.nextClaims);
    const detail = (result.detail || (result.ok ? "挑战完成" : "挑战失败"))
      + (repeat ? abyssAverageTimeText(result.result?.avgBattleSeconds) : "");
    logResult({ ...result, detail, name: repeat ? "深渊重复战斗" : (TASKS.find((task) => task.id === id) || {}).name || "虚构深渊" }, "", email);
    if (summary?.isConnected && activeAccount === email) summary.textContent = detail;
  } catch (error) {
    logRequestFailure(email, "虚构深渊执行失败", error);
    if (summary?.isConnected && activeAccount === email) summary.textContent = "执行失败";
  } finally {
    status.finish();
    if (abyssRequests[email] === request) delete abyssRequests[email];
    abyssRunning[email] = false;
    abyssCancelling[email] = false;
    delete abyssBattleState[email];
    delete abyssRepeatProgress[email];
    setAccountOptionCache(`abyss:${id}`, null, email);
    if (activeAccount === email) {
      renderAbyssBattle(id);
      if ($(`abyss-${id}`)?.dataset.loaded === "1") await loadAbyssOptions(id, true);
    }
  }
}

// ---------- 活动关卡自定义控件（含助战好友选择） ----------
// 配置按账号命名空间（关卡/队伍/助战 各账号不同）
const ACT_LS = "ark_activity_cfg"; // {count, sceneId, teamId, supportCuid, quick, urgentEnabled, urgentSpecializations}
const actLsKey = () => `${ACT_LS}::${activeAccount || "_"}`;
function getActCfg() {
  try {
    const v = JSON.parse(frontendStorageGet(actLsKey())) || {};
    const legacyUrgent = ["gold", "catalyst"].includes(v.urgentSpecialization)
      ? [v.urgentSpecialization] : ["gold", "catalyst"];
    const urgentSpecializations = Array.isArray(v.urgentSpecializations)
      ? [...new Set(v.urgentSpecializations.filter((mode) => ["gold", "catalyst"].includes(mode)))]
      : legacyUrgent;
    return {
      count: v.count || 5, sceneId: v.sceneId || "", teamId: v.teamId || "",
      mode: ["progress", "rewards"].includes(v.mode) ? v.mode : "sweep", family: v.family || "",
      supportCuid: v.supportCuid || "", supportName: v.supportName || "", supportHero: v.supportHero || null,
      quick: v.quick !== false, autoSale: v.autoSale === true,
      urgentEnabled: v.urgentEnabled !== false,
      urgentSpecializations,
    };
  } catch {
    return {
      count: 5, sceneId: "", teamId: "", supportCuid: "", supportName: "", supportHero: null, quick: true,
      mode: "sweep", family: "",
      urgentEnabled: true, urgentSpecializations: ["gold", "catalyst"],
    };
  }
}
function setActCfg(patch) {
  frontendStorageSet(actLsKey(), JSON.stringify({ ...getActCfg(), ...patch }));
}

function closeActivityUrgentHelp(scope = document) {
  scope.querySelectorAll("[data-urgent-help-text]").forEach((item) => item.classList.add("hidden"));
  scope.querySelectorAll("[data-urgent-help]").forEach((item) => item.setAttribute("aria-expanded", "false"));
}

function renderActivityWidget(t) {
  const cfg = getActCfg();
  const urgentModes = [
    ["gold", "金币特化", "赏金任务"],
    ["catalyst", "催化剂特化", "催化剂特化任务"],
  ];
  return `<div class="shop-widget sweep-host story-options-layout activity-story-widget" id="act-${t.id}" data-activity-task="${t.id}">
    <div class="shop-head">
      <div class="ticon">${taskIconHTML(t.id, "🎫")}</div>
      <div class="tinfo"><div class="tname">${t.name}</div><div class="tdesc">${t.desc}</div></div>
      <button type="button" class="mini act-toggle">选项 ▸</button>
    </div>
    <div class="shop-body hidden">
      <div class="b-tabs act-tabs" role="tablist" aria-label="活动关卡模式">
        <button type="button" class="b-tab${cfg.mode === "sweep" ? " active" : ""}" role="tab" aria-selected="${cfg.mode === "sweep"}" data-act-mode="sweep">扫荡</button>
        <button type="button" class="b-tab${cfg.mode === "progress" ? " active" : ""}" role="tab" aria-selected="${cfg.mode === "progress"}" data-act-mode="progress">自动推关</button>
        <button type="button" class="b-tab${cfg.mode === "rewards" ? " active" : ""}" role="tab" aria-selected="${cfg.mode === "rewards"}" data-act-mode="rewards">奖励领取</button>
      </div>
      <div class="act-rewards-only act-reward-actions${cfg.mode === "rewards" ? "" : " hidden"}">
        <div class="act-story-tracks"></div>
        <button type="button" class="btn primary" data-act-reward="story">领取故事奖励</button>
        <div class="act-achievements">
          <div class="settings-row">
            <div class="settings-row-copy"><b>成就任务</b><small data-act-reward-count="achievement">加载中…</small></div>
            <button type="button" class="mini act-achievement-toggle" aria-label="成就任务详情" aria-controls="act-achievements-${t.id}">详情 ▸</button>
          </div>
          <div class="act-achievement-bar" aria-hidden="true"><span></span><i></i></div>
          <div class="act-achievement-table hidden" id="act-achievements-${t.id}"></div>
        </div>
        <button type="button" class="btn primary" data-act-reward="achievement">领取成就奖励</button>
        <div class="act-reward-feedback" role="status"></div>
      </div>
      <div class="act-battle-only">
        <div class="settings-row act-progress-only">
          <div class="settings-row-copy"><b>活动</b><div class="act-option-update" role="status"></div></div>
          <div class="settings-row-content dd-slot act-family-slot"><div class="dd-loading">加载中…</div></div>
        </div>
        <div class="settings-row act-sweep-only">
          <div class="settings-row-copy"><b>活动关卡</b><div class="act-option-update" role="status"></div></div>
          <div class="settings-row-content dd-slot act-scene-slot"><div class="dd-loading">加载中…</div></div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><b>队伍</b></div>
          <div class="settings-row-content dd-slot act-team-slot"><div class="dd-loading">加载中…</div></div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy" id="act-support-label-${t.id}"><b>助战好友</b></div>
          <div class="settings-row-content" role="group" aria-labelledby="act-support-label-${t.id}">${supportSelectionHTML(`act-${t.id}`)}</div>
        </div>
        <div class="settings-row act-sweep-only">
          <label class="settings-row-copy" for="act-count-${t.id}"><b>扫荡次数</b></label>
          <div class="count-box">
            <button type="button" class="count-btn" data-d="-1" aria-label="减少扫荡次数"><svg aria-hidden="true"><use href="#ui-minus"></use></svg></button>
            <input type="number" inputmode="numeric" min="1" max="999" step="1" class="count-in act-count" id="act-count-${t.id}" value="${cfg.count}">
            <span class="count-unit">次</span>
            <button type="button" class="count-btn" data-d="1" aria-label="增加扫荡次数"><svg aria-hidden="true"><use href="#ui-plus"></use></svg></button>
          </div>
        </div>
        <div class="settings-row act-quick-row act-sweep-only">
          <label class="settings-row-copy" for="act-quick-${t.id}"><b>使用快速战斗券</b></label>
          <label class="target-score-toggle">
            <input type="checkbox" role="switch" class="act-quick" id="act-quick-${t.id}" ${cfg.quick ? "checked" : ""}>
            <span class="target-score-switch" aria-hidden="true"></span>
          </label>
        </div>
        <div class="settings-row">
          <label class="settings-row-copy" for="act-sale-${t.id}"><b>装备自动分解</b></label>
          <label class="target-score-toggle">
            <input type="checkbox" role="switch" class="auto-equipment-sale" id="act-sale-${t.id}" ${cfg.autoSale ? "checked" : ""}>
            <span class="target-score-switch" aria-hidden="true"></span>
          </label>
        </div>
        <div class="act-urgent-control act-sweep-only">
          <div class="settings-row">
            <label class="settings-row-copy" for="act-urgent-${t.id}"><b>清理紧急任务</b></label>
            <label class="target-score-toggle">
              <input type="checkbox" role="switch" class="act-urgent-enabled" id="act-urgent-${t.id}" aria-controls="act-urgent-modes-${t.id}" ${cfg.urgentEnabled ? "checked" : ""}>
              <span class="target-score-switch" aria-hidden="true"></span>
            </label>
          </div>
          <div class="act-urgent-modes${cfg.urgentEnabled ? "" : " hidden"}" id="act-urgent-modes-${t.id}" role="group" aria-label="紧急任务特化类型，可多选">
            ${urgentModes.map(([mode, name, task]) => `<div class="settings-row act-urgent-option">
              <div class="settings-row-copy act-urgent-copy">
                <label for="act-urgent-${mode}-${t.id}"><b>${name}</b></label>
                <button type="button" class="act-urgent-help" data-urgent-help="${mode}" aria-label="查看${name}说明" aria-expanded="false" aria-controls="act-urgent-help-${mode}-${t.id}">
                  <svg aria-hidden="true"><use href="#ui-circle-help"></use></svg>
                </button>
                <small class="hidden" id="act-urgent-help-${mode}-${t.id}" data-urgent-help-text="${mode}">发现${task}时立即完成；其它任务最多暂存两个以提高目标出现概率，本轮活动结束后统一清理。</small>
              </div>
              <label class="target-score-toggle">
                <input type="checkbox" role="switch" data-urgent-mode="${mode}" id="act-urgent-${mode}-${t.id}" ${cfg.urgentSpecializations.includes(mode) ? "checked" : ""}>
                <span class="target-score-switch" aria-hidden="true"></span>
              </label>
            </div>`).join("")}
          </div>
        </div>
        <div class="story-panel-actions"><button type="button" class="btn primary act-start">▶ 开始扫荡</button></div>
        <div class="sweep-summary" id="actSummary-${t.id}"></div>
      </div>
      <div class="act-progress-status hidden" aria-live="polite"></div>
      <div class="act-battle-progress abyss-battle-progress hidden" aria-label="活动战斗进度"></div>
    </div>
  </div>`;
}

const actProgressRunning = {};
const actProgressRequests = {};
const actProgressState = {};
const actProgressStopping = {};
const actRewarding = {};
const actRewardState = {};

function updateActivityMode(id) {
  const root = $(`act-${id}`);
  if (!root) return;
  const running = !!actProgressRunning[activeAccount];
  const mode = running ? "progress" : actRunning[activeAccount] ? "sweep" : getActCfg().mode;
  const progress = mode === "progress";
  const rewards = mode === "rewards";
  const busy = !!(running || actRunning[activeAccount] || actRewarding[activeAccount]);
  root.querySelectorAll(".act-sweep-only").forEach((node) => node.classList.toggle("hidden", mode !== "sweep"));
  root.querySelectorAll(".act-progress-only").forEach((node) => node.classList.toggle("hidden", !progress));
  root.querySelectorAll(".act-battle-only").forEach((node) => node.classList.toggle("hidden", rewards));
  root.querySelectorAll(".act-rewards-only").forEach((node) => node.classList.toggle("hidden", !rewards));
  root.querySelectorAll("[data-act-mode]").forEach((button) => {
    const selected = button.dataset.actMode === mode;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-selected", String(selected));
    button.disabled = busy;
  });
  const button = root.querySelector(".act-start");
  if (progress) {
    button.textContent = running ? (actProgressStopping[activeAccount] ? "停止中…" : "停止推关") : "▶ 开始推关";
    button.disabled = !!actProgressStopping[activeAccount];
    button.classList.toggle("task-stop-button", running);
  } else if (!actRunning[activeAccount]) {
    button.textContent = "▶ 开始扫荡";
    button.disabled = false;
    button.classList.remove("task-stop-button");
  }
  if (!busy) button.disabled = !root.dataset.loaded;
  root.querySelectorAll("[data-act-reward]").forEach((button) => {
    const kind = button.dataset.actReward;
    button.disabled = busy || root.dataset.rewardsLoading === "1" || !actRewardState[activeAccount];
    button.textContent = actRewarding[activeAccount] === kind ? "领取中…" : kind === "story" ? "领取故事奖励" : "领取成就奖励";
    const state = actRewardState[activeAccount]?.[kind];
    if (kind === "achievement") {
      const host = root.querySelector(".act-achievement-table");
      const summary = root.querySelector('[data-act-reward-count="achievement"]');
      summary.textContent = !state ? (root.dataset.rewardsLoading === "1" ? "加载中…" : "暂未获取状态")
        : state.total ? `已领 ${state.claimed}/${state.total}${state.claimable ? ` · ${state.claimable} 项可领取` : ""}` : "暂无活动成就";
      const bar = root.querySelector(".act-achievement-bar");
      bar.hidden = !state?.total;
      if (state?.total) {
        bar.firstElementChild.style.width = `${state.claimed / state.total * 100}%`;
        bar.lastElementChild.style.width = `${state.claimable / state.total * 100}%`;
      }
      if (!host.classList.contains("hidden") && host._achievementState !== state) {
        host.innerHTML = (state?.groups || []).map(group =>
          (state.groups.length > 1 ? `<div class="shop-lbl">${filterEscape(group.name)}</div>` : "") +
          `<table aria-label="${filterEscape(group.name)}成就"><tbody>${group.tasks.map(task => {
            const status = task.state === "claimed" ? "✓ 已领取" : task.state === "ready" ? "可领取" :
              Number.isFinite(task.count) && task.target ? `${Math.min(task.count, task.target)}/${task.target}` : "待同步";
            const name = task.label === "关卡完成次数" ? "累计通关" : task.label;
            const label = task.target > 1 ? `${name} ${task.target} 次` : name;
            return `<tr><th scope="row">${filterEscape(label)}</th><td class="${task.state === "ready" ? "ready" : ""}">${status}</td></tr>`;
          }).join("")}</tbody></table>`).join("");
        host._achievementState = state;
      }
    } else {
      const host = root.querySelector(".act-story-tracks");
      if (host._storyState !== state) {
        const html = (state?.tracks || []).map(track =>
          (state.tracks.length > 1 ? `<div class="shop-lbl">${filterEscape(track.name)}</div>` : "") +
          rewardTrackHTML(track.tiers, track.progress, {label: track.name + "故事进度", key: track.id})).join("");
        renderRewardTracks(host, html, activeAccount);
        host._storyState = state;
      }
    }
  });
  root.querySelectorAll(".dd-slot, .act-option-update, .act-reward-feedback").forEach((node) => {
    node.inert = busy;
  });
  root.querySelector(".support-open").disabled = busy;
  const status = root.querySelector(".act-progress-status");
  const state = actProgressState[activeAccount];
  status.classList.toggle("hidden", !progress || !state);
  if (state) {
    const wave = state.battle ? ` · 第 ${Number(state.battle.wave) + 1} 波` : "";
    status.textContent = `已通关 ${state.completed}/${state.total}${state.stageName ? ` · ${state.stageName}` : ""}${wave} · ${state.detail || ""}`;
  }
  const battle = progress && running ? state?.battle : null;
  renderStoryBattle(root.querySelector(".act-battle-progress"), battle, state?.stageName);
}

function showOptionLoadFeedback(container, message, retry, compact = false) {
  container.replaceChildren();
  if (!message) return;
  const feedback = document.createElement("div");
  if (!retry) {
    feedback.className = "dd-loading";
    feedback.textContent = message;
    container.append(feedback);
    return;
  }
  const button = document.createElement("button");
  button.type = "button";
  button.className = "act-options-retry";
  button.textContent = compact ? `${message} · 重试` : "重试";
  button.addEventListener("click", retry);
  if (compact) {
    container.append(button);
  } else {
    feedback.className = "act-load-error";
    const label = document.createElement("span");
    label.textContent = message;
    button.setAttribute("aria-label", `${message} · 重试`);
    feedback.append(label, button);
    container.append(feedback);
  }
}

function reloadActivityAfterStateChange(email, id = "activity_scene") {
  setAccountOptionCache(`activity:${id}`, null, email);
  if (email !== activeAccount) return;
  const root = $(`act-${id}`);
  if (root?._activityAccount !== email) return;
  root.dataset.stagesStale = "1";
  if (root.querySelector(".shop-body").classList.contains("hidden")) return;
  if (getActCfg().mode === "rewards") {
    root.dataset.rewardsStale = "1";
    void loadActivityRewards(id);
  } else {
    void loadActivityStages(id);
  }
}

async function loadActivityRewards(id) {
  const root = $(`act-${id}`);
  const email = activeAccount;
  if (!root || root.dataset.rewardsLoading === "1" || actRewarding[email]) return;
  delete root.dataset.rewardsStale;
  root.dataset.rewardsLoading = "1";
  const feedback = root.querySelector(".act-reward-feedback");
  showOptionLoadFeedback(feedback, actRewardState[email] && !feedback.childElementCount ? "" : "加载中…");
  updateActivityMode(id);
  try {
    const state = await api(`/api/activity/rewards/options?account=${encodeURIComponent(email)}`);
    if (activeAccount !== email || !root.isConnected || root.dataset.rewardsStale) return;
    actRewardState[email] = state;
    showOptionLoadFeedback(feedback, "");
  } catch (error) {
    if (activeAccount !== email || !root.isConnected || root.dataset.rewardsStale) return;
    showOptionLoadFeedback(feedback, actRewardState[email] ? "更新失败" : "加载失败", () => loadActivityRewards(id));
    logRequestFailure(email, "加载活动奖励失败", error);
  } finally {
    delete root.dataset.rewardsLoading;
    if (activeAccount === email && root.isConnected) {
      updateActivityMode(id);
      if (root.dataset.rewardsStale && getActCfg().mode === "rewards"
          && !root.querySelector(".shop-body").classList.contains("hidden")) void loadActivityRewards(id);
    }
  }
}

async function claimActivityRewards(id, kind) {
  const email = activeAccount;
  if (!email || actRewarding[email] || actRunning[email] || actProgressRunning[email]) return;
  actRewarding[email] = kind;
  updateActivityMode(id);
  try {
    const result = await api("/api/activity/rewards/claim", { account: email, kind });
    if (result.status) applyStatus(email, result.status, result.nextClaims);
    if (result.rewards) {
      actRewardState[email] = result.rewards;
      if (email === activeAccount) $(`act-${id}`)?.querySelector(".act-reward-feedback")?.replaceChildren();
    }
    logResult({ ...result, name: kind === "story" ? "活动故事奖励" : "活动成就奖励" }, "", email);
  } catch (error) {
    logRequestFailure(email, "活动奖励领取失败", error);
  } finally {
    delete actRewarding[email];
    if (activeAccount === email) {
      updateActivityMode(id);
      const root = $(`act-${id}`);
      if (root?.dataset.rewardsStale && getActCfg().mode === "rewards"
          && !root.querySelector(".shop-body").classList.contains("hidden")) void loadActivityRewards(id);
    }
    refreshAccountStatus(email);
  }
}

function applyActivityProgress(email, snapshot) {
  if (!snapshot) return false;
  const wasRunning = actProgressRunning[email];
  actProgressRunning[email] = !!(snapshot.running || actProgressRequests[email]);
  if (!actProgressRunning[email]) delete actProgressStopping[email];
  if (snapshot.progress) actProgressState[email] = snapshot.progress;
  if (activeAccount === email) updateActivityMode("activity_scene");
  return !!wasRunning && !actProgressRunning[email];
}

async function runActivityProgress(id) {
  const email = activeAccount;
  if (actProgressRunning[email]) {
    actProgressStopping[email] = true;
    updateActivityMode(id);
    try { await api("/api/activity/progress/cancel", { account: email }); }
    catch (error) { delete actProgressStopping[email]; logTo(email, error.message, "err"); updateActivityMode(id); }
    return;
  }
  if (actRunning[email]) return;
  const cfg = getActCfg();
  if (!cfg.family || !cfg.teamId) return log("请先选择活动和队伍", "err");
  const request = {};
  actProgressRequests[email] = request;
  actProgressRunning[email] = true;
  delete actProgressState[email];
  updateActivityMode(id);
  const status = taskLog.start(email, "活动自动推关");
  logTo(email, "开始活动自动推关", "info");
  try {
    const result = await api("/api/activity/progress/run", { account: email, family: cfg.family,
      teamId: cfg.teamId, supportCuid: cfg.supportCuid || null, ...(cfg.autoSale && {saleRule: saleRule(email)}) });
    applyActivityProgress(email, result.activityProgress);
    if (result.status) applyStatus(email, result.status, result.nextClaims);
    logStorySummary(email, "活动自动推关", result);
    if (actProgressState[email]) actProgressState[email] = { ...actProgressState[email], battle: null, detail: result.detail };
  } catch (error) {
    logStageSummary(email, "活动自动推关", error.message, "err", true);
    actProgressState[email] = { ...(actProgressState[email] || {completed: 0, total: "—"}), battle: null, detail: error.message };
  } finally {
    status.finish();
    if (actProgressRequests[email] === request) delete actProgressRequests[email];
    actProgressRunning[email] = false;
    delete actProgressStopping[email];
    if (email === activeAccount) updateActivityMode(id);
    reloadActivityAfterStateChange(email, id);
    refreshAccountStatus(email);
  }
}

function supportIdentityHTML(f, badge = "") {
  const cuid = filterEscape(f.cuid);
  const name = filterEscape(f.name || "无名");
  return `${heroPortraitHTML(f.hero || {})}
    <span class="sup-meta">
      <span class="sup-name"><span class="sup-nm">${name}</span>${badge}</span>
      <span class="sup-uid">UID ${cuid}</span>
    </span>`;
}

function supportCardHTML(f, selected, fav = false) {
  const cuid = filterEscape(f.cuid);
  const name = filterEscape(f.name || "无名");
  const starLabel = fav ? "取消收藏" : "加入收藏夹";
  const off = fav && !f.online ? `<span class="sup-off" title="将使用收藏时保存的助战数据">存档</span>` : "";
  const guest = f.isFriend === false ? '<span class="sup-guest" title="非好友的基础友情点减半">非好友</span>' : "";
  return `<div class="sup-card${selected ? " sel" : ""}" data-cuid="${cuid}">
    <button type="button" class="sup-pick" aria-label="选择 ${name}，UID ${cuid}" aria-pressed="${selected}">
      ${supportIdentityHTML(f, guest + off)}
    </button>
    <button type="button" class="sup-star${fav ? " on" : ""}" aria-label="${starLabel} ${name}" title="${starLabel}" aria-pressed="${fav}">${fav ? "★" : "☆"}</button>
  </div>`;
}

function supportPlayerHTML(player) {
  const name = filterEscape(player.name || "无名");
  const cuid = filterEscape(player.cuid);
  return `<button type="button" class="sup-player" data-player-cuid="${cuid}" aria-label="查看 ${name} 的助战，UID ${cuid}">
    ${supportIdentityHTML({ ...player, hero: { avatar: player.avatar, name: player.name } })}
    <span class="sup-view">查看助战</span>
  </button>`;
}

function supportSelectionHTML(id) {
  return `<div class="support-selection">
    <span class="support-current" aria-live="polite">未选择</span>
    <button type="button" class="mini support-open" aria-haspopup="dialog" aria-controls="${id}-support-dialog">
      <span class="support-open-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><use href="#ui-support-swap"></use></svg><span class="support-open-spinner"></span></span>
      <span class="support-open-label" aria-live="polite">选择</span>
    </button>
    <dialog class="support-dialog" id="${id}-support-dialog" aria-labelledby="${id}-support-title">
      <h3 id="${id}-support-title">选择助战</h3>
      <div class="seg support-tabs" role="group" aria-label="助战来源">
        <button type="button" data-support-tab="list" aria-pressed="true" class="active">收藏与推荐</button>
        <button type="button" data-support-tab="friends" aria-pressed="false">全部好友</button>
        <button type="button" data-support-tab="search" aria-pressed="false">搜索玩家</button>
      </div>
      <form class="support-search encyclopedia-search-row hidden" role="search">
        <div class="encyclopedia-search">
          <svg aria-hidden="true"><use href="#ui-search"></use></svg>
          <input type="search" aria-label="UID 或昵称" placeholder="输入 UID 或昵称" autocomplete="off" spellcheck="false" enterkeyhint="search">
          <button type="button" class="encyclopedia-search-clear" aria-label="清除搜索" hidden><svg aria-hidden="true"><use href="#ui-x"></use></svg></button>
        </div>
        <button type="submit" class="mini" disabled>搜索</button>
      </form>
      <div class="support-status" role="status"></div>
      <div class="support-list"></div>
      <footer><button type="button" class="mini support-confirm" autofocus>确认</button></footer>
    </dialog>
  </div>`;
}

function supportSelectionLabel({ cuid, name }) {
  return cuid ? name || `UID ${cuid}` : "不使用助战";
}

const BATTLE_SUPPORT_FRESH_MS = 10_000;
const BATTLE_SUPPORT_LOAD = "battleSupportLoad";

function battleSupportState(email) {
  let state = accountOptionCache(BATTLE_SUPPORT_LOAD, email);
  if (!state) {
    state = { pending: null, loadedAt: null, profiles: new Map(), queries: new Map() };
    setAccountOptionCache(BATTLE_SUPPORT_LOAD, state, email);
  }
  return state;
}

// 名片与推荐分开存放。同一账号、同一查询共用请求，主线和活动仍单独保存选中项。
function loadSupportPlayers(email, query) {
  const state = battleSupportState(email);
  if (state.queries.has(query)) return state.queries.get(query);
  const result = query ? api("/api/support/search", {account: email, query})
    : api(`/api/support/friends?account=${encodeURIComponent(email)}`);
  const pending = result.finally(() => state.queries.delete(query));
  state.queries.set(query, pending);
  return pending;
}

function loadBattleSupports(email, maxAge) {
  const state = battleSupportState(email);
  if (state.pending) return state.pending;
  const cached = accountOptionCache("battleSupports", email);
  if (cached && state.loadedAt !== null && Date.now() - state.loadedAt < maxAge) return Promise.resolve(cached);

  state.loadedAt = null;
  const publish = data => {
    if (activeAccount === email && accountOptionCache(BATTLE_SUPPORT_LOAD, email) === state) {
      window.dispatchEvent(new CustomEvent("lucima:support-list-change", { detail: data }));
    }
  };
  let currentData;
  state.pending = api(`/api/activity/supports?account=${encodeURIComponent(email)}`).then(data => {
    if (accountOptionCache(BATTLE_SUPPORT_LOAD, email) === state) {
      for (const entry of data.supports) {
        if (state.profiles.has(String(entry.cuid))) state.profiles.set(String(entry.cuid), { ...entry, online: true });
      }
      setAccountOptionCache("battleSupports", data, email);
      state.loadedAt = Date.now();
      currentData = data;
    }
    return data;
  }).catch(error => {
    logRequestFailure(email, "加载推荐助战失败", error);
    throw error;
  }).finally(() => {
    state.pending = null;
    publish(currentData);
  });
  publish();
  return state.pending;
}

function bindSupportPicker(root, getSelection, setSelection) {
  const email = activeAccount;
  const trigger = root.querySelector(".support-open");
  const current = root.querySelector(".support-current");
  const dialog = root.querySelector(".support-dialog");
  const status = dialog.querySelector(".support-status");
  const list = dialog.querySelector(".support-list");
  const tabs = dialog.querySelectorAll("[data-support-tab]");
  const search = dialog.querySelector(".support-search");
  const input = search.querySelector("input");
  const submit = search.querySelector("[type=submit]");
  const clear = search.querySelector(".encyclopedia-search-clear");
  const profiles = battleSupportState(email).profiles;
  let tab = "list";
  let players = null;
  let searchResults = null;
  let request;
  let draftCuid = "";
  let loaded = false;
  let backdropPress = false;
  const recentKey = `${root.id}:recentSupport`;
  let initialSupports = accountOptionCache("battleSupports", email);
  let savedFavorites = null;
  let displayedOptions;
  const pickerOptions = () => accountOptionCache("battleSupports", email) || { supports: [], favorites: savedFavorites || [] };
  const findSupport = (options, cuid) => {
    if (!cuid) return;
    const matches = entry => String(entry.cuid) === String(cuid);
    return profiles.get(String(cuid)) || options?.favorites.find(matches) || options?.supports.find(matches);
  };

  const isCurrent = () => root.isConnected && activeAccount === email;
  const updateCurrent = () => {
    const selection = getSelection();
    const visible = !!selection.cuid && (savedFavorites !== null || !!findSupport(initialSupports, selection.cuid));
    current.classList.toggle("has-support", visible);
    current.innerHTML = visible ? supportIdentityHTML(selection) : "未选择";
    current.title = visible ? supportSelectionLabel(selection) : "";
  };
  const select = entry => {
    const next = entry ? { cuid: String(entry.cuid), name: entry.name || "", hero: entry.hero || null }
      : { cuid: "", name: "", hero: null };
    const previous = getSelection();
    if (JSON.stringify({ cuid: String(previous.cuid || ""), name: previous.name || "", hero: previous.hero || null }) !== JSON.stringify(next)) {
      setSelection(next);
    }
    updateCurrent();
  };
  const render = ({ supports, favorites }) => {
    displayedOptions = { supports, favorites };
    const favoriteIds = new Set(favorites.map(friend => String(friend.cuid)));
    const cardHTML = entry => {
      const key = String(entry.cuid);
      return supportCardHTML(entry, key === draftCuid, favoriteIds.has(key));
    };
    const group = (title, entries, empty) => `<section>
      <h4 class="sup-group">${title}</h4>
      ${entries.length ? `<div class="sup-friends">${entries.map(cardHTML).join("")}</div>`
        : `<p class="sup-empty">${empty}</p>`}
    </section>`;
    if (tab !== "list") {
      if (!players) {
        list.innerHTML = tab === "search" && !request
          ? '<div class="support-hint"><svg aria-hidden="true"><use href="#ui-search"></use></svg>按 UID 或昵称查找玩家<br>非好友的基础友情点减半</div>' : "";
      } else if (!players.length) {
        list.innerHTML = `<p class="sup-empty">${tab === "friends" ? "暂无好友" : "未找到匹配的玩家"}</p>`;
      } else {
        list.innerHTML = `<div class="sup-friends">${players.map(player => {
          const resolved = profiles.get(String(player.cuid));
          return resolved ? cardHTML(resolved) : supportPlayerHTML(player);
        }).join("")}</div>`;
      }
      return;
    }
    const available = supports.filter(friend => !favoriteIds.has(String(friend.cuid)));
    const recent = accountOptionCache(recentKey, email);
    const recentIndex = available.findIndex(friend => String(friend.cuid) === recent);
    if (recentIndex > 0) available.unshift(...available.splice(recentIndex, 1));
    const visible = new Set([...favoriteIds, ...available.map(f => String(f.cuid))]);
    const viewed = [...profiles.values()].reverse().filter(f => !visible.has(String(f.cuid)))
      .filter((f, index) => index < 5 || String(f.cuid) === draftCuid);
    list.innerHTML = group("我的收藏", favorites, "暂无收藏") +
      (viewed.length ? group("最近查看", viewed) : "") +
      group("推荐助战", available, supports.length ? "推荐的助战均已收藏" : "暂无推荐助战");
  };
  const syncSelection = data => {
    const cuid = String(getSelection().cuid || "");
    if (!cuid) return;
    const entry = findSupport(data, cuid);
    if (!entry) {
      setAccountOptionCache(recentKey, cuid, email);
      if (draftCuid === cuid) draftCuid = "";
    }
    select(entry);
  };
  const showLoading = loading => {
    trigger.classList.toggle("loading", loading);
    trigger.querySelector(".support-open-label").textContent = loading ? "加载中" : "选择";
  };
  root._syncBattleSupports = data => {
    if (!isCurrent()) return;
    showLoading(!!accountOptionCache(BATTLE_SUPPORT_LOAD, email)?.pending);
    if (data && savedFavorites !== null) {
      savedFavorites = data.favorites;
      syncSelection(data);
    }
  };
  const showCached = () => {
    const data = pickerOptions();
    loaded = savedFavorites !== null || !!accountOptionCache("battleSupports", email) || profiles.size > 0;
    render(data);
  };
  const load = async (force = false) => {
    request?.abort();
    const attempt = new AbortController();
    request = attempt;
    showCached();
    status.textContent = "正在加载推荐助战…";
    try {
      const data = await loadBattleSupports(email, force ? 0 : Infinity);
      if (attempt.signal.aborted || !dialog.open || !isCurrent()) return;
      loaded = true;
      if (!findSupport(data, draftCuid)) draftCuid = "";
      status.textContent = "";
      render(data);
    } catch (error) {
      if (attempt.signal.aborted || !dialog.open || !isCurrent()) return;
      status.innerHTML = '<div class="act-load-error"><span>助战加载失败</span><button type="button" class="act-options-retry">重试</button></div>';
      status.querySelector("button").addEventListener("click", () => void load(true));
    } finally {
      if (request === attempt) request = null;
    }
  };

  const syncSearchButtons = () => {
    submit.disabled = !input.value.trim() || !!request;
    clear.hidden = !input.value;
  };
  const queryPlayers = async (query = "", row = null) => {
    request?.abort();
    const attempt = new AbortController();
    request = attempt;
    if (row) {
      row.disabled = true;
      row.querySelector(".sup-view").textContent = "加载中…";
      status.textContent = "";
    } else {
      players = null;
      render(pickerOptions());
      status.textContent = query ? "正在搜索玩家…" : "正在加载好友…";
    }
    syncSearchButtons();
    try {
      const result = await loadSupportPlayers(email, query);
      if (attempt.signal.aborted || !dialog.open || !isCurrent()) return;
      const data = pickerOptions();
      const ids = query ? result.friendCuids : result.players.map(p => p.cuid);
      if (ids) {
        const friends = new Set(ids.map(String));
        for (const f of [...data.supports, ...data.favorites, ...profiles.values()]) {
          f.isFriend = friends.has(String(f.cuid));
        }
      }
      if (result.support) {
        const entry = { ...result.support, online: true };
        const key = String(entry.cuid);
        profiles.delete(key);
        profiles.set(key, entry);
        for (const f of [...data.supports, ...data.favorites]) {
          if (String(f.cuid) === key) Object.assign(f, entry);
        }
        if (!row) players = [entry];
        window.dispatchEvent(new CustomEvent("lucima:support-list-change", { detail: data }));
      } else {
        players = result.players;
        for (const player of players) {
          if (player.hero) profiles.set(String(player.cuid), { ...player, online: true });
        }
      }
      if (tab === "search") searchResults = players;
      loaded = true;
      status.textContent = "";
      render(data);
      if (row) list.querySelector(`.sup-card[data-cuid="${CSS.escape(query)}"] .sup-pick`)?.focus({ preventScroll: true });
    } catch (error) {
      if (attempt.signal.aborted || !dialog.open || !isCurrent()) return;
      if (row) {
        row.disabled = false;
        row.querySelector(".sup-view").textContent = "查看助战";
      }
      status.innerHTML = '<div class="act-load-error"><span></span><button type="button" class="act-options-retry">重试</button></div>';
      status.querySelector("span").textContent = error.message || "加载失败";
      status.querySelector("button").addEventListener("click", () => void queryPlayers(query, row));
    } finally {
      if (request === attempt) {
        request = null;
        syncSearchButtons();
      }
    }
  };
  const changeTab = next => {
    request?.abort();
    request = null;
    tab = next;
    for (const button of tabs) {
      const active = button.dataset.supportTab === tab;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    }
    search.classList.toggle("hidden", tab !== "search");
    status.textContent = "";
    list.scrollTop = 0;
    if (tab === "list") {
      void load();
    } else if (tab === "friends") {
      void queryPlayers();
    } else {
      players = searchResults;
      syncSearchButtons();
      render(pickerOptions());
      input.focus();
    }
  };
  for (const button of tabs) {
    button.addEventListener("click", () => {
      if (button.dataset.supportTab !== tab) changeTab(button.dataset.supportTab);
    });
  }
  input.addEventListener("input", () => {
    request?.abort();
    request = null;
    players = searchResults = null;
    status.textContent = "";
    syncSearchButtons();
    render(pickerOptions());
  });
  clear.addEventListener("click", () => {
    input.value = "";
    input.dispatchEvent(new Event("input"));
    input.focus();
  });
  search.addEventListener("submit", event => {
    event.preventDefault();
    if (request || !input.value.trim()) return;
    input.blur();
    void queryPlayers(input.value.trim());
  });

  updateCurrent();
  trigger.addEventListener("click", () => {
    if (!isCurrent() || dialog.open) return;
    draftCuid = String(getSelection().cuid || "");
    loaded = false;
    backdropPress = false;
    input.value = "";
    searchResults = null;
    dialog.showModal();
    changeTab("list");
  });
  const confirm = () => {
    if (loaded && isCurrent()) {
      const entry = findSupport(displayedOptions, draftCuid);
      if (entry) setAccountOptionCache(recentKey, null, email);
      select(entry);
    }
    dialog.close();
  };
  dialog.querySelector(".support-confirm").addEventListener("click", confirm);
  const isBackdrop = event => {
    if (event.target !== dialog) return false;
    const { left, top, right, bottom } = dialog.getBoundingClientRect();
    return event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom;
  };
  dialog.addEventListener("pointerdown", event => { backdropPress = isBackdrop(event); });
  dialog.addEventListener("click", event => {
    if (backdropPress && isBackdrop(event)) confirm();
    backdropPress = false;
  });
  dialog.addEventListener("close", () => {
    if (!dialog.open) request?.abort();
  });
  list.addEventListener("click", async event => {
    const player = event.target.closest("[data-player-cuid]");
    if (player && isCurrent()) {
      if (!request) void queryPlayers(player.dataset.playerCuid, player);
      return;
    }
    const card = event.target.closest(".sup-card");
    if (!card || !isCurrent()) return;
    const cuid = card.dataset.cuid;
    if (event.target.closest(".sup-pick")) {
      if (!findSupport(displayedOptions, cuid)) return;
      draftCuid = draftCuid === cuid ? "" : cuid;
      for (const row of list.querySelectorAll(".sup-card")) {
        const selected = row.dataset.cuid === draftCuid;
        row.classList.toggle("sel", selected);
        row.querySelector(".sup-pick").setAttribute("aria-pressed", String(selected));
      }
      return;
    }
    const star = event.target.closest(".sup-star");
    if (!star) return;
    const remove = star.classList.contains("on");
    star.disabled = true;
    try {
      const path = remove ? "/api/support/unfavorite" : "/api/support/favorite";
      const result = await api(path, { account: email, cuid });
      const data = pickerOptions();
      data.favorites = data.favorites.filter(friend => String(friend.cuid) !== cuid);
      if (!remove) {
        data.favorites.push(result.favorite);
        data.favorites.sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));
      }
      if (!isCurrent()) return;
      savedFavorites = data.favorites;
      window.dispatchEvent(new CustomEvent("lucima:support-list-change", { detail: data }));
      if (draftCuid === cuid && !findSupport(data, cuid)) draftCuid = "";
      if (dialog.open) {
        if (!request) status.textContent = "";
        render(data);
        list.querySelector(`.sup-card[data-cuid="${CSS.escape(cuid)}"] .sup-star`)?.focus({ preventScroll: true });
      }
    } catch (error) {
      if (dialog.open && isCurrent()) status.textContent = "更新收藏失败，请重试";
      logRequestFailure(email, "收藏助战失败", error);
    } finally {
      star.disabled = false;
    }
  });
  return {
    installFavorites(favorites) {
      const first = savedFavorites === null;
      savedFavorites = favorites;
      syncSelection(first ? { supports: initialSupports?.supports || [], favorites } : pickerOptions());
      if (first) syncSelection(pickerOptions());
      if (dialog.open && request && tab === "list") showCached();
    },
    preload() {
      if (!isCurrent()) return;
      if (savedFavorites === null) initialSupports = accountOptionCache("battleSupports", email);
      root._syncBattleSupports();
      void loadBattleSupports(email, BATTLE_SUPPORT_FRESH_MS).catch(() => {});
    },
    resume: root._syncBattleSupports,
  };
}

window.addEventListener("lucima:account-change", () => {
  document.querySelectorAll(".support-dialog[open]").forEach(dialog => dialog.close());
});
window.addEventListener("lucima:support-list-change", event => {
  $("main_story")?._syncBattleSupports?.(event.detail);
  document.querySelector("[data-activity-task]")?._syncBattleSupports?.(event.detail);
});

async function bindActivityWidget(id) {
  const root = $(`act-${id}`);
  if (!root) return;
  root._activityAccount = activeAccount;
  const body = root.querySelector(".shop-body");
  const toggle = root.querySelector(".act-toggle");
  const renderAchievements = () => updateActivityMode(id);
  bindAccountPanel(root.querySelector(".act-achievement-toggle"), root.querySelector(".act-achievement-table"),
    `manual:${id}:achievements`, { label: "详情", onOpen: renderAchievements, onRestore: renderAchievements });
  const supportPicker = bindSupportPicker(root, () => {
    const { supportCuid: cuid, supportName: name, supportHero: hero } = getActCfg();
    return { cuid, name, hero };
  }, ({ cuid, name, hero }) => setActCfg({ supportCuid: cuid, supportName: name, supportHero: hero }));
  root._installSupportFavorites = supportPicker.installFavorites;
  const loadTab = (preload = true) => {
    if (getActCfg().mode === "rewards") return loadActivityRewards(id);
    if (preload) supportPicker.preload();
    else supportPicker.resume();
    return loadActivityStages(id);
  };
  root.querySelectorAll("[data-act-mode]").forEach((button) => button.addEventListener("click", () => {
    if (actRunning[activeAccount] || actProgressRunning[activeAccount] || actRewarding[activeAccount]) return;
    setActCfg({ mode: button.dataset.actMode });
    updateActivityMode(id);
    void loadTab();
  }));
  updateActivityMode(id);
  bindAccountPanel(toggle, body, `manual:${id}`, { onOpen: loadTab, onRestore: () => loadTab(false) });

  root.querySelectorAll("[data-act-reward]").forEach((button) => button.addEventListener("click", () => {
    void claimActivityRewards(id, button.dataset.actReward);
  }));

  const cntIn = root.querySelector(".act-count");
  cntIn.addEventListener("input", () => { cntIn.value = cntIn.value.replace(/[^0-9]/g, "").slice(0, 3); });
  cntIn.addEventListener("blur", () => { cntIn.value = clampCount(cntIn.value); setActCfg({ count: parseInt(cntIn.value) }); });
  root.querySelectorAll(".count-btn").forEach((btn) =>
    btn.addEventListener("click", () => {
      cntIn.value = clampCount((parseInt(cntIn.value) || 5) + parseInt(btn.dataset.d));
      setActCfg({ count: parseInt(cntIn.value) });
    })
  );

  root.querySelector(".auto-equipment-sale").onchange = e => setActCfg({autoSale: e.target.checked});
  const quick = root.querySelector(".act-quick");
  if (quick) quick.addEventListener("change", () => setActCfg({ quick: quick.checked }));

  const urgentToggle = root.querySelector(".act-urgent-enabled");
  const urgentModes = root.querySelector(".act-urgent-modes");
  urgentToggle.addEventListener("change", () => {
    urgentModes.classList.toggle("hidden", !urgentToggle.checked);
    if (!urgentToggle.checked) closeActivityUrgentHelp(root);
    setActCfg({ urgentEnabled: urgentToggle.checked });
  });
  root.querySelectorAll("[data-urgent-mode]").forEach((input) => {
    input.addEventListener("change", () => {
      const modes = [...root.querySelectorAll("[data-urgent-mode]:checked")]
        .map((item) => item.dataset.urgentMode);
      setActCfg({ urgentSpecializations: modes });
    });
  });
  root.querySelectorAll("[data-urgent-help]").forEach((button) => {
    button.addEventListener("click", () => {
      const text = root.querySelector(`[data-urgent-help-text="${button.dataset.urgentHelp}"]`);
      const willOpen = text?.classList.contains("hidden");
      closeActivityUrgentHelp(root);
      if (willOpen && text) {
        text.classList.remove("hidden");
        button.setAttribute("aria-expanded", "true");
      }
    });
  });

  root.querySelector(".act-start").addEventListener("click", () => {
    if (actProgressRunning[activeAccount] || getActCfg().mode === "progress") runActivityProgress(id);
    else if (actRunning[activeAccount]) requestActivityStop(id, activeAccount);
    else runActivity(id);
  });
  if (actRunning[activeAccount]) {
    const button = root.querySelector(".act-start");
    const stopping = !!actStopReason[activeAccount];
    button.disabled = stopping;
    button.classList.add("task-stop-button");
    button.textContent = stopping ? "停止中…" : "停止";
  }
}

async function loadActivityStages(id, refresh = false) {
  const root = $(`act-${id}`);
  refresh ||= !!root?.dataset.stagesStale;
  if (!root || root.dataset.loading || (root.dataset.loaded && !refresh)) return;
  delete root.dataset.stagesStale;
  const sceneSlot = root.querySelector(".act-scene-slot");
  const familySlot = root.querySelector(".act-family-slot");
  const teamSlot = root.querySelector(".act-team-slot");
  const updates = root.querySelectorAll(".act-option-update");
  const email = activeAccount;
  const cacheKey = `activity:${id}`;
  const cached = !refresh && accountOptionCache(cacheKey, email);
  if (!root.dataset.loaded) {
    for (const slot of [sceneSlot, familySlot, teamSlot]) showOptionLoadFeedback(slot, "加载中…");
  }
  for (const update of updates) {
    if (update.childElementCount) showOptionLoadFeedback(update, "加载中…");
  }
  root.dataset.loading = "1";
  updateActivityMode(id);
  try {
    const options = cached || await api("/api/activity/options");
    if (activeAccount !== email || !root.isConnected || root.dataset.stagesStale) return false;
    if (!cached) setAccountOptionCache(cacheKey, options, email);
    const { scenes = [], teams = [], activities = [], supportFavorites = [] } = options;
    const cfg = getActCfg();
    const family = activities.some((a) => a.id === cfg.family) ? cfg.family : activities[0]?.id || "";
    setActCfg({ family });
    familySlot.innerHTML = dropdownHTML("act-family", activities.length
      ? activities.map((a) => ({ val: a.id, label: `${a.name} · 已通关 ${a.completed}/${a.total}` }))
      : [{ val: "", label: "（当前没有开放的活动）" }], family);
    bindDropdown(familySlot.querySelector(".dropdown"), (v) => setActCfg({ family: v }));

    // 后端只回当期活动的全部已解锁关卡（已结束的按排期表过滤掉），可能一个都没有
    const sceneOpts = scenes.length
      ? scenes.map((s) => ({ val: s.id, label: s.name }))
      : [{ val: "", label: "（当前没有已解锁的活动关卡）" }];
    const teamOpts = teams.length
      ? teams.map((t) => ({ val: t.id, label: t.name }))
      : [{ val: "", label: "（无已保存的队伍）" }];

    const sceneVal = cfg.sceneId && scenes.some((s) => s.id === cfg.sceneId) ? cfg.sceneId : sceneOpts[0]?.val || "";
    const teamVal = cfg.teamId && teams.some((t) => t.id === cfg.teamId) ? cfg.teamId : teamOpts[0]?.val || "";
    setActCfg({ sceneId: sceneVal, teamId: teamVal });

    sceneSlot.innerHTML = dropdownHTML("act-scene", sceneOpts, sceneVal);
    teamSlot.innerHTML = dropdownHTML("act-team", teamOpts, teamVal);
    bindDropdown(sceneSlot.querySelector(".dropdown"), (v) => setActCfg({ sceneId: v }));
    bindDropdown(teamSlot.querySelector(".dropdown"), (v) => setActCfg({ teamId: v }));

    root._installSupportFavorites(supportFavorites);
    for (const update of updates) showOptionLoadFeedback(update, "");
    root.dataset.loaded = "1";
    return true;
  } catch (e) {
    if (activeAccount !== email || !root.isConnected || root.dataset.stagesStale) return false;
    const retry = () => loadActivityStages(id, true);
    if (root.dataset.loaded) {
      for (const update of updates) showOptionLoadFeedback(update, "更新失败", retry, true);
    } else {
      for (const slot of [sceneSlot, familySlot]) showOptionLoadFeedback(slot, "加载失败", retry);
      teamSlot.innerHTML = '<div class="dd-loading err">等待重新加载</div>';
    }
    logRequestFailure(activeAccount, "加载活动关卡选项失败", e);
    return false;
  } finally {
    delete root.dataset.loading;
    if (activeAccount === email && root.isConnected) {
      updateActivityMode(id);
      if (root.dataset.stagesStale && getActCfg().mode !== "rewards"
          && !root.querySelector(".shop-body").classList.contains("hidden")) void loadActivityStages(id);
    }
  }
}

// 运行编排：同扫荡（锁定发起账号、显式带 email、无掉落即停）。
const actRunning = {};  // email -> bool
const actStopReason = {};
function logActivityUrgentResults(cleanup, prefix, email) {
  (cleanup?.results || []).forEach((result) => {
    const reason = result.reason ? `·${result.reason}` : "";
    logResult({ ...result, name: `${result.urgentName || "紧急任务"}${reason}` }, prefix, email);
  });
}

async function runActivity(id) {
  const email = activeAccount;
  if (actRunning[email]) return;
  const cfg = getActCfg();
  if (!cfg.sceneId || !cfg.teamId) return log("请先选择关卡和队伍", "err");
  const root = $(`act-${id}`);
  const taskName = (TASKS.find((x) => x.id === id) || {}).name || "活动关卡";
  const startBtn = root.querySelector(".act-start");
  const summary = $(`actSummary-${id}`);
  actRunning[email] = true;
  updateActivityMode(id);
  actStopReason[email] = null;
  startBtn.disabled = false;
  startBtn.classList.add("task-stop-button");
  startBtn.textContent = "停止";
  const sceneName = (root.querySelector(".act-scene .dd-cur")?.textContent || cfg.sceneId).trim();
  const supName = cfg.supportCuid ? filterEscape(supportSelectionLabel({ cuid: cfg.supportCuid, name: cfg.supportName })) : "";
  const urgentModeNames = cfg.urgentSpecializations.map((mode) => mode === "catalyst" ? "催化剂特化" : "金币特化");
  const urgentModeText = urgentModeNames.length ? urgentModeNames.join("、") : "仅保留两个非目标任务";
  logTo(email, `开始${taskName}：${sceneName} × ${cfg.count} 次${supName ? `（助战 ${supName}）` : "（无助战）"}${cfg.urgentEnabled ? `，清理紧急任务（${urgentModeText}）` : ""}`);
  let batchId;
  let done = 0;
  let stop = null;
  let urgentSpecializations = cfg.urgentEnabled ? [...cfg.urgentSpecializations] : null;
  const status = taskLog.start(email, "活动扫荡", cfg.count);
  try {
    if (cfg.autoSale) batchId = await startSaleBatch(email);
    for (let i = 1; i <= cfg.count; i++) {
      await waitRequestDelayBetweenIterations(i, () => actStopReason[email]);
      if (actStopReason[email]) break;
      status.progress(i);
      const r = await api("/api/activity/run", {
        account: email, sceneId: cfg.sceneId, teamId: cfg.teamId,
        supportCuid: cfg.supportCuid || null, quick: cfg.quick,
        urgentSpecializations, reserveUrgent: cfg.urgentEnabled, ...(batchId && {batchId}),
      });
      if (r.status) applyStatus(email, r.status, r.nextClaims);
      stop = logSweepRound(email, taskName, i, r);
      if (stop) break;
      done++;
      if (r.urgentCleanup) {
        logActivityUrgentResults(r.urgentCleanup, `第${i}次·紧急任务·`, email);
        if (!r.urgentCleanup.ok) {
          urgentSpecializations = null;
          logTo(email, "本轮紧急任务自动清理失败，后续活动次数不再重复尝试", "warn");
        }
      }
      if (actStopReason[email]) break;
    }
  } catch (e) {
    stop = sweepFailure(e);
  } finally {
    if (cfg.urgentEnabled && actStopReason[email] !== "connection" && (!cfg.autoSale || batchId)) {
      status.progress(null, "清理紧急任务");
      try {
        const cleanup = await api("/api/activity/urgent/clear", {
          account: email, teamId: cfg.teamId, supportCuid: cfg.supportCuid || null,
          ...(batchId && {batchId}),
        });
        if (cleanup.status) {
          applyStatus(email, cleanup.status, cleanup.nextClaims);
          if (stop && cleanup.status.stamina) stop.lastKnown = false;
        }
        logActivityUrgentResults(cleanup, "紧急任务·", email);
        if (!cleanup.ok) {
          stop ??= { detail: "紧急任务未全部清理", tone: "warn" };
        } else if (!cleanup.results?.length) {
          logTo(email, "[紧急任务] 最终清理完成，当前没有待处理任务", "ok");
        }
      } catch (error) {
        logRequestFailure(email, "紧急任务最终清理失败", error);
        stop ??= { detail: "紧急任务未全部清理", tone: "warn" };
        stop.lastKnown = true;
      }
    }
    if (batchId) {
      status.progress(null, "装备自动分解");
      await finishSaleBatch(email, batchId);
    }
    status.finish();
    logSweepSummary(email, taskName, summary, done, cfg.count, stop);
    actRunning[email] = false;
    delete actStopReason[email];
    if (email === activeAccount && startBtn.isConnected) {
      startBtn.disabled = false;
      startBtn.classList.remove("task-stop-button");
      startBtn.textContent = "▶ 开始扫荡";
      updateActivityMode(id);
    }
    if (done) reloadActivityAfterStateChange(email, id);
    refreshAccountStatus(email);
  }
}

function requestActivityStop(id, email) {
  if (!email || !actRunning[email] || actStopReason[email]) return;
  actStopReason[email] = "manual";
  const root = $(`act-${id}`);
  const button = root?.querySelector(".act-start");
  if (button) {
    button.disabled = true;
    button.classList.add("task-stop-button");
    button.textContent = "停止中…";
  }
}


const itemIcon = (sid) => `/assets/${/^E\d{4}$/.test(String(sid)) ? 'equip' : 'items'}/${sid}.png`;
const fmtNum2 = (n) => (n == null ? "—" : Number(n).toLocaleString("en-US"));
function applyStateSyncMeta(email, data) {
  const a = ACCOUNTS[email];
  if (!a || !data) return false;
  const oldRevision = a.stateRevision;
  if (data.stateRevision != null && data.stateRevision < oldRevision) return false;
  const oldError = a.stateSyncError;
  if (data.stateRevision != null) a.stateRevision = data.stateRevision;
  if (a.stateRevision !== oldRevision) {
    taskLog.reset(a);
    setAccountOptionCache("customizedEquip", null, email);
    if (email === activeAccount) document.querySelector(".customized-equip-widget")?._reloadCustomizedEquip?.();
    if (a.shopRuns) shopRefresh.dispose(a, "relogin");
    if (a.nextClaims?.shop_free?.hold) {
      delete a.nextClaims.shop_free.hold;
      if (email === activeAccount) renderShopHold();
    }
    if (a.freeShopResult) renderFreeShopResult("shop_free", null, email);
    if (a.sweepRuns) stopAccountSweeps(email);
  }
  if (data.stateSyncedAt != null) a.stateSyncedAt = data.stateSyncedAt;
  a.stateSyncError = data.stateSyncError || null;
  const snapshotChanged = (data.stateRevision != null && data.stateRevision !== oldRevision)
    || a.stateSyncError !== oldError;
  if (snapshotChanged && !a.stateSyncError) {
    reloadMainStoryAfterStateSync(email);
    reloadActivityAfterStateChange(email);
    reloadSweepAfterStateSync(email);
  }
  return snapshotChanged;
}

// 读缓存状态（不重登）：工具自己的领取/购买已由后端 NowItem 增量写回，读缓存即最新。
// 巡检、任务执行后都走这个，零重登。
// 把 status/nextClaims 写回当前账号缓存并渲染（供刷新/巡检后调用）
function applyStatus(email, status, nextClaims, arena, connection, redeemCodes) {
  const a = ACCOUNTS[email]; if (!a) return;
  if (connection) applyConnectionState(email, connection);
  if (status) applyResourceGauges(email, status);
  if (status) { a.status = status; a.name = status.name; a.avatar = status.avatar; }
  if (nextClaims) a.nextClaims = nextClaims;
  // 竞技场档期（/api/status 带回）。直接采用后端值：勾选存在后端 params 里、
  // 由 /api/arena/config 单独写入，且 /api/toggles 已改成按 key 合并不会抹掉它，
  // 所以后端就是唯一真源，不需要再在前端做"保留本地勾选"的兜底。
  if (arena) a.arena = arena;
  if (redeemCodes) applyRedeemCodes(email, redeemCodes);
  if (email === activeAccount) {
    if (status) renderStatus(status);
    if (nextClaims) { NEXT_CLAIMS = nextClaims; renderNextClaims(); }
    if (arena) renderArenaList("arena_npc");
  }
  updateAccountSwitcher(email);
}

async function refreshStatus(quiet = false) {
  const email = activeAccount;
  try {
    const data = await api("/api/status");
    const { status, nextClaims, arena, connection, redeemCodes } = data;
    applyStateSyncMeta(email, data);
    applyStatus(email, status, nextClaims, arena, connection, redeemCodes);
    if (!quiet) log("状态已刷新", "ok");
  } catch (e) { if (!quiet) log(`刷新失败：${e.message}`, "err"); }
}

// 手动刷新按钮：重新登录拉取权威全量；自然恢复显示另由服务器计时推算。
// 只在用户主动点按钮时才重登，不做自动轮询。
async function manualRefresh() {
  const email = activeAccount;
  const account = ACCOUNTS[email];
  if (!account || account.refreshPending) return;
  account.refreshPending = true;
  shopRefresh.stopAll(account, "relogin");
  stopAccountSweeps(email);
  renderConnectionState(email);
  try {
    const data = await api("/api/status/refresh", { account: email });
    if (ACCOUNTS[email] !== account) return;
    const { status, nextClaims, arena, connection, redeemCodes } = data;
    const snapshotChanged = applyStateSyncMeta(email, data);
    applyStatus(email, status, nextClaims, undefined, connection, redeemCodes);
    // 刷新会清空竞技场的失败退避（后端 refresh_status 调 reset_task_runtime），
    // 把新状态写回并重渲，让"重试倒计时"立刻变回"可挑战"。
    if (arena && ACCOUNTS[email]) {
      ACCOUNTS[email].arena = arena;
      if (email === activeAccount) renderArenaList("arena_npc");
    }
    if (snapshotChanged) await reloadStoreAfterStateSync(email);
    loadRoster(email, true);   // 重登后刷新背包
    logTo(email, "状态已刷新（重新登录）", "ok");
  } catch (e) {
    if (ACCOUNTS[email] === account) logRequestFailure(email, "重新登录失败", e);
  } finally {
    account.refreshPending = false;
    if (email === activeAccount && ACCOUNTS[email] === account) renderConnectionState(email);
  }
}

// ---------- 账号切换器 + 后台日志轮询 ----------
function updateAccountSwitcherUnread(email) {
  const account = ACCOUNTS[email];
  if (!account) return;
  const item = [...document.querySelectorAll("#accSwitcher .acc-item")]
    .find((element) => element.dataset.email === email);
  if (!item) return;

  const oldBadge = item.querySelector(".acc-unread");
  if (!account.logUnread) {
    oldBadge?.remove();
    return;
  }

  const text = account.logUnread > 99 ? "99+" : String(account.logUnread);
  if (oldBadge) {
    oldBadge.textContent = text;
    return;
  }

  const badge = document.createElement("span");
  badge.className = "acc-unread";
  badge.textContent = text;
  item.insertBefore(badge, item.querySelector(".acc-x"));
}

function updateAccountConnectionIndicator(email) {
  const account = ACCOUNTS[email];
  const box = $("accSwitcher");
  if (!box) return;
  const connected = !!account && account.connection?.connected !== false;
  const label = !account ? (loginPending.has(email) ? "登录中" : loginErrors.get(email) || "未登录")
    : connected ? "已连接：游戏会话正常"
    : account.connection?.reason === "duplicate_login" ? "已断开：账号在其它地方登录"
    : account.connection?.reason === "maintenance" ? connectionBlockedMessage(account.connection)
    : "已断开：游戏会话已断开";
  const item = [...box.querySelectorAll(".acc-item")]
    .find((element) => element.dataset.email === email);
  const indicators = [item?.querySelector(".acc-connection")];
  if (email === activeAccount) indicators.push($("accCurrentBtn")?.querySelector(".acc-connection"));
  indicators.forEach((indicator) => {
    if (!indicator) return;
    indicator.className = `acc-connection ${connected ? "is-connected" : "is-disconnected"}`;
    indicator.title = label;
    indicator.setAttribute("aria-label", label);
  });
}

function updateAccountSwitcher(email) {
  const account = ACCOUNTS[email];
  if (!account) return;

  const item = [...document.querySelectorAll("#accSwitcher .acc-item")]
    .find((element) => element.dataset.email === email);
  if (item) {
    const avatar = item.querySelector(".acc-ava");
    const name = item.querySelector(".acc-name");
    const sub = item.querySelector(".acc-sub");
    if (avatar) {
      avatar.innerHTML = switcherAvatarHTML(account, email);
    }
    if (name) name.textContent = account.name || email;
    if (sub) sub.textContent = email;
  }

  if (email === activeAccount) {
    const current = $("accCurrentBtn");
    if (current) {
      const avatar = current.querySelector(".acc-ava");
      const name = current.querySelector(".acc-name");
      const sub = current.querySelector(".acc-sub");
      if (avatar) {
        avatar.innerHTML = switcherAvatarHTML(account, email);
      }
      if (name) name.textContent = account.name || email || "未登录";
      if (sub) sub.textContent = email;
    }
  }

  updateAccountSwitcherUnread(email);
  updateAccountConnectionIndicator(email);
}

// 账号列表按视口和侧栏的裁剪范围展开，极矮窗口整栏滚动时也能完整操作。
function positionAccountPopover() {
  const button = $("accCurrentBtn"), menu = $("accPop"), sidebar = $("sidebar");
  if (!button || !menu || !sidebar || menu.classList.contains("hidden")) return;
  const viewport = window.visualViewport;
  const bounds = sidebar.getBoundingClientRect();
  const top = Math.max(viewport?.offsetTop || 0, bounds.top + sidebar.clientTop) + 8;
  const bottom = Math.min((viewport?.offsetTop || 0) + (viewport?.height || window.innerHeight),
    bounds.top + sidebar.clientTop + sidebar.clientHeight) - 8;
  const rect = button.getBoundingClientRect();
  if (rect.bottom <= top || rect.top >= bottom) {
    menu.classList.add("hidden");
    return;
  }
  const above = Math.max(0, rect.top - top - 8);
  const below = Math.max(0, bottom - rect.bottom - 8);
  const upward = above >= below;
  menu.style.top = upward ? "auto" : "calc(100% + 8px)";
  menu.style.bottom = upward ? "calc(100% + 8px)" : "auto";
  menu.style.maxHeight = `${Math.floor(Math.min(360, upward ? above : below))}px`;
}

function switcherAvatarHTML(account, email) {
  return account.avatar ? `<img src="${filterEscape(account.avatar)}" alt="">`
    : `<span>${filterEscape(Array.from(account.name || email || "?")[0])}</span>`;
}

function renderAccountSwitcher() {
  const box = $("accSwitcher");
  if (!box) return;
  const oldMenu = $("accPop");
  const keepOpen = oldMenu && !oldMenu.classList.contains("hidden");
  const scrollTop = oldMenu?.scrollTop || 0;
  const participating = new Set([...Object.keys(ACCOUNTS), ...loginPending, ...loginErrors.keys()]);
  const savedEmails = SAVED_ACCTS.map(item => item.account).filter(email => participating.has(email));
  const emails = [...new Set([...savedEmails, ...participating])];
  const cur = ACCOUNTS[activeAccount] || {};
  // 顶部：当前账号胶囊（点击展开列表）
  let html = `<button class="acc-current" id="accCurrentBtn">
      <div class="acc-portrait"><div class="acc-ava">${switcherAvatarHTML(cur, activeAccount)}</div>
        <span class="acc-connection hidden" role="img"></span></div>
      <div class="acc-meta"><div class="acc-name">${filterEscape(cur.name || activeAccount || "未登录")}</div>
        <div class="acc-sub">${filterEscape(activeAccount || "")}</div></div>
      <span class="acc-caret">▴</span>
    </button>`;
  // 弹出列表
  const items = emails.map((email) => {
    const a = ACCOUNTS[email] || savedAccount(email) || { name: email };
    const escaped = filterEscape(email);
    const badge = a.logUnread ? `<span class="acc-unread">${a.logUnread > 99 ? "99+" : a.logUnread}</span>` : "";
    const status = ACCOUNTS[email] ? "" : loginPending.has(email) ? "登录中" : "登录失败";
    return `<div class="acc-item ${email === activeAccount ? "on" : ""}" data-email="${escaped}" tabindex="0" role="button">
        <div class="acc-portrait"><div class="acc-ava sm">${switcherAvatarHTML(a, email)}</div>
          <span class="acc-connection hidden" role="img"></span></div>
        <div class="acc-meta"><div class="acc-name">${filterEscape(a.name || email)}</div><div class="acc-sub">${status ? status + " · " : ""}${escaped}</div></div>
        ${badge}
        ${ACCOUNTS[email] ? `<button class="acc-x" data-del="${escaped}" title="退出并删除该账号">✕</button>` : ""}
      </div>`;
  }).join("");
  html += `<div class="acc-pop${keepOpen ? "" : " hidden"}" id="accPop">
      ${items}
      <button class="acc-add" id="accAddBtn"><span>＋</span> 添加账号</button>
    </div>`;
  box.innerHTML = html;
  emails.forEach(updateAccountConnectionIndicator);
  if (keepOpen) {
    positionAccountPopover();
    $("accPop").scrollTop = scrollTop;
  }

  $("accCurrentBtn").onclick = (e) => {
    e.stopPropagation();
    $("accPop").classList.toggle("hidden");
    positionAccountPopover();
  };
  box.querySelectorAll(".acc-item").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest(".acc-x")) return;
      $("accPop").classList.add("hidden");
      if (ACCOUNTS[el.dataset.email]) switchAccount(el.dataset.email);
      else {
        setDrawer(false);
        openLoginPage("password", el.dataset.email);
      }
    });
    el.addEventListener("keydown", e => {
      if (e.target === el && (e.key === "Enter" || e.key === " ")) {
        e.preventDefault();
        el.click();
      }
    });
  });
  box.querySelectorAll(".acc-x").forEach((b) =>
    b.addEventListener("click", async (e) => {
      e.stopPropagation();
      const email = b.dataset.del;
      const confirmed = await openConfirmDialog({
        title: "删除账号？",
        message: `将下线 ${email}，并清除其登录令牌与开关设置。`,
        returnFocus: b,
      });
      if (confirmed) await accDelete(email);
    })
  );
  $("accAddBtn").onclick = () => { $("accPop").classList.add("hidden"); openAddAccount(); };
}

function openAddAccount() {
  setDrawer(false);
  openLoginPage("saved");
}

// 登录页"已保存账号"快捷选择：有 Token 时留空密码即可恢复登录。
let SAVED_ACCTS = [];   // 来自 /api/accounts 的存档列表
function savedAccount(account) {
  return SAVED_ACCTS.find((a) => a.account === account);
}
function hasSavedToken(account) {
  const item = savedAccount(account);
  return !!(item && item.hasToken && !item.tokenError);
}
function savedAcctItems() {
  return SAVED_ACCTS.filter((a) => !ACCOUNTS[a.account]);  // 排除已在线
}
function quickLoginAccounts() {
  return savedAcctItems().filter(item => item.hasToken && !item.tokenError);
}
function renderSavedAccounts() {
  const box = $("savedAccts");
  const caret = $("acctCaret");
  if (!box) return;
  const items = savedAcctItems();
  if (!items.length) {
    box.classList.add("hidden"); box.innerHTML = "";
    if (caret) caret.classList.add("hidden");
    return;
  }
  if (caret) caret.classList.toggle("hidden", !!loginTarget);
  box.classList.add("hidden");
  box.innerHTML = items.map((a) => {
    const email = filterEscape(a.account);
    const name = a.name ? filterEscape(a.name) : "";
    return `<div class="sa-opt" data-email="${email}" data-hastoken="${a.hasToken && !a.tokenError ? 1 : 0}" data-tokenerror="${a.tokenError ? 1 : 0}">
       <span class="sa-meta"><span class="sa-em" title="${email}">${email}</span>${name ? `<span class="sa-name" title="${name}">${name}</span>` : ""}</span>
       <button type="button" class="sa-del" data-del="${email}" title="删除已保存的账号" ${loginPending.has(a.account) ? "disabled" : ""}>✕</button>
     </div>`;
  }).join("");
  box.querySelectorAll(".sa-opt").forEach((row) =>
    row.addEventListener("click", (e) => {
      if (e.target.closest(".sa-del")) return;  // 点叉是删除，不填充
      $("account").value = row.dataset.email;
      $("password").value = "";
      renderLoginControls();
      if (row.dataset.hastoken === "1") {
        $("password").placeholder = "使用临时token登录";
        $("loginBtn").focus();
      } else {
        $("password").placeholder = row.dataset.tokenerror === "1" ? "令牌不可用，请输入密码" : "密码";
        $("password").focus();
      }
      $("savedAccts").classList.add("hidden");
    })
  );
  box.querySelectorAll(".sa-del").forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      deleteSavedAccount(b.dataset.del);
    })
  );
}

// 登录页主动删除一个已保存账号（离线存档）：清后端存档 + 本地列表，重渲下拉。
async function deleteSavedAccount(email) {
  const confirmed = await openConfirmDialog({
    title: "删除已保存的账号？",
    message: `将清除 ${email} 的登录令牌与开关设置。`,
  });
  if (!confirmed || loginPending.has(email)) return;
  try { await api("/api/accounts/delete", { account: email }); }
  catch (error) {
    showMessageToast(`删除账号失败：${error.message}`, "err");
    return;
  }
  SAVED_ACCTS = SAVED_ACCTS.filter((a) => a.account !== email);
  loginSelected.delete(email);
  loginErrors.delete(email);
  renderSavedAccounts();
  renderLoginControls();
  if (activeAccount) renderAccountSwitcher();
}
function toggleSavedMenu() {
  const box = $("savedAccts");
  if (!box || box.innerHTML.trim() === "") return;
  box.classList.toggle("hidden");
}

// 后台日志轮询：每 1s 拉所有在线账号自后端新产生的巡检日志，写进各自缓冲。
function ensureAutoLogPoll() {
  if (autoLogTimer) return;
  autoLogTimer = setInterval(pollAutoLogs, AUTO_LOG_POLL_MS);
  if (!countdownTimer) countdownTimer = setInterval(renderNextClaims, 30 * 1000);
}
async function pollAutoLogs() {
  // Reuse the existing 1s tick; resource recovery never sends a game request.
  renderResourceGauges();
  if (autoLogPollPending) return;
  autoLogPollPending = true;
  const emails = Object.keys(ACCOUNTS);
  try {
    for (const email of emails) {
      const a = ACCOUNTS[email];
      if (!a) continue;
      ensureAccountStarted(email);
      const abyssRequest = abyssRequests[email];
      const activityRequest = actProgressRequests[email];
      const mainStoryLive = accountOptionCache("mainStoryLive", email);
      const updateTaskStatus = taskLog.poll(a);
      try {
        const data = await api(`/api/logs/auto?account=${encodeURIComponent(email)}&since=${a.logSeq || 0}&redeemSync=${a.redeemCodes?.syncRevision ?? -1}`);
        if (ACCOUNTS[email] !== a) continue;
        if (a.shopRuns) shopRefresh.observeWaiting(a, data.taskStatus?.waitingIds);
        updateTaskStatus(data);
        if (data.redeemCodes) applyRedeemCodes(email, data.redeemCodes);
        if (abyssRequest === abyssRequests[email]) applyAbyssBattle(email, data.abyssBattle);
        const activityFinished = activityRequest === actProgressRequests[email]
          && applyActivityProgress(email, data.activityProgress);
        if (mainStoryLive === accountOptionCache("mainStoryLive", email) && typeof data.mainStoryRunning === "boolean") {
          applyMainStoryProgress(email, data.mainStoryRunning, data.mainStoryBattle, data.mainStoryStage);
        }
        if (data.gacha) applyGachaJob(email, data.gacha);
        if (Number.isSafeInteger(data.gachaHistoryRevision)) {
          observeGachaHistoryRevision(email, data.gachaHistoryRevision);
        }
        if (data.mailClaim && a.toggles.auto_claim_mail) {
          a.nextClaims ||= {};
          a.nextClaims.auto_claim_mail = data.mailClaim;
          if (email === activeAccount) {
            NEXT_CLAIMS.auto_claim_mail = data.mailClaim;
            renderNextClaims("auto_claim_mail");
          }
        }
        if (data.friendSupportClaim && a.toggles.friend_support) {
          a.nextClaims ||= {};
          a.nextClaims.friend_support = data.friendSupportClaim;
          if (email === activeAccount) {
            NEXT_CLAIMS.friend_support = data.friendSupportClaim;
            renderNextClaims("friend_support");
          }
        }
        if (email === activeAccount && Number.isInteger(data.mailRevision)) {
          $("mailbox-claim_mail")?._updateMailbox?.(data.mailRevision);
        }
        const { entries, logSeq } = data;
        const snapshotChanged = applyStateSyncMeta(email, data);
        if (activityFinished && (!snapshotChanged || data.stateSyncError)) reloadActivityAfterStateChange(email);
        if (entries && entries.length) {
          // 用后端给的产生时刻，而不是此刻——窗口冻结期间积压的记录到这里才被拉回
          entries.forEach((e) => handleAutoTaskResult(e.result, e.prefix, email, e.ts));
          a.logSeq = logSeq;
          if ((!snapshotChanged || data.stateSyncError) && entries.some(entry => entry.result?.id === "main_story")) {
            reloadMainStoryAfterStateSync(email);
          }
        }
        // 重登日志和快照更新可能同时到达，同一轮只需读取一次账号状态。
        if (entries?.length || snapshotChanged) refreshAccountStatus(email);
        if (snapshotChanged) await reloadStoreAfterStateSync(email);
        else if (data.gameDataSnapshot) void syncStoreDataVersion(email, data.gameDataSnapshot);
      } catch (e) { /* 账号可能已下线，忽略 */ }
    }
  } finally {
    autoLogPollPending = false;
  }
}
// 拉某账号最新状态写回缓存（不重登，读后端缓存）
async function refreshAccountStatus(email) {
  const a = ACCOUNTS[email];
  try {
    const data = await api(`/api/status?account=${encodeURIComponent(email)}`);
    if (ACCOUNTS[email] !== a) return;
    const { status, nextClaims, arena, connection, redeemCodes } = data;
    applyStateSyncMeta(email, data);
    applyStatus(email, status, nextClaims, arena, connection, redeemCodes);
  } catch (e) {}
}

// ---------- 装备掉落详情弹窗 ----------
function ensureEquipPopup() {
  let pop = $("equipPopup");
  if (!pop) {
    pop = document.createElement("div");
    pop.id = "equipPopup";
    pop.className = "equip-popup hidden";
    document.body.appendChild(pop);
  }
  return pop;
}

function showEquipPopup(key, anchor) {
  const card = EQUIP_DROPS[key];
  if (!card) return;
  const pop = ensureEquipPopup();
  pop.innerHTML = `<button type="button" class="ep-close" aria-label="关闭装备详情">✕</button>${equipCardHTML(card)}`;
  pop.classList.remove("hidden");
  pop.querySelector(".ep-close").addEventListener("click", hideEquipPopup);

  // 优先在链接下方显示。窗口缩放、横竖屏切换时由 CSS 约束卡片和关闭按钮。
  const r = anchor.getBoundingClientRect();
  const ph = pop.offsetHeight;
  const top = r.bottom + ph + 20 <= window.innerHeight ? r.bottom + 8 : r.top - ph - 8;
  pop.style.setProperty("--ep-x", `${r.left}px`);
  pop.style.setProperty("--ep-y", `${top}px`);
}

function hideEquipPopup() {
  const pop = $("equipPopup");
  if (pop) pop.classList.add("hidden");
}

// 全局点击：装备链接 → 弹窗；点其它地方 → 关闭弹窗 + 收起所有下拉
document.addEventListener("click", (e) => {
  const link = e.target.closest(".equip-link");
  if (link) {
    e.preventDefault();
    showEquipPopup(link.dataset.eqd, link);
    return;
  }
  if (!e.target.closest("#equipPopup")) hideEquipPopup();
  // 点在下拉之外就收起（下拉内部的点击已 stopPropagation / 自行处理）
  if (!e.target.closest(".dropdown")) {
    document.querySelectorAll(".dd-menu").forEach((m) => m.classList.add("hidden"));
    document.querySelectorAll(".dropdown.open").forEach((d) => {
      d.classList.remove("open");
      d.querySelector(".dd-btn")?.setAttribute("aria-expanded", "false");
    });
  }
  // 登录页账号下拉：点在 combo 之外收起
  if (!e.target.closest("#acctCombo")) {
    const sa = $("savedAccts"); if (sa) sa.classList.add("hidden");
  }
  // 左下角账号切换器：点在其之外收起展开框
  if (!e.target.closest("#accSwitcher")) {
    const pop = $("accPop"); if (pop) pop.classList.add("hidden");
  }
  if (!e.target.closest("[data-urgent-help], [data-urgent-help-text]")) {
    closeActivityUrgentHelp();
  }
});

if ($("acctCaret")) $("acctCaret").onclick = (e) => { e.stopPropagation(); toggleSavedMenu(); };

// 退出登录 = 下线当前账号（保留存档，下次可再连接）
function logout() {
  if (activeAccount) accLogout(activeAccount);
}

// ---------- 启动：只拉账号列表，登录由用户在登录页主动触发 ----------
async function initAccounts() {
  loadingSavedAccounts = true;
  renderLoginControls();
  let accountPayload = {};
  try { accountPayload = await api("/api/accounts"); } catch (e) {}
  const list = accountPayload.accounts || [];
  // start.bat test mode keeps the Python account registry alive across a page
  // refresh. Restore every online account without a new login/bootstrap, then
  // return to the account this tab was showing before the refresh.
  if (accountPayload.autoRestore) {
    const online = list.filter((item) => item.online);
    if (online.length) {
      const restored = await Promise.allSettled(
        online.map((item) => api("/api/accounts/restore", { account: item.account })),
      );
      restored.forEach((result) => {
        if (result.status === "fulfilled") rememberAccount(result.value);
      });
      const restoredEmails = Object.keys(ACCOUNTS);
      if (restoredEmails.length) {
        loadingSavedAccounts = false;
        SAVED_ACCTS = list;
        enterApp();
        let preferred = "";
        try { preferred = sessionStorage.getItem(TEST_ACTIVE_ACCOUNT_SS) || ""; } catch { /* optional */ }
        switchAccount(ACCOUNTS[preferred] ? preferred : restoredEmails[0]);
        ensureAutoLogPoll();
        restoredEmails.forEach((email) => ensureAccountStarted(email));
        return;
      }
    }
  }
  // 正常启动时由用户选择本次要登录的账号。
  SAVED_ACCTS = list;
  loadingSavedAccounts = false;
  ACCOUNTS = {};
  activeAccount = null;
  openLoginPage("saved");
}

// ---------- 事件绑定 ----------
$("loginBtn").onclick = doLogin;
$("refreshBtn").onclick = manualRefresh;
$("reconnectBtn").onclick = manualRefresh;
$("logoutBtn").onclick = logout;
$("password").addEventListener("keydown", (e) => { if (e.key === "Enter") doLogin(); });
$("account").addEventListener("input", () => {
  const item = savedAccount($("account").value.trim());
  $("password").placeholder = item?.tokenError
    ? "令牌不可用，请输入密码"
    : (item?.hasToken ? "使用临时token登录" : "密码");
  renderLoginControls();
});
if ($("loginCancel")) $("loginCancel").onclick = returnToLoggedInAccount;

// 板块导航
document.querySelectorAll("#sideNav .nav-item").forEach((n) =>
  n.addEventListener("click", () => showSection(n.dataset.section))
);
// 背包分类切换
document.querySelectorAll(".roster-tabs .rtab").forEach((b) =>
  b.addEventListener("click", () => { rosterTab = b.dataset.rtab; applyRosterTab(); })
);
$("rosterEquipmentStatus").addEventListener("click", event => {
  if (event.target.closest("button")) updateRosterEquipment();
});
window.addEventListener("lucima:section-change", event => {
  if (event.detail.section === "info") updateRosterEquipment();
});
window.addEventListener("lucima:account-change", () => {
  if (ENCYCLOPEDIA_STATE.statusContext?.trigger?.hasAttribute("data-roster-status-filter")) {
    closeEncyclopediaStatusFilter(false);
  }
  if ($("rosterEquipmentGrid").equipment !== activeAcc()?.equipment) setRosterEquipment(null);
});
// 明暗切换
$("themeToggle").onclick = toggleMode;
$("loginThemeBtn").onclick = toggleMode;
// 移动端侧栏
// 抽屉展开/收起：同步遮罩显隐（窄屏用遮罩点击收起，比冒泡判断可靠）
function setDrawer(open) {
  $("sidebar").classList.toggle("collapsed", !open);
  $("sidebarBackdrop").classList.toggle("show", open);
  if (!open) $("accPop")?.classList.add("hidden");
}
$("menuBtn").onclick = () => setDrawer($("sidebar").classList.contains("collapsed"));
$("sidebarBackdrop").onclick = () => setDrawer(false);
$("sidebar").addEventListener("scroll", positionAccountPopover, { passive: true });
window.addEventListener("resize", positionAccountPopover);
window.visualViewport?.addEventListener("resize", positionAccountPopover);
// 清空当前账号日志，同时更新完整日志页和底部日志抽屉。
$("clearLogBtn").onclick = () => {
  const a = activeAcc();
  if (a) a.logHtml = "";
  renderLogViews("");
  logUnread = 0;
  updateLogBadge();
};
// 设置：自定义颜色 + 明暗分段
$("accentPick").addEventListener("input", (e) => setTheme({ accent: e.target.value }));
$("accent2Pick").addEventListener("input", (e) => setTheme({ accent2: e.target.value }));
document.querySelectorAll("#modeSeg button").forEach((b) =>
  b.addEventListener("click", () => setTheme({ mode: b.dataset.mode }))
);

// ---------- 系统设置 ----------
let runtimePlatform = "windows";

function initIOSBackground() {
  const section = $("iosBackgroundSettings");
  const control = $("iosAudioEnabled");
  if (runtimePlatform !== "ios" || !section || !control) return;
  section.classList.remove("hidden");
  const bridge = window.webkit?.messageHandlers?.lucima;
  let timeout;
  let pulse;
  let playing = false;
  window.onLucimaAudio = (state) => {
    clearTimeout(timeout);
    playing = state.playing === true;
    control.checked = playing;
    control.disabled = !bridge;
    $("iosAudioNotice").textContent = state.notice || "";
  };
  const unavailable = () => window.onLucimaAudio({ playing, notice: "未收到系统响应，请稍后重试。" });
  const send = (message) => {
    control.disabled = true;
    clearTimeout(timeout);
    timeout = setTimeout(unavailable, 4000);
    try { bridge.postMessage(message); } catch { unavailable(); }
  };
  if (!bridge) { unavailable(); return; }
  control.onchange = () => send({ op: "audio", enabled: control.checked });
  const visibility = () => {
    clearInterval(pulse);
    if (document.hidden) {
      pulse = setInterval(() => bridge.postMessage({ op: "pulse" }), 1000);
    } else {
      send({ op: "state" });
    }
  };
  document.addEventListener("visibilitychange", visibility);
  visibility();
}

function requestDelayNotice(message, cls = "ok") {
  const el = $("requestDelayNotice");
  if (!el) return;
  el.textContent = message || "";
  el.className = `request-delay-notice${message ? ` ${cls}` : ""}`;
}

let autoReloginSaving = false;
let autoReloginConfig = { enabled: false, delaySeconds: 300 };

function autoReloginNotice(message, cls = "ok") {
  const el = $("autoReloginNotice");
  if (!el) return;
  el.textContent = message || "";
  el.className = `request-delay-notice${message ? ` ${cls}` : ""}`;
}

function syncAutoReloginUI(value = {}) {
  const enabledInput = $("autoReloginEnabled");
  const delayInput = $("autoReloginDelay");
  if (!enabledInput || !delayInput) return;
  const enabled = value.enabled === true;
  const minutes = Math.max(1, Math.min(1440, Math.round(Number(value.delaySeconds ?? 300) / 60) || 5));
  enabledInput.checked = enabled;
  enabledInput.disabled = autoReloginSaving;
  delayInput.value = String(minutes);
  delayInput.disabled = !enabled || autoReloginSaving;
  $("autoReloginFields")?.classList.toggle("request-delay-row-disabled", !enabled);
}

async function saveAutoRelogin() {
  const enabledInput = $("autoReloginEnabled");
  const delayInput = $("autoReloginDelay");
  if (!enabledInput || !delayInput || autoReloginSaving) return;
  const minutes = Math.max(1, Math.min(1440, Math.round(Number(delayInput.value) || 5)));
  const enabled = enabledInput.checked;
  delayInput.value = String(minutes);
  autoReloginSaving = true;
  enabledInput.disabled = true;
  delayInput.disabled = true;
  try {
    const cfg = await api("/api/config", {
      autoReloginEnabled: enabled,
      autoReloginDelaySeconds: minutes * 60,
    });
    autoReloginConfig = cfg.autoRelogin;
    autoReloginNotice("");
  } catch (error) {
    autoReloginNotice(`保存失败：${error.message}`, "err");
  } finally {
    autoReloginSaving = false;
    syncAutoReloginUI(autoReloginConfig);
  }
}

$("autoReloginEnabled")?.addEventListener("change", () => {
  syncAutoReloginUI({
    enabled: $("autoReloginEnabled").checked,
    delaySeconds: Number($("autoReloginDelay").value || 5) * 60,
  });
  saveAutoRelogin();
});
$("autoReloginDelay")?.addEventListener("change", saveAutoRelogin);

function syncRequestDelayUI(value = {}) {
  const enabledInput = $("requestDelayEnabled");
  const msInput = $("requestDelayMs");
  const jitterInput = $("requestDelayJitter");
  const enabled = value.enabled !== false;
  const ms = Math.max(0, Math.min(60000, Number(value.ms ?? REQUEST_DELAY_DEFAULTS.ms) || 0));
  const jitter = Math.max(0, Math.min(100, Number(value.jitter ?? 20) || 0));
  requestDelayRuntime = { enabled, ms, jitter };
  if (!enabledInput || !msInput || !jitterInput) return;
  enabledInput.checked = enabled;
  msInput.value = String(Math.round(ms));
  jitterInput.value = String(Math.round(jitter));
  msInput.disabled = !enabled;
  jitterInput.disabled = !enabled;
  $("requestDelayControls")?.classList.toggle("request-delay-row-disabled", !enabled);
}

async function saveRequestDelay() {
  const enabledInput = $("requestDelayEnabled");
  const msInput = $("requestDelayMs");
  const jitterInput = $("requestDelayJitter");
  if (!enabledInput || !msInput || !jitterInput) return;
  const ms = Math.max(0, Math.min(60000, Math.round(Number(msInput.value) || 0)));
  const jitter = Math.max(0, Math.min(100, Math.round(Number(jitterInput.value) || 0)));
  msInput.value = String(ms);
  jitterInput.value = String(jitter);
  try {
    const cfg = await api("/api/config", {
      requestDelayEnabled: enabledInput.checked,
      requestDelayMs: ms,
      requestDelayJitter: jitter,
    });
    syncRequestDelayUI(cfg.requestDelay);
    requestDelayNotice("");
  } catch (error) {
    requestDelayNotice(`保存失败：${error.message}`, "err");
  }
}

$("requestDelayEnabled")?.addEventListener("change", () => {
  syncRequestDelayUI({
    enabled: $("requestDelayEnabled").checked,
    ms: $("requestDelayMs").value,
    jitter: $("requestDelayJitter").value,
  });
  saveRequestDelay();
});
$("requestDelayMs")?.addEventListener("change", saveRequestDelay);
$("requestDelayJitter")?.addEventListener("change", saveRequestDelay);
// 启动时拉一次 /api/config：系统设置 + 版本号（版本唯一真源在 backend/version.py，
// 前端不写死，免得又出现"关于页 1.0.2 / APK 1.7"各说各话）。
async function loadConfig() {
  try {
    const cfg = await api("/api/config");
    runtimePlatform = cfg.platform || "windows";
    initIOSBackground();
    syncRequestDelayUI(cfg.requestDelay);
    autoReloginConfig = cfg.autoRelogin || autoReloginConfig;
    syncAutoReloginUI(autoReloginConfig);
    syncDownloadPathUI(cfg);
    if ($("aboutVer") && cfg.version) $("aboutVer").textContent = `v${cfg.version}`;
  } catch { /* 忽略：服务器未就绪时静默 */ }
}
loadConfig();

// ---------- 下载路径 ----------
function downloadPathNotice(message, cls = "ok") {
  const element = $("downloadPathNotice");
  if (!element) return;
  element.textContent = message || "";
  element.className = `download-path-notice${message ? ` ${cls}` : ""}`;
}

function androidDownloadLocation() {
  try {
    return window.LucimaFiles?.getDownloadLocation?.() || "";
  } catch {
    return "";
  }
}

function syncDownloadPathUI(config = {}) {
  const input = $("downloadPathInput");
  if (!input) return;
  if (runtimePlatform === "ios") {
    input.readOnly = true;
    input.classList.add("hidden");
    const location = $("iosDownloadPath");
    location.textContent = config.downloadPath;
    location.classList.remove("hidden");
    input.closest(".download-path-row")?.classList.add("ios-documents");
    $("browseDownloadPathBtn")?.classList.add("hidden");
    $("resetDownloadPathBtn")?.classList.add("hidden");
    return;
  }
  const nativeAndroid = runtimePlatform === "android" && window.LucimaFiles;
  input.readOnly = Boolean(nativeAndroid);
  input.value = nativeAndroid
    ? (androidDownloadLocation() || config.downloadPath || "系统下载文件夹（Download）")
    : (config.downloadPath || "");
}

async function persistDownloadPath(path) {
  const normalized = String(path || "").trim();
  if (!normalized || runtimePlatform === "android" || runtimePlatform === "ios") return;
  try {
    const config = await api("/api/config", { downloadPath: normalized });
    syncDownloadPathUI(config);
    downloadPathNotice("");
  } catch (error) {
    downloadPathNotice(error.message, "err");
  }
}

async function browseDownloadPath() {
  downloadPathNotice("");
  if (runtimePlatform === "android" && window.LucimaFiles?.chooseDownloadDirectory) {
    window.LucimaFiles.chooseDownloadDirectory();
    return;
  }
  if (window.pywebview?.api?.chooseDownloadDirectory) {
    try {
      const selected = await window.pywebview.api.chooseDownloadDirectory(
        $("downloadPathInput")?.value || ""
      );
      if (selected) await persistDownloadPath(selected);
    } catch (error) {
      downloadPathNotice(`无法打开文件夹选择器：${error.message || error}`, "err");
    }
    return;
  }
  try {
    const config = await api("/api/config", { resetDownloadPath: true });
    syncDownloadPathUI(config);
    downloadPathNotice("浏览器测试模式使用 Windows 默认下载路径", "ok");
  } catch (error) {
    downloadPathNotice(error.message || "无法读取 Windows 默认下载路径", "err");
  }
}

async function resetDownloadPath() {
  downloadPathNotice("");
  if (runtimePlatform === "android" && window.LucimaFiles?.resetDownloadDirectory) {
    try {
      $("downloadPathInput").value = window.LucimaFiles.resetDownloadDirectory();
    } catch (error) {
      downloadPathNotice(error.message || "恢复默认路径失败", "err");
    }
    return;
  }
  try {
    const config = await api("/api/config", { resetDownloadPath: true });
    syncDownloadPathUI(config);
  } catch (error) {
    downloadPathNotice(error.message, "err");
  }
}

window.onLucimaDownloadDirectoryChanged = (location) => {
  if ($("downloadPathInput")) $("downloadPathInput").value = location || "";
  downloadPathNotice("");
};

$("browseDownloadPathBtn")?.addEventListener("click", browseDownloadPath);
$("resetDownloadPathBtn")?.addEventListener("click", resetDownloadPath);
$("downloadPathInput")?.addEventListener("change", (event) => {
  persistDownloadPath(event.target.value);
});
$("downloadPathInput")?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    event.target.blur();
  }
});

// ---------- 自助更新 ----------
let updateState = null;
let updateAutoShownVersion = "";
let updateStatusPending = false;
let updateAboutCheckPromise = null;
let updateAboutChecking = false;
let updateAboutCheckSequence = 0;
let updateProgressPollToken = 0;
let updateProgressPollTimer = null;
let updateDialogMode = "update";
let updateStartupReady = false;
let updateStartupBlocked = true;
let updateStartupCheckPending = false;
let updateStartupCheckPromise = null;
let updateLastSuccessfulCheckAt = 0;
const UPDATE_STALE_AFTER_MS = 60 * 60 * 1000;

function formatUpdateBytes(value) {
  const bytes = Math.max(0, Number(value) || 0);
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

function resetUpdateProgress() {
  const progress = $("updateProgress");
  if (!progress) return;
  progress.classList.add("hidden");
  progress.classList.remove("indeterminate");
  $("updateProgressBar").style.width = "0%";
  $("updateProgressTrack").setAttribute("aria-valuenow", "0");
}

function renderUpdateProgress(progressState) {
  const progress = $("updateProgress");
  if (!progress) return;
  const phase = String(progressState?.phase || "idle");
  if (phase === "idle") {
    resetUpdateProgress();
    return;
  }
  const downloaded = Math.max(0, Number(progressState?.downloadedBytes) || 0);
  const total = Math.max(0, Number(progressState?.totalBytes) || 0);
  const percent = total ? Math.min(100, Math.max(0, Number(progressState?.percent) || 0)) : 0;
  const labels = {
    preparing: "正在准备下载",
    "checking-base": "正在校验已安装的应用",
    downloading: "正在下载更新",
    verifying: "正在校验更新",
    "applying-delta": "正在合成增量更新",
    waiting: "正在等待当前任务结束",
    "preparing-install": "正在准备安装",
    ready: "更新包已准备完成",
    restarting: "正在准备重启",
  };
  const determinate = phase === "downloading" && total > 0;
  const downloadComplete = phase !== "downloading" && total > 0 && downloaded >= total;
  progress.classList.remove("hidden");
  progress.classList.toggle("indeterminate", !determinate && !downloadComplete);
  $("updateProgressLabel").textContent = labels[phase] || "正在处理更新";
  $("updateProgressValue").textContent = determinate
    ? `${formatUpdateBytes(downloaded)} / ${formatUpdateBytes(total)}  ${percent.toFixed(1)}%`
    : (downloadComplete ? "下载完成" : "请稍候");
  $("updateProgressBar").style.width = determinate ? `${percent}%` : (downloadComplete ? "100%" : "");
  const track = $("updateProgressTrack");
  if (determinate || downloadComplete) {
    track.setAttribute("aria-valuenow", String(downloadComplete ? 100 : percent));
  } else {
    track.removeAttribute("aria-valuenow");
  }
}

function stopUpdateProgressPolling() {
  updateProgressPollToken += 1;
  clearTimeout(updateProgressPollTimer);
  updateProgressPollTimer = null;
}

function startUpdateProgressPolling() {
  stopUpdateProgressPolling();
  const token = updateProgressPollToken;
  const poll = async () => {
    try {
      const state = await api("/api/update/status");
      if (token !== updateProgressPollToken) return;
      updateState = state;
      if (state.installing || state.progress?.phase !== "idle") renderUpdateProgress(state.progress);
    } catch { /* 安装请求仍在运行时，短暂的状态轮询失败不终止更新 */ }
    if (token === updateProgressPollToken) updateProgressPollTimer = setTimeout(poll, 400);
  };
  poll();
}

function renderUpdateAvailability(state) {
  const button = $("aboutUpdateBtn");
  if (!button) return;
  const checking = updateAboutChecking;
  const status = checking ? "checking" : state?.available ? "update"
    : state?.lastError ? "error" : state?.checked ? "latest" : "idle";
  const labels = {
    checking: "正在检查更新",
    update: "发现新版本，点击查看更新",
    latest: "已是最新，点击重新检查更新",
    error: "检查失败，点击重试",
    idle: state?.testServer ? "测试环境，点击检查更新" : "点击检查更新",
  };
  button.dataset.state = status;
  button.disabled = checking;
  button.setAttribute("aria-busy", String(checking));
  button.setAttribute("aria-label", labels[status]);
  button.title = labels[status];
}

function checkUpdatesFromAbout(manual = true) {
  if (updateAboutCheckPromise) return updateAboutCheckPromise;
  updateAboutCheckSequence += 1;
  updateAboutChecking = true;
  renderUpdateAvailability(updateState);
  updateAboutCheckPromise = (async () => {
    try {
      if (updateStartupCheckPromise) await updateStartupCheckPromise;
      const state = await fetchFreshUpdateStatus();
      updateState = state;
      if (state.testServer) {
        if (manual) showMessageToast("测试环境不检查更新");
        return;
      }
      if (state.lastError) throw new Error(state.lastError);
      updateLastSuccessfulCheckAt = Number(state.lastCheckedAt) || Date.now();
      if (state.available) {
        updateAutoShownVersion = state.latestVersion;
        if (manual) showMessageToast(`发现新版本 ${state.latestVersion}`);
        if (state.forced) openUpdateDialog(state);
      } else {
        if (manual) showMessageToast(`已是最新版本 ${state.currentVersion}`);
        if (updateDialogMode === "update" && !state.forced) closeUpdateDialog();
      }
    } catch (error) {
      updateState = { ...(updateState || {}), checking: false, lastError: error?.message || "检查更新失败" };
      if (manual) showMessageToast(error?.message || "检查更新失败", "err");
    } finally {
      updateAboutChecking = false;
      updateAboutCheckPromise = null;
      renderUpdateAvailability(updateState);
    }
  })();
  return updateAboutCheckPromise;
}

function openUpdateDialog(state = updateState) {
  if (!state?.available) return;
  window.LucimaIntro?.clear();
  updateDialogMode = "update";
  updateState = state;
  const forced = !!state.forced;
  $("updateEyebrow").textContent = forced ? "需要更新后继续使用" : "发现新版本";
  $("updateTitle").textContent = `LucimaTools ${state.latestVersion}`;
  $("updateSummary").textContent = forced
    ? `当前版本 ${state.currentVersion} 已停止支持。`
    : `当前版本 ${state.currentVersion}，更新准备就绪。`;
  const notes = Array.isArray(state.notes) ? state.notes.filter(Boolean) : [];
  const notesEl = $("updateNotes");
  notesEl.classList.toggle("empty", !notes.length);
  notesEl.innerHTML = notes.length
    ? notes.map((note) => `<li>${filterEscape(note)}</li>`).join("")
    : "此版本暂无更新说明";
  $("updateIgnoreBtn").classList.toggle("hidden", forced);
  $("updateModal").querySelector(".update-actions")?.classList.toggle("forced", forced);
  const installButton = $("updateInstallBtn");
  // A forced manifest without a package must remain blocking, but the only
  // available action is a retry instead of a permanently disabled dialog.
  const supported = state.installSupported || state.manualDownload;
  const canRetryManifest = forced && (!state.artifactAvailable || !supported);
  installButton.disabled = canRetryManifest ? false : (!state.artifactAvailable || !supported || !!state.installing);
  installButton.textContent = canRetryManifest
    ? "重新检查"
    : (state.installing ? "正在准备…" : state.manualDownload ? "下载 IPA" : "立即更新");
  if (state.installing) renderUpdateProgress(state.progress);
  else resetUpdateProgress();
  $("updateStatus").className = "update-status";
  $("updateStatus").textContent = !state.artifactAvailable
    ? "服务器尚未提供当前平台的安装包。"
    : state.manualDownload ? "请在「文件」中取出 IPA，使用原签名身份重新签名并覆盖安装。"
    : (!state.installSupported ? "源码调试模式不会覆盖本地工程，请在打包版本中测试安装。" : "");
  $("updateModal").classList.remove("hidden");
  document.body.classList.add("update-dialog-open");
  requestAnimationFrame(() => (forced ? installButton : $("updateIgnoreBtn"))?.focus());
}

function closeUpdateDialog() {
  if (updateState?.forced || updateStartupBlocked) return;
  $("updateModal")?.classList.add("hidden");
  document.body.classList.remove("update-dialog-open");
}

function openUpdateCheckFailureDialog(message = "无法获取最新版本，请检查网络后重试。") {
  updateDialogMode = "check-error";
  updateState = {
    ...(updateState || {}),
    available: false,
    forced: false,
    startupError: true,
    artifactAvailable: false,
    installSupported: false,
    installing: false,
    notes: [],
  };
  $("updateEyebrow").textContent = "无法继续使用";
  $("updateTitle").textContent = "无法获取最新版本";
  $("updateSummary").textContent = "请确认网络连接正常，完成版本检查后才能进入主界面。";
  const notesEl = $("updateNotes");
  notesEl.classList.add("empty");
  notesEl.textContent = "更新服务暂时不可用。";
  $("updateIgnoreBtn").classList.add("hidden");
  $("updateModal").querySelector(".update-actions")?.classList.add("forced");
  const retry = $("updateInstallBtn");
  retry.disabled = false;
  retry.textContent = "重新检查";
  resetUpdateProgress();
  $("updateStatus").className = "update-status err";
  $("updateStatus").textContent = message;
  $("updateModal").classList.remove("hidden");
  document.body.classList.add("update-dialog-open");
  requestAnimationFrame(() => retry.focus());
}

function sleepForUpdateCheck(ms) {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

async function fetchFreshUpdateStatus() {
  let state = await api("/api/update/check", {});
  const deadline = Date.now() + 20000;
  // request_check is intentionally non-blocking when the background checker
  // already owns the lock. Wait for that check to settle before deciding.
  while (!state?.testServer && (state?.checking || (!state?.checked && !state?.lastError))
         && Date.now() < deadline) {
    await sleepForUpdateCheck(250);
    state = await api("/api/update/status");
  }
  if (!state?.testServer && (state?.checking || !state?.checked) && !state?.lastError) {
    throw new Error("版本检查超时");
  }
  return state;
}

function setLoginUpdateGate(ready, message = "") {
  updateStartupReady = !!ready;
  loginGateMessage = message;
  renderLoginControls();
}

async function runStartupUpdateCheck() {
  if (updateStartupCheckPromise) return updateStartupCheckPromise;
  updateStartupCheckPending = true;
  setLoginUpdateGate(false, "正在检查最新版本，请稍候…");
  updateStartupCheckPromise = (async () => {
    try {
      const state = await fetchFreshUpdateStatus();
      updateState = state;
      if (state.testServer) {
        updateLastSuccessfulCheckAt = Date.now();
        updateStartupBlocked = false;
        setLoginUpdateGate(true);
        closeUpdateDialog();
        return state;
      }
      if (state.lastError) throw new Error(state.lastError);
      updateLastSuccessfulCheckAt = Number(state.lastCheckedAt) || Date.now();
      if (state.forced) {
        updateStartupBlocked = true;
        setLoginUpdateGate(false, "当前版本需要更新后才能继续使用。");
        openUpdateDialog(state);
      } else {
        updateStartupBlocked = false;
        setLoginUpdateGate(true);
        renderUpdateAvailability(state);
        if (state.available && !state.ignored) openUpdateDialog(state);
        else closeUpdateDialog();
      }
      return state;
    } catch (error) {
      updateStartupBlocked = true;
      setLoginUpdateGate(false, "无法获取最新版本，请完成检查后再登录。");
      openUpdateCheckFailureDialog(error?.message || "更新检查失败");
      return null;
    } finally {
      updateStartupCheckPending = false;
      updateStartupCheckPromise = null;
    }
  })();
  return updateStartupCheckPromise;
}

async function refreshUpdateStatus(autoShow = false, forceCheck = false) {
  if (updateStatusPending || updateStartupCheckPending || updateAboutChecking) return;
  const aboutSequence = updateAboutCheckSequence;
  updateStatusPending = true;
  try {
    const state = forceCheck ? await fetchFreshUpdateStatus() : await api("/api/update/status");
    if (updateAboutChecking || aboutSequence !== updateAboutCheckSequence) return;
    updateState = state;
    if (!state.testServer && !state.lastError && state.checked && state.lastCheckedAt) {
      updateLastSuccessfulCheckAt = Number(state.lastCheckedAt);
    }
    renderUpdateAvailability(state);
    const shouldShow = state.available && (
      state.forced || (autoShow && !state.ignored && updateAutoShownVersion !== state.latestVersion)
    );
    if (shouldShow) {
      updateAutoShownVersion = state.latestVersion;
      openUpdateDialog(state);
    } else if (!state.available && !$("updateModal")?.classList.contains("hidden") && !updateStartupBlocked) {
      closeUpdateDialog();
    }
  } catch { /* 更新服务不可达不影响主功能 */ }
  finally { updateStatusPending = false; }
}

async function ignoreCurrentUpdate() {
  if (!updateState?.latestVersion || updateState.forced) return;
  const button = $("updateIgnoreBtn");
  button.disabled = true;
  try {
    updateState = await api("/api/update/ignore", { version: updateState.latestVersion });
    closeUpdateDialog();
    renderUpdateAvailability(updateState);
  } catch (error) {
    $("updateStatus").className = "update-status err";
    $("updateStatus").textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

async function installCurrentUpdate() {
  if (updateDialogMode === "check-error") {
    await runStartupUpdateCheck();
    return;
  }
  if (!updateState?.available) return;
  if (!updateState.artifactAvailable || (!updateState.installSupported && !updateState.manualDownload)) {
    // Keep a forced dialog actionable even if the server published its
    // manifest before the platform artifact finished uploading.
    if (updateState.forced) {
      await refreshUpdateStatus(true, true);
    }
    return;
  }
  const installButton = $("updateInstallBtn");
  const ignoreButton = $("updateIgnoreBtn");
  installButton.disabled = true;
  ignoreButton.disabled = true;
  installButton.textContent = "正在准备…";
  $("updateStatus").className = "update-status";
  $("updateStatus").textContent = "正在下载并校验更新，请保持软件运行。";
  renderUpdateProgress({ phase: "preparing" });
  startUpdateProgressPolling();
  try {
    const result = await api("/api/update/install", {});
    stopUpdateProgressPolling();
    if (result.platform === "ios") {
      $("updateStatus").className = "update-status ok";
      $("updateStatus").textContent = `已校验并保存到「文件」中的 LucimaTools 文件夹。请自行签名安装 ${result.fileName}`;
      renderUpdateProgress({ phase: "ready", downloadedBytes: 1, totalBytes: 1 });
      installButton.textContent = "重新下载";
      installButton.disabled = false;
      ignoreButton.disabled = false;
    } else if (result.platform === "android") {
      if (!window.LucimaUpdate?.installUpdate) throw new Error("Android 安装桥不可用");
      $("updateStatus").className = "update-status ok";
      $("updateStatus").textContent = "校验完成，正在打开系统安装界面。";
      renderUpdateProgress({ phase: "ready", downloadedBytes: 1, totalBytes: 1 });
      window.LucimaUpdate.installUpdate(result.installerPath);
      installButton.textContent = "重新打开安装器";
      installButton.disabled = false;
    } else {
      $("updateStatus").className = "update-status ok";
      $("updateStatus").textContent = "校验完成，软件即将重启并完成更新。";
      renderUpdateProgress({ phase: "restarting", downloadedBytes: 1, totalBytes: 1 });
      installButton.textContent = "正在重启…";
    }
  } catch (error) {
    stopUpdateProgressPolling();
    $("updateStatus").className = "update-status err";
    $("updateStatus").textContent = error.message;
    installButton.textContent = "重试更新";
    installButton.disabled = false;
    ignoreButton.disabled = false;
  }
}

let gameDataCheckPending = false;

async function refreshGameDataStatus() {
  const state = await api("/api/resources/status");
  const label = $("gameDataVersion");
  const phases = { checking: "检查中", downloading: "下载中", building: "解析中", waiting_server: "等待维护结束", error: "更新失败" };
  if (label) {
    const version = state.version?.replace(/^catalog_/, "") || "内置资料";
    label.textContent = state.phase && phases[state.phase] ? `${version} · ${phases[state.phase]}` : version;
    label.title = state.error || (state.availableVersion ? `官方资源 ${state.availableVersion}` : "启动和登录时自动检查游戏数据");
  }
  return state;
}

async function checkGameDataFromDev() {
  if (gameDataCheckPending) return;
  const button = $("gameDataCheckBtn");
  gameDataCheckPending = true;
  button.disabled = true;
  button.classList.add("loading");
  try {
    await api("/api/resources/check", {});
    let state;
    const started = Date.now();
    do {
      await new Promise(resolve => setTimeout(resolve, 1000));
      state = await refreshGameDataStatus();
      if (!state.checking && Number(state.checkedAt) * 1000 >= started - 2000) break;
    } while (Date.now() - started < 3 * 60 * 1000);
    if (state.error) throw new Error(state.error);
    showMessageToast(state.checking ? "游戏数据仍在后台更新" : state.phase === "waiting_server"
      ? "游戏数据已下载，等待维护结束后启用" : `游戏数据已更新至 ${state.version?.replace(/^catalog_/, "") || "当前版本"}`);
  } catch (error) {
    showMessageToast(error?.message || "游戏数据更新失败，继续使用原有资料", "err");
  } finally {
    gameDataCheckPending = false;
    button.disabled = false;
    button.classList.remove("loading");
  }
}

function initUpdateUI() {
  $("gameDataCheckBtn")?.addEventListener("click", checkGameDataFromDev);
  window.addEventListener("lucima:section-change", event => {
    if (event.detail?.section === "about") {
      checkUpdatesFromAbout(false);
    } else if (event.detail?.section === "settings" && devPass()) {
      refreshGameDataStatus().catch(() => {});
    }
  });
  setInterval(() => {
    if (document.visibilityState === "visible" && $("section-settings")?.classList.contains("active") && devPass()) {
      refreshGameDataStatus().catch(() => {});
    }
  }, 15000);
  $("aboutUpdateBtn")?.addEventListener("click", () => {
    if (updateAboutChecking) return;
    if (updateState?.available) openUpdateDialog();
    else checkUpdatesFromAbout(true);
  });
  $("updateIgnoreBtn")?.addEventListener("click", ignoreCurrentUpdate);
  $("updateInstallBtn")?.addEventListener("click", installCurrentUpdate);
  runStartupUpdateCheck();
  setTimeout(() => refreshUpdateStatus(true), 4000);
  setTimeout(() => refreshUpdateStatus(true), 18000);
  setInterval(() => refreshUpdateStatus(true), 60 * 60 * 1000);
  const checkOnForeground = () => {
    if (document.visibilityState !== "visible" || !updateStartupReady) return;
    const last = Number(updateLastSuccessfulCheckAt) || 0;
    if (!last || Date.now() - last >= UPDATE_STALE_AFTER_MS) {
      refreshUpdateStatus(true, true);
    }
  };
  document.addEventListener("visibilitychange", checkOnForeground);
  window.addEventListener("focus", checkOnForeground);
}

// ---------- 非阻塞消息弹窗 ----------
function showMessageToast(message, type = "ok") {
  const region = $("messageToastRegion");
  if (!region || !message) return;
  while (region.children.length >= 3) region.firstElementChild?.remove();

  const tones = {
    ok: { duration: 3000, icon: "ui-circle-check" },
    info: { duration: 3000, icon: "ui-circle-info" },
    warn: { duration: 4000, icon: "ui-triangle-alert" },
    err: { duration: 5000, icon: "ui-triangle-alert" },
  };
  const tone = Object.prototype.hasOwnProperty.call(tones, type) ? type : "ok";
  const { duration, icon } = tones[tone];
  const toast = document.createElement("div");
  toast.className = `message-toast ${tone}`;
  toast.setAttribute("role", tone === "err" ? "alert" : "status");
  toast.innerHTML = `<svg class="message-toast-icon" aria-hidden="true"><use href="#${icon}"></use></svg>
    <span class="message-toast-text"></span>
    <button class="message-toast-close" type="button" title="关闭" aria-label="关闭消息"><svg aria-hidden="true"><use href="#ui-x"></use></svg></button>`;
  toast.querySelector(".message-toast-text").textContent = message;
  region.appendChild(toast);

  let timer;
  const dismiss = () => {
    clearTimeout(timer);
    if (!toast.isConnected || toast.classList.contains("leaving")) return;
    toast.classList.add("leaving");
    setTimeout(() => toast.remove(), 180);
  };
  toast.querySelector(".message-toast-close").addEventListener("click", dismiss);
  timer = setTimeout(dismiss, duration);
}

// ---------- 开发者日志 ----------
async function saveDevLog() {
  const btn = $("saveDevLogBtn");
  if (!btn || btn.disabled) return;
  const label = btn.querySelector("span");
  const original = label?.textContent || "保存";
  btn.disabled = true;
  if (label) label.textContent = "导出中…";
  try {
    let result;
    if (runtimePlatform === "android" && window.LucimaFiles?.saveDeveloperLogs) {
      let gameDataVersion = "未知";
      try {
        const resources = await api("/api/resources/status");
        gameDataVersion = String(resources.version || "").replace(/^catalog_/, "")
          || (resources.bundled ? "内置数据" : "未知");
      } catch { /* 数据版本无法读取时仍允许导出日志 */ }
      let receive;
      const finished = new Promise(resolve => { receive = event => resolve(event.detail); });
      window.addEventListener("lucima:log-export", receive);
      try {
        const raw = window.LucimaFiles.saveDeveloperLogs(gameDataVersion);
        const start = typeof raw === "string" ? JSON.parse(raw) : raw;
        result = start?.pending ? await finished : start;
      } finally {
        window.removeEventListener("lucima:log-export", receive);
      }
      if (!result?.ok) throw new Error(result?.detail || "保存开发者日志失败");
    } else {
      result = await api("/api/logs/save", {});
    }
    if (label) label.textContent = "已保存";
    btn.classList.add("save-success");
    showMessageToast(`开发者日志已保存至 ${result.path}`, "ok");
  } catch (e) {
    if (label) label.textContent = "保存失败";
    btn.classList.add("save-failed");
    showMessageToast(e.message || "保存开发者日志失败", "err");
  } finally {
    setTimeout(() => {
      btn.disabled = false;
      if (label) label.textContent = original;
      btn.classList.remove("save-success", "save-failed");
    }, 1600);
  }
}
if ($("saveDevLogBtn")) $("saveDevLogBtn").onclick = saveDevLog;

// 请求草稿按账号区分。
const devLsKey = () => `ark_dev_console::${activeAccount || "_"}`;
function devSaveInput() {
  try {
    frontendStorageSet(devLsKey(), JSON.stringify({
      route: $("devRoute").value, data: $("devData").value,
      useAuth: $("devUseAuth").checked,
    }));
  } catch { /* localStorage 满/禁用：不影响功能 */ }
}
function devLoadInput() {
  try {
    const v = JSON.parse(frontendStorageGet(devLsKey())) || {};
    if (v.route) $("devRoute").value = v.route;
    if (v.data) $("devData").value = v.data;
    if (v.useAuth === false) $("devUseAuth").checked = false;
  } catch { /* 忽略坏数据 */ }
}

// data 输入框的 JSON 实时校验：语法错误当场提示，不等发出去才报
function devCheckJson() {
  const raw = $("devData").value.trim();
  const hint = $("devHint");
  if (!raw) { hint.textContent = "留空 = 只发鉴权字段"; hint.className = "dev-hint"; return {}; }
  try {
    const o = JSON.parse(raw);
    if (o === null || typeof o !== "object" || Array.isArray(o)) {
      hint.textContent = "data 必须是一个 JSON 对象（不是数组/字面量）";
      hint.className = "dev-hint bad";
      return null;
    }
    hint.textContent = `JSON 有效 · ${Object.keys(o).length} 个字段`;
    hint.className = "dev-hint ok";
    return o;
  } catch (e) {
    hint.textContent = `JSON 语法错误：${e.message}`;
    hint.className = "dev-hint bad";
    return null;
  }
}

let DEV_LAST = null;   // 当前响应，用于发送区展示
let DEV_HISTORY = [];
let DEV_RECENT_ROUTES = [];
let DEV_HISTORY_ACCOUNT = "";
let devHistoryTimer = null;
let devHistoryPending = false;

function devHistoryTime(timestamp) {
  if (!Number.isFinite(Number(timestamp))) return "";
  return new Date(Number(timestamp)).toLocaleTimeString("zh-CN", {
    hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  });
}

function renderDevHistory() {
  const list = $("devHistoryList");
  if (!list) return;
  if (!DEV_HISTORY.length) {
    list.innerHTML = '<div class="dev-history-empty">暂无请求记录</div>';
    return;
  }
  list.innerHTML = DEV_HISTORY.map((item, index) => {
    const fields = Object.keys(item.data || {}).length;
    const source = item.source === "console" ? "控制台" : "后台任务";
    const status = item.error ? "请求失败" : item.status == null ? "等待响应" : `HTTP ${item.status}`;
    const meta = [source, devHistoryTime(item.timestamp), status, `${fields} 个字段`, item.useAuth ? "自动鉴权" : "无鉴权"]
      .filter(Boolean).join(" · ");
    return `<div class="dev-history-item">
      <div class="dev-history-copy">
        <strong title="${filterEscape(item.route || "")}">${filterEscape(item.route || "未知 route")}</strong>
        <small>${filterEscape(meta)}</small>
      </div>
      <div class="dev-history-actions">
        <button type="button" class="mini dev-history-copy-request" data-history-copy-request-index="${index}">复制请求</button>
        <button type="button" class="mini dev-history-copy-response" data-history-copy-response-index="${index}">复制响应</button>
        <button type="button" class="mini dev-history-loop" data-history-loop-index="${index}">加入循环</button>
        <button type="button" class="mini dev-history-import" data-history-import-index="${index}">导入</button>
      </div>
    </div>`;
  }).join("");
}

function showDevHistoryCopyFeedback(button, ok) {
  if (!button) return;
  clearTimeout(button._copyFeedbackTimer);
  const original = button.dataset.copyLabel || button.textContent;
  button.dataset.copyLabel = original;
  button.classList.remove("copy-feedback-success", "copy-feedback-error");
  void button.offsetWidth;
  button.classList.add(ok ? "copy-feedback-success" : "copy-feedback-error");
  button.textContent = ok ? "✓" : "!";
  button._copyFeedbackTimer = setTimeout(() => {
    if (!button.isConnected) return;
    button.classList.remove("copy-feedback-success", "copy-feedback-error");
    button.textContent = original;
  }, 1200);
}

async function copyDevHistoryPart(index, kind, button) {
  const item = DEV_HISTORY[index];
  if (!item) return;
  let text = "";
  if (kind === "request") {
    const request = item.request || { route: item.route || "", data: item.data || {} };
    text = JSON.stringify(request, null, 2);
  } else {
    if (item.error) text = `请求失败：${item.error}`;
    else if (typeof item.responseText === "string" && item.responseText.length) text = item.responseText;
    else if (item.isJson) text = JSON.stringify(item.response, null, 2);
    else text = "未收到响应";
  }
  try {
    if (!navigator.clipboard?.writeText) throw new Error("剪贴板不可用");
    await navigator.clipboard.writeText(text);
    showDevHistoryCopyFeedback(button, true);
  } catch {
    showDevHistoryCopyFeedback(button, false);
  }
}

function devImportHistory(index) {
  const item = DEV_HISTORY[index];
  if (!item) return;
  $("devRoute").value = item.route || "";
  $("devData").value = JSON.stringify(item.data || {}, null, 2);
  $("devUseAuth").checked = item.useAuth !== false;
  devCheckJson();
  devSaveInput();
  const card = $("devConsoleCard");
  card?.classList.remove("dev-history-applied");
  void card?.offsetWidth;
  card?.classList.add("dev-history-applied");
  $("devMeta").innerHTML = `<span class="ok">已导入 ${filterEscape(item.route || "请求")}</span>`;
}

async function devRefreshHistory() {
  if (!devPass() || !activeAccount || devHistoryPending) return;
  const email = activeAccount;
  devHistoryPending = true;
  try {
    const result = await api("/api/dev/history", {
      account: email,
      pass: devPass(),
    });
    if (email !== activeAccount) return;
    DEV_HISTORY = Array.isArray(result.history) ? result.history.slice(0, 30) : [];
    const routes = Array.isArray(result.routes)
      ? result.routes.map((route) => String(route || "").trim()).filter(Boolean).slice(0, 30)
      : [];
    if (JSON.stringify(routes) !== JSON.stringify(DEV_RECENT_ROUTES)) {
      DEV_RECENT_ROUTES = routes;
      renderDevRecentRoutes();
    }
    DEV_HISTORY_ACCOUNT = email;
    renderDevHistory();
  } catch { /* 会话切换或退出时静默等待下一轮 */ }
  finally { devHistoryPending = false; }
}

function renderDevRecentRoutes() {
  const holder = $("devPreset");
  if (!holder) return;
  const selected = holder.dataset.val || "";
  const options = DEV_RECENT_ROUTES.map((route) => ({ val: route, label: filterEscape(route) }));
  const current = options.some((option) => option.val === selected) ? selected : "";
  holder.innerHTML = dropdownHTML(
    "dev-preset",
    options,
    current,
    options.length ? "最近运行的 route…" : "暂无运行 route",
  );
  bindDropdown(holder, (value) => {
    if (!value) return;
    $("devRoute").value = value;
    devSaveInput();
  });
}

function ensureDevHistoryPoll() {
  if (!devHistoryTimer) devHistoryTimer = setInterval(devRefreshHistory, 1200);
  devRefreshHistory();
}

const DEV_LOOP_STATES = new Map();
let devLoopItemSeq = 0;

function devLoopState(email = activeAccount) {
  if (!DEV_LOOP_STATES.has(email)) {
    DEV_LOOP_STATES.set(email, {
      items: [], rounds: 1, interval: 1000, running: false, stopRequested: false,
      status: "", statusType: "", wake: null,
    });
  }
  return DEV_LOOP_STATES.get(email);
}

const devClampLoopRounds = (value) => Math.min(9999, Math.max(1, parseInt(value) || 1));
const devClampLoopInterval = (value) => Math.min(60000, Math.max(0, parseInt(value) || 0));

function devRequestSnapshot(item) {
  return {
    id: ++devLoopItemSeq,
    route: String(item?.route || "").trim(),
    data: JSON.parse(JSON.stringify(item?.data || {})),
    useAuth: item?.useAuth !== false,
  };
}

function renderDevLoop() {
  const list = $("devLoopList");
  if (!list || !activeAccount) return;
  const state = devLoopState();
  $("devLoopCountLabel").textContent = `${state.items.length} 条请求`;
  list.innerHTML = state.items.length ? state.items.map((item, index) => {
    const meta = `${Object.keys(item.data || {}).length} 个字段 · ${item.useAuth ? "自动鉴权" : "无鉴权"}`;
    const disabled = state.running ? " disabled" : "";
    return `<div class="dev-loop-item" data-loop-id="${item.id}">
      <span class="dev-loop-index">${index + 1}</span>
      <div class="dev-loop-copy">
        <strong title="${filterEscape(item.route)}">${filterEscape(item.route)}</strong>
        <small>${meta}</small>
      </div>
      <div class="dev-loop-order">
        <button type="button" data-loop-action="up" title="上移" aria-label="上移"${disabled}${index === 0 ? " disabled" : ""}><svg aria-hidden="true"><use href="#ui-chevron-up"></use></svg></button>
        <button type="button" data-loop-action="down" title="下移" aria-label="下移"${disabled}${index === state.items.length - 1 ? " disabled" : ""}><svg aria-hidden="true"><use href="#ui-chevron-down"></use></svg></button>
        <button type="button" data-loop-action="remove" title="移除" aria-label="移除"${disabled}>−</button>
      </div>
    </div>`;
  }).join("") : '<div class="dev-loop-empty">从历史记录或当前发送区加入请求</div>';

  const rounds = $("devLoopRounds");
  const interval = $("devLoopInterval");
  rounds.value = state.rounds;
  interval.value = state.interval;
  rounds.disabled = state.running;
  interval.disabled = state.running;
  $("devLoopAddBtn").disabled = state.running;
  $("devLoopStartBtn").disabled = state.running || !state.items.length;
  $("devLoopStartBtn").classList.toggle("hidden", state.running);
  $("devLoopStopBtn").classList.toggle("hidden", !state.running);
  const status = $("devLoopStatus");
  status.textContent = state.status || (state.items.length ? "等待开始" : "");
  status.className = `dev-loop-status${state.statusType ? ` ${state.statusType}` : ""}`;
}

function devAddLoopRequest(item) {
  const snapshot = devRequestSnapshot(item);
  if (!snapshot.route) return;
  const state = devLoopState();
  if (state.running) return;
  if (state.items.length >= 30) {
    state.status = "循环队列最多添加 30 条请求";
    state.statusType = "bad";
    renderDevLoop();
    return;
  }
  state.items.push(snapshot);
  state.status = `已加入 ${snapshot.route}`;
  state.statusType = "ok";
  renderDevLoop();
}

function devAddCurrentToLoop() {
  const route = $("devRoute").value.trim();
  if (!route) {
    $("devMeta").innerHTML = '<span class="bad">route 不能为空</span>';
    return;
  }
  const data = devCheckJson();
  if (data === null) return;
  devAddLoopRequest({ route, data, useAuth: $("devUseAuth").checked });
}

function devMoveLoopItem(id, action) {
  const state = devLoopState();
  if (state.running) return;
  const index = state.items.findIndex((item) => item.id === id);
  if (index < 0) return;
  if (action === "remove") state.items.splice(index, 1);
  if (action === "up" && index > 0) {
    [state.items[index - 1], state.items[index]] = [state.items[index], state.items[index - 1]];
  }
  if (action === "down" && index < state.items.length - 1) {
    [state.items[index + 1], state.items[index]] = [state.items[index], state.items[index + 1]];
  }
  state.status = "";
  state.statusType = "";
  renderDevLoop();
}

function devShowResponse(result) {
  DEV_LAST = result;
  $("devReq").textContent = JSON.stringify(result.request, null, 2);
  $("devResp").textContent = result.isJson
    ? JSON.stringify(result.json, null, 2)
    : result.rawText;
  const kind = result.isJson ? "JSON" : "明文（非 JSON）";
  const trunc = result.rawLen > (result.rawText || "").length ? "，已截断显示" : "";
  $("devMeta").innerHTML =
    `<span class="${result.status === 200 ? "ok" : "bad"}">HTTP ${result.status}</span>`
    + ` · ${kind}${result.gzip ? " · gzip" : ""} · ${result.rawLen} 字节${trunc} · ${result.elapsedMs}ms`;
}

function devLoopDelay(milliseconds, state) {
  if (!milliseconds) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      state.wake = null;
      resolve();
    }, milliseconds);
    state.wake = () => {
      clearTimeout(timer);
      state.wake = null;
      resolve();
    };
  });
}

function devStopLoop() {
  const state = devLoopState();
  if (!state.running) return;
  state.stopRequested = true;
  state.status = "正在停止，等待当前请求完成…";
  state.statusType = "warn";
  state.wake?.();
  renderDevLoop();
}

async function devStartLoop() {
  const email = activeAccount;
  const state = devLoopState(email);
  if (!email || state.running || !state.items.length) return;
  state.rounds = devClampLoopRounds($("devLoopRounds").value);
  state.interval = devClampLoopInterval($("devLoopInterval").value);
  const queue = state.items.map(devRequestSnapshot);
  const total = state.rounds * queue.length;
  let sent = 0;
  let failures = 0;
  let stopReason = "";
  state.running = true;
  state.stopRequested = false;
  state.statusType = "run";
  renderDevLoop();
  try {
    outer: for (let round = 1; round <= state.rounds; round++) {
      for (let index = 0; index < queue.length; index++) {
        if (state.stopRequested) { stopReason = "已手动停止"; break outer; }
        if (activeAccount !== email) { stopReason = "账号已切换，循环已停止"; break outer; }
        const item = queue[index];
        state.status = `第 ${round} / ${state.rounds} 轮 · ${index + 1} / ${queue.length} · ${item.route}`;
        renderDevLoop();
        try {
          const result = await api("/api/dev/call", {
            account: email, route: item.route, data: item.data,
            useAuth: item.useAuth, pass: devPass(),
          });
          sent += 1;
          if (result.status !== 200) failures += 1;
          if (email === activeAccount) devShowResponse(result);
        } catch (error) {
          sent += 1;
          failures += 1;
          if (email === activeAccount) {
            $("devMeta").innerHTML = `<span class="bad">请求失败：${filterEscape(error.message)}</span>`;
            $("devResp").textContent = "";
          }
        }
        if (sent < total && !state.stopRequested) await devLoopDelay(state.interval, state);
      }
    }
  } finally {
    state.running = false;
    state.stopRequested = false;
    state.wake = null;
    state.status = stopReason || `已完成 ${state.rounds} 轮，共发送 ${sent} 条请求${failures ? `，${failures} 条异常` : ""}`;
    state.statusType = stopReason ? "warn" : (failures ? "bad" : "ok");
    if (email === activeAccount) renderDevLoop();
  }
}

async function devSend() {
  const route = $("devRoute").value.trim();
  if (!route) { $("devMeta").innerHTML = `<span class="bad">route 不能为空</span>`; return; }
  const data = devCheckJson();
  if (data === null) { $("devMeta").innerHTML = `<span class="bad">data 不是合法 JSON，未发送</span>`; return; }
  devSaveInput();
  const btn = $("devSendBtn");
  btn.disabled = true; btn.textContent = "发送中…";
  $("devMeta").innerHTML = "";
  try {
    const r = await api("/api/dev/call", {
      account: activeAccount, route, data, useAuth: $("devUseAuth").checked,
      pass: devPass(),
    });
    devShowResponse(r);
    devRefreshHistory();
  } catch (e) {
    $("devMeta").innerHTML = `<span class="bad">请求失败：${e.message}</span>`;
    $("devResp").textContent = "";
  } finally {
    btn.disabled = false; btn.textContent = "发送请求";
  }
}

// 当前页面的临时状态不写入持久化存储。
let DEV_PASS = "";
const devPass = () => DEV_PASS;

let devGateTimer = null;
function bindDevGate() {
  const box = $("devGate");
  if (!box || box.dataset.bound) return;
  box.dataset.bound = "1";
  box.addEventListener("input", () => {
    clearTimeout(devGateTimer);
    const v = box.value;
    if (!v.trim()) return;
    devGateTimer = setTimeout(async () => {
      let ok = false;
      try { ok = !!(await api("/api/dev/unlock", { pass: v })).ok; } catch { ok = false; }
      if (!ok) return;
      DEV_PASS = v.trim();
      box.value = "";
      box.blur();
      renderDevConsole();
    }, 250);
  });
}

let devUpdateChannelState = null;
let devUpdateChannelPending = false;
let devUpdateChannelError = "";

function renderDevUpdateChannel(selectedChannel = null) {
  const holder = $("devUpdateChannel");
  if (!holder) return;
  const state = devUpdateChannelState || updateState || {};
  holder.innerHTML = dropdownHTML("", [
    { val: "stable", label: "稳定版" },
    { val: "preview", label: "预览版" },
  ], selectedChannel || state.channel || "stable");
  const dropdown = holder.querySelector(".dropdown");
  const button = dropdown.querySelector(".dd-btn");
  button.disabled = devUpdateChannelPending;
  button.setAttribute("aria-labelledby", "devUpdateChannelLabel");
  bindDropdown(dropdown, channel => checkDevUpdateChannel(channel));
  const refresh = $("devUpdateCheckBtn");
  refresh.disabled = devUpdateChannelPending;
  refresh.classList.toggle("loading", devUpdateChannelPending);
  const status = $("devUpdateChannelStatus");
  const error = devUpdateChannelError || state.lastError;
  status.className = `dev-hint dev-update-status${!devUpdateChannelPending && error ? " bad" : ""}`;
  status.textContent = devUpdateChannelPending ? "正在检查更新…"
    : error ? `检查失败：${error}`
    : state.testServer ? "网页测试版不检查更新"
    : state.checking ? "正在检查更新…"
    : !state.checked ? "尚未检查"
    : state.available ? `发现新版本 ${state.latestVersion}`
    : `当前 ${state.currentVersion} · 通道最新 ${state.latestVersion}`;
}

async function checkDevUpdateChannel(channel = null) {
  if (devUpdateChannelPending) return;
  devUpdateChannelPending = true;
  devUpdateChannelError = "";
  renderDevUpdateChannel(channel);
  try {
    devUpdateChannelState = channel
      ? await api("/api/update/channel", { channel, pass: devPass() })
      : await api("/api/update/check", {});
    if (!devUpdateChannelState.testServer && devUpdateChannelState.checking) {
      devUpdateChannelState = await fetchFreshUpdateStatus();
    }
    updateState = devUpdateChannelState;
    if (!updateState.lastError && updateState.checked) {
      updateLastSuccessfulCheckAt = Number(updateState.lastCheckedAt) || Date.now();
    }
    updateAutoShownVersion = "";
    renderUpdateAvailability(updateState);
    if (!updateState.testServer && !updateState.lastError && updateState.available && !updateState.ignored) {
      updateAutoShownVersion = updateState.latestVersion;
      openUpdateDialog(updateState);
    }
  } catch (error) {
    devUpdateChannelError = error.message || "请求失败";
    const state = await api("/api/update/status").catch(() => null);
    if (state) {
      devUpdateChannelState = updateState = state;
      renderUpdateAvailability(state);
    }
  } finally {
    devUpdateChannelPending = false;
    renderDevUpdateChannel();
  }
}

function renderDevConsole() {
  const card = $("devConsoleCard");
  if (!card) return;
  const on = !!devPass();
  card.style.display = on ? "" : "none";
  if (on && !card.dataset.bound) {
    card.dataset.bound = "1";
    refreshGameDataStatus().catch(() => {});
    renderDevUpdateChannel();
    api("/api/update/status").then(state => {
      if (!devUpdateChannelPending && !devUpdateChannelState) {
        devUpdateChannelState = state;
        renderDevUpdateChannel();
      }
    }).catch(() => {});
    $("devUpdateCheckBtn").onclick = () => checkDevUpdateChannel();
    renderDevRecentRoutes();
    $("devSendBtn").onclick = devSend;
    $("devLoopAddBtn").onclick = devAddCurrentToLoop;
    $("devLoopStartBtn").onclick = devStartLoop;
    $("devLoopStopBtn").onclick = devStopLoop;
    $("devHistoryList").addEventListener("click", (event) => {
      const importButton = event.target.closest("[data-history-import-index]");
      const loopButton = event.target.closest("[data-history-loop-index]");
      const copyRequestButton = event.target.closest("[data-history-copy-request-index]");
      const copyResponseButton = event.target.closest("[data-history-copy-response-index]");
      if (importButton) devImportHistory(Number(importButton.dataset.historyImportIndex));
      if (loopButton) devAddLoopRequest(DEV_HISTORY[Number(loopButton.dataset.historyLoopIndex)]);
      if (copyRequestButton) copyDevHistoryPart(Number(copyRequestButton.dataset.historyCopyRequestIndex), "request", copyRequestButton);
      if (copyResponseButton) copyDevHistoryPart(Number(copyResponseButton.dataset.historyCopyResponseIndex), "response", copyResponseButton);
    });
    $("devLoopList").addEventListener("click", (event) => {
      const button = event.target.closest("[data-loop-action]");
      const row = event.target.closest("[data-loop-id]");
      if (button && row) devMoveLoopItem(Number(row.dataset.loopId), button.dataset.loopAction);
    });
    $("devLoopRounds").addEventListener("input", (event) => {
      event.target.value = event.target.value.replace(/[^0-9]/g, "").slice(0, 4);
    });
    $("devLoopRounds").addEventListener("change", (event) => {
      const state = devLoopState();
      state.rounds = devClampLoopRounds(event.target.value);
      renderDevLoop();
    });
    $("devLoopInterval").addEventListener("input", (event) => {
      event.target.value = event.target.value.replace(/[^0-9]/g, "").slice(0, 5);
    });
    $("devLoopInterval").addEventListener("change", (event) => {
      const state = devLoopState();
      state.interval = devClampLoopInterval(event.target.value);
      renderDevLoop();
    });
    $("devData").addEventListener("input", devCheckJson);
    $("devRoute").addEventListener("change", devSaveInput);
  }
  if (on) {
    if (DEV_HISTORY_ACCOUNT !== activeAccount) {
      DEV_HISTORY = [];
      DEV_RECENT_ROUTES = [];
      DEV_HISTORY_ACCOUNT = activeAccount || "";
      renderDevHistory();
      renderDevRecentRoutes();
    }
    devLoadInput();
    devCheckJson();
    renderDevLoop();
    ensureDevHistoryPoll();
  }
}

function initDevGate() {
  bindDevGate();
  // 删除旧版持久化的状态。
  frontendStorageRemove("ark_dev_pass");
  renderDevConsole();
}

// ---------- 工具箱预览 ----------
function showToolboxHome() {
  closeSchemeTransferMenu();
  stopBackgroundTestPolling();
  closeEncyclopediaStatusFilter(false);
  closeEncyclopediaCard();
  $("encyclopediaPage")?.classList.add("hidden");
  $("encyclopediaDetailPage")?.classList.add("hidden");
  const home = $("toolboxHome");
  if (home) home.classList.remove("hidden");
  document.querySelectorAll("#section-toolbox .tool-page").forEach((page) => page.classList.add("hidden"));
}

// ---------- 图鉴查询 ----------
// Cloud metadata is checked independently of software releases. Per-character
// dossiers and large portrait assets are downloaded only when requested.
const ENCYCLOPEDIA_ALL_ICON = "/assets/ui/hero-all.png";
const ENCYCLOPEDIA_ELEMENTS = [
  { id: "ALL", label: "ALL", icon: ENCYCLOPEDIA_ALL_ICON },
  { id: "Fire", label: "火", icon: "/assets/attributes/fire.png" },
  { id: "Ice", label: "水", icon: "/assets/attributes/water.png" },
  { id: "Earth", label: "木", icon: "/assets/attributes/wood.png" },
  { id: "Light", label: "光", icon: "/assets/attributes/light.png" },
  { id: "Dark", label: "暗", icon: "/assets/attributes/dark.png" },
];
const ENCYCLOPEDIA_JOBS = [
  { id: "ALL", label: "ALL", icon: ENCYCLOPEDIA_ALL_ICON },
  { id: "Warrior", label: "战士", icon: "/assets/jobs/Warrior.png" },
  { id: "Caster", label: "术师", icon: "/assets/jobs/Caster.png" },
  { id: "Sniper", label: "狙击", icon: "/assets/jobs/Sniper.png" },
  { id: "Vanguard", label: "先锋", icon: "/assets/jobs/Vanguard.png" },
  { id: "Defender", label: "重装", icon: "/assets/jobs/Defender.png" },
  { id: "Medic", label: "医疗", icon: "/assets/jobs/Medic.png" },
];
const ENCYCLOPEDIA_STARS = [
  { id: "ALL", label: "ALL", icon: ENCYCLOPEDIA_ALL_ICON },
  { id: "5", label: "5星" },
  { id: "4", label: "4星" },
  { id: "3", label: "3星" },
  { id: "2", label: "2星" },
];
const CHARACTER_FILTER_GROUPS = [
  { type: "element", label: "属性", options: ENCYCLOPEDIA_ELEMENTS, bonds: [] },
  { type: "job", label: "职业", options: ENCYCLOPEDIA_JOBS,
    bonds: [...ENCYCLOPEDIA_JOBS, { id: "Other", label: "通用", icon: "/assets/jobs/Other.png" }] },
  { type: "star", label: "星级", options: ENCYCLOPEDIA_STARS, bonds: ENCYCLOPEDIA_STARS.filter(option => option.id !== "2") },
];
const ENCYCLOPEDIA_STATE = {
  collection: "characters",
  index: null,
  ui: null,
  version: "",
  search: null,
  searchQuery: "",
  pendingCatalog: null,
  filters: { element: [], job: [], star: [], statuses: [] },
  statusDraft: null,
  statusReturnFocus: null,
  statusContext: null,
  mode: "static",
  initialized: false,
  loading: false,
  activeId: null,
  detailGeneration: 0,
  savingImage: false,
  archiveView: {
    zoomFactor: 1,
    scale: 1,
    fitScale: 1,
    panX: 0,
    panY: 0,
    viewport: null,
    stage: null,
    abortController: null,
    resizeObserver: null,
    dragging: false,
    pointerId: null,
    startX: 0,
    startY: 0,
    startPanX: 0,
    startPanY: 0,
    moved: false,
    suppressClickUntil: 0,
  },
};
let encyclopediaIndexPending = null;
let encyclopediaCheckPending = null;
let encyclopediaCheckTimer = null;
let encyclopediaSearchTimer = null;
const encyclopediaCollections = new Map();

function encyclopediaData(collection = ENCYCLOPEDIA_STATE.collection) {
  return window.LucimaEncyclopediaData.forCollection?.(collection) || window.LucimaEncyclopediaData;
}

function encyclopediaCharacterState() {
  return ENCYCLOPEDIA_STATE.collection === "characters" ? ENCYCLOPEDIA_STATE : encyclopediaCollections.get("characters") || {};
}

function rememberEncyclopediaCatalog(collection, catalog) {
  const saved = encyclopediaCollections.get(collection) || { filters: { element: [], job: [], star: [], statuses: [] }, searchQuery: "" };
  Object.assign(saved, { index: catalog.characters, ui: catalog.ui, version: catalog.version, search: catalog.search, pendingCatalog: null });
  encyclopediaCollections.set(collection, saved);
  if (collection === ENCYCLOPEDIA_STATE.collection) applyEncyclopediaCatalog(catalog);
}

async function switchEncyclopediaCollection(collection) {
  if (!["characters", "bonds"].includes(collection) || collection === ENCYCLOPEDIA_STATE.collection || ENCYCLOPEDIA_STATE.savingImage) return;
  closeEncyclopediaStatusFilter();
  const fields = ["index", "ui", "version", "search", "searchQuery", "pendingCatalog", "filters"];
  encyclopediaCollections.set(ENCYCLOPEDIA_STATE.collection, Object.fromEntries(fields.map(key => [key, ENCYCLOPEDIA_STATE[key]])));
  Object.assign(ENCYCLOPEDIA_STATE, { collection, index: null, ui: null, version: "", search: null,
    searchQuery: "", pendingCatalog: null, filters: { element: [], job: [], star: [], statuses: [] } }, encyclopediaCollections.get(collection));
  ENCYCLOPEDIA_STATE.detailGeneration++;
  encyclopediaIndexPending = null;
  encyclopediaCheckPending = null;
  window.clearTimeout(encyclopediaCheckTimer);
  window.clearTimeout(encyclopediaSearchTimer);
  document.querySelectorAll("[data-encyclopedia-collection]").forEach(button => {
    const active = button.dataset.encyclopediaCollection === collection;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  const input = $("encyclopediaSearchInput");
  if (input) {
    input.value = ENCYCLOPEDIA_STATE.searchQuery;
    input.placeholder = collection === "bonds" ? "搜索羁绊名、别名、ID 或拼音" : "搜索角色名、别名、ID 或拼音";
    input.setAttribute("aria-label", collection === "bonds" ? "搜索图鉴羁绊" : "搜索图鉴角色");
  }
  if ($("encyclopediaSearchClear")) $("encyclopediaSearchClear").hidden = !ENCYCLOPEDIA_STATE.searchQuery;
  renderEncyclopediaFilters();
  renderEncyclopediaGrid();
  try { await loadEncyclopediaIndex({ force: true }); }
  catch { /* The loader displays the error only when no cached catalog exists. */ }
}

function encyclopediaEscape(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[character]));
}

const encyclopediaFetch = url => window.LucimaEncyclopediaData.fetchResource(url);
window.fetchEncyclopediaResource = encyclopediaFetch;
let encyclopediaRuntimePromise = null;
function ensureEncyclopediaSpineRuntime() {
  if (window.spine) return Promise.resolve(window.spine);
  if (!encyclopediaRuntimePromise) encyclopediaRuntimePromise = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/static/vendor/spine-webgl.js?v=1";
    script.onload = () => window.spine ? resolve(window.spine) : reject(new Error("动态立绘组件加载失败"));
    script.onerror = () => { script.remove(); reject(new Error("动态立绘组件加载失败")); };
    document.head.appendChild(script);
  }).catch(error => { encyclopediaRuntimePromise = null; throw error; });
  return encyclopediaRuntimePromise;
}

function applyEncyclopediaCatalog(catalog) {
  if (!catalog?.available || !Array.isArray(catalog.characters)) return false;
  if (ENCYCLOPEDIA_STATE.activeId || ENCYCLOPEDIA_STATE.savingImage || !$("encyclopediaStatusModal")?.classList.contains("hidden")) {
    ENCYCLOPEDIA_STATE.pendingCatalog = catalog;
    return false;
  }
  const changed = ENCYCLOPEDIA_STATE.version !== catalog.version;
  ENCYCLOPEDIA_STATE.version = catalog.version;
  ENCYCLOPEDIA_STATE.ui = catalog.ui;
  ENCYCLOPEDIA_STATE.index = catalog.characters;
  ENCYCLOPEDIA_STATE.search = catalog.search || null;
  ENCYCLOPEDIA_STATE.pendingCatalog = null;
  const valid = new Set([...encyclopediaStatusOptions().buff, ...encyclopediaStatusOptions().debuff].map(item => item.id));
  ENCYCLOPEDIA_STATE.filters.statuses = ENCYCLOPEDIA_STATE.filters.statuses.filter(id => valid.has(id));
  updateEncyclopediaStatusFilterButton();
  if (ENCYCLOPEDIA_STATE.initialized) renderEncyclopediaGrid();
  return changed;
}

async function checkEncyclopediaUpdate(force = false) {
  if (encyclopediaCheckPending) return encyclopediaCheckPending;
  const collection = ENCYCLOPEDIA_STATE.collection;
  const work = Promise.resolve().then(async () => {
    try {
      const catalog = await encyclopediaData(collection).check(force);
      if (collection !== ENCYCLOPEDIA_STATE.collection) return catalog;
      if (catalog.version !== ENCYCLOPEDIA_STATE.version || ENCYCLOPEDIA_STATE.pendingCatalog) applyEncyclopediaCatalog(catalog);
      window.clearTimeout(encyclopediaCheckTimer);
      encyclopediaCheckTimer = window.setTimeout(() => {
        if (!document.hidden && $("section-toolbox")?.classList.contains("active")
            && (!$("encyclopediaPage")?.classList.contains("hidden") || !$("encyclopediaDetailPage")?.classList.contains("hidden")))
          void checkEncyclopediaUpdate().catch(() => {});
      }, Math.max(5000, (catalog.checkAfter || 3600) * 1000));
      if (!catalog.available) throw new Error(catalog.error || "暂时无法获取图鉴资料，请联网后重试");
      return catalog;
    } catch (error) {
      if (collection === ENCYCLOPEDIA_STATE.collection && !ENCYCLOPEDIA_STATE.index) {
        const empty = $("encyclopediaEmpty");
        if (empty) { empty.textContent = error.message; empty.classList.remove("hidden"); }
      }
      throw error;
    } finally { if (encyclopediaCheckPending === work) encyclopediaCheckPending = null; }
  });
  encyclopediaCheckPending = work;
  return encyclopediaCheckPending;
}

async function loadEncyclopediaIndex({ force = false, collection = ENCYCLOPEDIA_STATE.collection } = {}) {
  // Team pickers always consume character metadata, independently of the tab.
  if (collection !== ENCYCLOPEDIA_STATE.collection) {
    const client = encyclopediaData(collection);
    let catalog = await client.catalog();
    if (!catalog.available) catalog = await client.check(force);
    if (!catalog.available) throw new Error(catalog.error || "暂时无法获取图鉴资料，请联网后重试");
    rememberEncyclopediaCatalog(collection, catalog);
    return catalog.characters;
  }
  if (ENCYCLOPEDIA_STATE.index && ENCYCLOPEDIA_STATE.ui) {
    void checkEncyclopediaUpdate(force).catch(() => {});
    return ENCYCLOPEDIA_STATE.index;
  }
  if (!encyclopediaIndexPending) {
    const work = Promise.resolve().then(async () => {
      const client = encyclopediaData(collection);
      const cached = await client.catalog();
      if (collection !== ENCYCLOPEDIA_STATE.collection) {
        const catalog = cached.available ? cached : await client.check(force);
        if (!catalog.available) throw new Error(catalog.error || "暂时无法获取图鉴资料，请联网后重试");
        rememberEncyclopediaCatalog(collection, catalog);
        return catalog.characters;
      }
      let result = cached;
      if (cached.available) {
        applyEncyclopediaCatalog(cached);
        void checkEncyclopediaUpdate(force).catch(() => {});
      } else {
        const empty = $("encyclopediaEmpty");
        if (empty) { empty.textContent = "正在获取图鉴资料…"; empty.classList.remove("hidden"); }
        const catalog = await checkEncyclopediaUpdate(force);
        result = catalog;
        if (collection === ENCYCLOPEDIA_STATE.collection) applyEncyclopediaCatalog(catalog);
      }
      return result.characters;
    }).finally(() => { if (encyclopediaIndexPending === work) encyclopediaIndexPending = null; });
    encyclopediaIndexPending = work;
  }
  return encyclopediaIndexPending;
}

async function loadEncyclopediaResourceConfig(entry) {
  const selected = entry || ENCYCLOPEDIA_STATE.index?.find(row => row.id === ENCYCLOPEDIA_STATE.activeId);
  if (!selected) return {};
  const client = encyclopediaData();
  const envelope = await client.detail(ENCYCLOPEDIA_STATE.version, selected);
  return client.config(envelope);
}

function characterMatchesFilter(value, selection = []) {
  return Array.isArray(selection)
    ? !selection.length || selection.includes(value)
    : selection === "ALL" || selection === value;
}

function characterMatchesFilters(entry, filters) {
  return CHARACTER_FILTER_GROUPS.every(({ type }) => characterMatchesFilter(String(entry[type] ?? ""), filters[type]))
    && (!filters.statuses?.length || (entry.statuses || []).some((id) => filters.statuses.includes(id)));
}

function normalizeEncyclopediaSearch(value) {
  return String(value ?? "").normalize("NFKC").trim().replace(/\s+/gu, " ").toLowerCase();
}

function encyclopediaSearchMatches(entry, query, candidates) {
  if (!query) return true;
  if (candidates) return candidates.has(entry.id);
  const terms = [entry.id, entry.name, entry.nameEn, entry.nameE7, ...(entry.aliases || [])];
  return terms.some((term) => normalizeEncyclopediaSearch(term).includes(query));
}

function encyclopediaSearchCandidates(query, search) {
  if (!search || !["ids", "names", "aliases", "pinyin"].every((key) => search[key] && typeof search[key] === "object")) return null;
  const candidates = new Set();
  const pinyinQuery = query.replace(/\s+/gu, "");
  for (const [kind, table] of Object.entries(search)) {
    const needle = kind === "pinyin" ? pinyinQuery : query;
    if (!needle) continue;
    for (const [term, ids] of Object.entries(table)) {
      if (term.includes(needle)) ids.forEach((id) => candidates.add(id));
    }
  }
  return candidates;
}

function characterListMatcher(filters, searchQuery, search) {
  const query = normalizeEncyclopediaSearch(searchQuery);
  const candidates = query ? encyclopediaSearchCandidates(query, search) : null;
  return (entry, indexed = true) => encyclopediaSearchMatches(entry, query, indexed ? candidates : null)
    && characterMatchesFilters(entry, filters);
}

function bindCharacterSearchInput(input, clear, onChange) {
  input?.addEventListener("input", () => {
    if (clear) clear.hidden = !input.value;
    onChange(input.value, false);
  });
  clear?.addEventListener("click", () => {
    input.value = "";
    clear.hidden = true;
    onChange("", true);
    input.focus();
  });
}

function bindEncyclopediaSearch() {
  bindCharacterSearchInput($("encyclopediaSearchInput"), $("encyclopediaSearchClear"), (value, cleared) => {
    ENCYCLOPEDIA_STATE.searchQuery = value;
    window.clearTimeout(encyclopediaSearchTimer);
    if (cleared) renderEncyclopediaGrid();
    else encyclopediaSearchTimer = window.setTimeout(renderEncyclopediaGrid, 120);
  });
}

function characterStatusIconsHTML(statuses, ui = ENCYCLOPEDIA_STATE.ui) {
  const options = encyclopediaStatusOptions(ui);
  const names = new Map([...options.buff, ...options.debuff].map((option) => [option.id, option.name]));
  return statuses.map((id) => {
    const icon = ui?.status_icons?.[id];
    if (!icon) return "";
    const name = names.get(id) || id;
    return `<span class="encyclopedia-status-selected-icon" role="listitem" data-encyclopedia-selected-status="${encyclopediaEscape(id)}" title="${encyclopediaEscape(name)}"><img src="${encyclopediaEscape(icon)}" alt="${encyclopediaEscape(name)}"></span>`;
  }).join("");
}

function encyclopediaFilterButtonHTML(option, type, active, scope = "encyclopedia") {
  const themeIconClass = type === "job" || option.id === "ALL" ? " task-icon-light-invert" : "";
  const content = type === "star" && option.id !== "ALL"
    ? `<span class="encyclopedia-filter-rating" aria-hidden="true"><span>${encyclopediaEscape(option.id)}</span><svg><use href="#ui-star"></use></svg></span>`
    : `<img class="encyclopedia-filter-icon${themeIconClass}" src="${encyclopediaEscape(option.icon)}" alt="">`;
  return `<button type="button" class="encyclopedia-filter-option ${active ? "active" : ""} ${option.id === "ALL" ? "is-all" : ""}" data-${scope}-filter="${type}" data-value="${encyclopediaEscape(option.id)}" aria-label="${encyclopediaEscape(option.label)}" title="${encyclopediaEscape(option.label)}" aria-pressed="${active}">
    ${content}
  </button>`;
}

function updateCharacterFilter(filters, type, value) {
  const selected = filters[type] ?? [];
  if (!Array.isArray(selected)) filters[type] = value;
  else if (value === "ALL") filters[type] = [];
  else filters[type] = selected.includes(value) ? selected.filter(item => item !== value) : [...selected, value];
}

function renderCharacterFilterGroups(host, filters, scope, collection, types = null) {
  if (!host) return;
  host.innerHTML = CHARACTER_FILTER_GROUPS.filter(group => !types || types.includes(group.type)).map(group => {
    const { type, label } = group;
    const options = collection === "bonds" ? group.bonds ?? group.options : group.options;
    if (!options.length) return "";
    const selected = filters[type] ?? [];
    const buttons = options.map(option => {
      const active = Array.isArray(selected) ? (option.id === "ALL" ? !selected.length : selected.includes(option.id)) : selected === option.id;
      return encyclopediaFilterButtonHTML(option, type, active, scope);
    }).join("");
    return `<div class="encyclopedia-filter-group"><span class="encyclopedia-filter-label">${label}</span>
      <div class="encyclopedia-filter-options" id="${scope}${type[0].toUpperCase()}${type.slice(1)}Filters">${buttons}</div></div>`;
  }).join("");
}

function ownedCharacterFiltersHTML(scope, className) {
  return `<div class="encyclopedia-filter-panel ${className}" aria-label="角色筛选器">
        <div class="encyclopedia-search-row" data-${scope}-search-row>
          <div class="encyclopedia-search">
            <svg aria-hidden="true"><use href="#ui-search"></use></svg>
            <input data-${scope}-search type="search" autocomplete="off" spellcheck="false" aria-label="搜索团员" placeholder="搜索角色名、别名、ID 或拼音">
            <button type="button" class="encyclopedia-search-clear" data-${scope}-search-clear aria-label="清除搜索" hidden><svg aria-hidden="true"><use href="#ui-x"></use></svg></button>
          </div>
        </div>
        <div class="encyclopedia-filter-groups" data-${scope}-filter-groups></div>
        <div class="encyclopedia-filter-group encyclopedia-status-filter-group"><span class="encyclopedia-filter-label">状态</span><div class="encyclopedia-status-filter-controls">
          <button type="button" class="encyclopedia-status-filter-button" data-${scope}-status-filter aria-haspopup="dialog" aria-expanded="false" aria-controls="encyclopediaStatusModal"><span>选择状态</span><svg aria-hidden="true"><use href="#ui-chevron-down"></use></svg></button>
          <div class="encyclopedia-status-selected-icons" data-${scope}-status-icons role="list" aria-label="已选状态"></div>
        </div></div>
        <button type="button" class="mini hidden" data-${scope}-filter-retry>重试加载筛选</button>
      </div>`;
}

// 已拥有团员的筛选面板。背包和深渊共享图鉴的选项、多选规则和索引。
function ownedCharacterCatalog(index = encyclopediaCharacterState().index) {
  const catalog = encyclopediaCharacterState();
  return { catalogIndex: index, ui: catalog.ui || {}, search: catalog.search,
    metadata: new Map((index || []).map(entry => [entry.id, entry])) };
}

function filterOwnedCharacters(panel, scope, roles, context, types = null) {
  const { metadata, filters, ui } = context;
  const element = name => panel.querySelector(`[data-${scope}-${name}]`);
  const input = element("search");
  if (input.value !== (filters.query || "")) input.value = filters.query || "";
  element("search-clear").hidden = !input.value;
  const host = element("filter-groups");
  renderCharacterFilterGroups(host, filters, scope, "characters", types);
  const entries = roles.map(role => {
    const id = role.staticId || role.StaticID || role.id, entry = metadata.get(id);
    return { ...role, ...entry, id, name: entry?.name || role.name, star: entry?.star ?? role.initialStar };
  });
  let availableFilters = filters;
  if (!metadata.size) {
    const localTypes = CHARACTER_FILTER_GROUPS.map(group => group.type).filter(type => entries.some(entry => entry[type] != null));
    availableFilters = Object.fromEntries(localTypes.map(type => [type, filters[type]]));
    for (const button of host.querySelectorAll(`[data-${scope}-filter]`)) {
      button.disabled = !localTypes.includes(button.getAttribute(`data-${scope}-filter`));
    }
  }
  const status = element("status-filter"), options = encyclopediaStatusOptions(ui);
  const lazy = scope === "roster" && !context.catalogIndex && !context.error;
  status.disabled = !lazy && !(options.buff.length + options.debuff.length);
  status.classList.toggle("active", filters.statuses.length > 0);
  status.setAttribute("aria-label", filters.statuses.length ? `状态筛选，已选 ${filters.statuses.length} 种状态` : "选择状态，不限状态");
  status.querySelector("span").textContent = context.loading && !metadata.size ? "加载中…" : "选择状态";
  element("status-icons").innerHTML = characterStatusIconsHTML(filters.statuses, ui);
  element("filter-retry").classList.toggle("hidden", !context.error);
  const matches = characterListMatcher(availableFilters, filters.query, context.search);
  return roles.filter((_, index) => matches(entries[index], metadata.has(entries[index].id)));
}

function renderEncyclopediaFilters() {
  renderCharacterFilterGroups($("encyclopediaFilterGroups"), ENCYCLOPEDIA_STATE.filters, "encyclopedia", ENCYCLOPEDIA_STATE.collection);
  updateEncyclopediaStatusFilterButton();
}

function encyclopediaStatusOptions(ui = ENCYCLOPEDIA_STATE.ui) {
  const options = ui?.status_filters || {};
  return {
    buff: Array.isArray(options.buff) ? options.buff : [],
    debuff: Array.isArray(options.debuff) ? options.debuff : [],
  };
}

function updateEncyclopediaStatusFilterButton() {
  const button = $("encyclopediaStatusFilterButton");
  if (!button) return;
  const options = encyclopediaStatusOptions();
  const count = ENCYCLOPEDIA_STATE.filters.statuses.length;
  button.disabled = !ENCYCLOPEDIA_STATE.index || !(options.buff.length + options.debuff.length);
  button.classList.toggle("active", count > 0);
  button.setAttribute("aria-label", count ? `状态筛选，已选 ${count} 种状态` : "选择状态，不限状态");
  const icons = $("encyclopediaStatusSelectedIcons");
  if (icons) icons.innerHTML = characterStatusIconsHTML(ENCYCLOPEDIA_STATE.filters.statuses);
}

function renderEncyclopediaStatusOptions() {
  const ui = ENCYCLOPEDIA_STATE.statusContext?.ui || ENCYCLOPEDIA_STATE.ui;
  const options = encyclopediaStatusOptions(ui);
  const draft = ENCYCLOPEDIA_STATE.statusDraft;
  for (const [tone, hostId] of [["buff", "encyclopediaStatusBuffOptions"], ["debuff", "encyclopediaStatusDebuffOptions"]]) {
    const host = $(hostId);
    if (!host) continue;
    host.innerHTML = options[tone].map((option) => {
      const checked = draft?.has(option.id) || false;
      const icon = ui?.status_icons?.[option.id];
      return `<button type="button" class="encyclopedia-status-option${checked ? " selected" : ""}" data-encyclopedia-status="${encyclopediaEscape(option.id)}" title="${encyclopediaEscape(option.name)}" aria-label="${encyclopediaEscape(option.name)}" aria-pressed="${checked}">
        <img src="${encyclopediaEscape(icon || "")}" alt="">
      </button>`;
    }).join("");
  }
  updateEncyclopediaStatusSelection();
}

function updateEncyclopediaStatusSelection() {
  const count = ENCYCLOPEDIA_STATE.statusDraft?.size || 0;
  const output = $("encyclopediaStatusSelectionCount");
  if (output) output.textContent = `已选 ${count} 种状态`;
  const clear = $("encyclopediaStatusClear");
  if (clear) clear.disabled = count === 0;
}

function openEncyclopediaStatusFilter() {
  const button = $("encyclopediaStatusFilterButton");
  if (!button || button.disabled) return;
  openCharacterStatusFilter({ trigger: button, statuses: ENCYCLOPEDIA_STATE.filters.statuses, onApply: (statuses) => {
    ENCYCLOPEDIA_STATE.filters.statuses = statuses;
    updateEncyclopediaStatusFilterButton();
    renderEncyclopediaGrid();
  } });
}

function openCharacterStatusFilter(context) {
  const modal = $("encyclopediaStatusModal");
  if (!modal) return;
  bindCharacterStatusFilter();
  ENCYCLOPEDIA_STATE.statusContext = context;
  ENCYCLOPEDIA_STATE.statusDraft = new Set(context.statuses);
  ENCYCLOPEDIA_STATE.statusReturnFocus = context.trigger || document.activeElement;
  renderEncyclopediaStatusOptions();
  modal.classList.toggle("abyss-status-modal", !!context.trigger?.closest("#abyssRolePicker"));
  modal.classList.remove("hidden");
  context.trigger?.setAttribute("aria-expanded", "true");
  modal.querySelector(".encyclopedia-status-body").scrollTop = 0;
  modal.querySelector(".scheme-import-close")?.focus();
}

function closeEncyclopediaStatusFilter(restoreFocus = true) {
  const modal = $("encyclopediaStatusModal");
  if (!modal || modal.classList.contains("hidden")) return;
  modal.classList.add("hidden");
  modal.classList.remove("abyss-status-modal");
  ENCYCLOPEDIA_STATE.statusContext?.trigger?.setAttribute("aria-expanded", "false");
  ENCYCLOPEDIA_STATE.statusContext = null;
  ENCYCLOPEDIA_STATE.statusDraft = null;
  const returnFocus = ENCYCLOPEDIA_STATE.statusReturnFocus;
  ENCYCLOPEDIA_STATE.statusReturnFocus = null;
  if (restoreFocus && returnFocus?.isConnected) returnFocus.focus();
  queueMicrotask(() => {
    if (ENCYCLOPEDIA_STATE.pendingCatalog && !ENCYCLOPEDIA_STATE.activeId && !ENCYCLOPEDIA_STATE.savingImage) applyEncyclopediaCatalog(ENCYCLOPEDIA_STATE.pendingCatalog);
  });
}

function applyEncyclopediaStatusFilter() {
  if (!ENCYCLOPEDIA_STATE.statusDraft) return;
  const statuses = [...ENCYCLOPEDIA_STATE.statusDraft], context = ENCYCLOPEDIA_STATE.statusContext;
  closeEncyclopediaStatusFilter();
  context?.onApply(statuses);
}

function encyclopediaFilteredIndex() {
  const matches = characterListMatcher(ENCYCLOPEDIA_STATE.filters, ENCYCLOPEDIA_STATE.searchQuery, ENCYCLOPEDIA_STATE.search);
  return (ENCYCLOPEDIA_STATE.index || []).filter(entry => matches(entry));
}

function renderEncyclopediaGrid() {
  const grid = $("encyclopediaGrid");
  const empty = $("encyclopediaEmpty");
  if (!grid) return;
  const bond = ENCYCLOPEDIA_STATE.collection === "bonds";
  grid.classList.toggle("encyclopedia-grid--bonds", bond);
  const entries = encyclopediaFilteredIndex();
  if (empty) empty.textContent = bond ? "没有符合条件的羁绊" : "没有符合条件的团员";
  grid.innerHTML = entries.map((entry) => `<button class="encyclopedia-preview" type="button" data-encyclopedia-character="${encyclopediaEscape(entry.id)}" aria-label="查看 ${encyclopediaEscape(entry.name || entry.id)} 图鉴">
    <span class="encyclopedia-preview-avatar">${bond && !entry.avatar ? '<span class="encyclopedia-bond-placeholder" aria-hidden="true">◇</span>' : `<img src="${encyclopediaEscape(entry.avatar || "/assets/ui/hero-all.png")}" alt="" loading="lazy">`}</span>
    <span class="encyclopedia-preview-name">${encyclopediaEscape(entry.name || entry.id)}</span>
  </button>`).join("");
  empty?.classList.toggle("hidden", entries.length > 0);
  const count = $("encyclopediaResultCount");
  if (count) count.textContent = String(entries.length);
  const total = $("encyclopediaTotalCount");
  if (total) total.textContent = String((ENCYCLOPEDIA_STATE.index || []).length);
}

function setEncyclopediaMode(mode, rerender = true) {
  ENCYCLOPEDIA_STATE.mode = mode === "dynamic" ? "dynamic" : "static";
  frontendStorageSet("encyclopedia_portrait_mode", ENCYCLOPEDIA_STATE.mode);
  document.querySelectorAll("[data-encyclopedia-mode]").forEach((button) => {
    const active = button.dataset.encyclopediaMode === ENCYCLOPEDIA_STATE.mode;
    button.setAttribute("aria-pressed", String(active));
  });
  if (rerender && ENCYCLOPEDIA_STATE.activeId && !$("encyclopediaDetailPage")?.classList.contains("hidden")) {
    $("encyclopediaCard").dataset.portraitMode = ENCYCLOPEDIA_STATE.mode;
    encyclopediaArchiveViewState().renderer?.setStaticMode(ENCYCLOPEDIA_STATE.mode === "static");
    void encyclopediaArchiveViewState().media?.setMode(ENCYCLOPEDIA_STATE.mode);
  }
}

async function loadEncyclopediaDetail(entry) {
  const envelope = await encyclopediaData().detail(ENCYCLOPEDIA_STATE.version, entry);
  return envelope.character;
}

function encyclopediaArchiveViewState() {
  return ENCYCLOPEDIA_STATE.archiveView;
}

function disposeEncyclopediaArchiveViewport() {
  const view = encyclopediaArchiveViewState();
  view.media?.dispose?.();
  view.media = null;
  view.renderer?.dispose?.();
  view.abortController?.abort?.();
  view.resizeObserver?.disconnect?.();
  view.stopGestures?.();
  view.stopGestures = null;
  view.viewport?.classList.remove("is-dragging");
  view.viewport = null;
  view.stage = null;
  view.shell = null;
  view.scaleNode = null;
  view.card = null;
  view.renderer = null;
  view.abortController = null;
  view.resizeObserver = null;
  view.dragging = false;
  view.pointerId = null;
}

function encyclopediaArchiveClamp(value, minimum, maximum) {
  return Math.min(maximum, Math.max(minimum, value));
}

function updateEncyclopediaZoomControls() {
  const view = encyclopediaArchiveViewState();
  const label = $("encyclopediaZoomValue");
  if (label) label.textContent = `${Math.round((view.scale || view.fitScale || 1) * 100)}%`;
  document.querySelectorAll("[data-encyclopedia-zoom]").forEach((button) => {
    const action = button.dataset.encyclopediaZoom;
    if (action === "out") button.disabled = (view.zoomFactor || 1) <= 0.8 + 0.001;
    if (action === "in") button.disabled = (view.zoomFactor || 1) >= 3 - 0.001;
  });
}

function positionEncyclopediaArchiveViewport(preserveAnchor = false, anchor = null) {
  const view = encyclopediaArchiveViewState();
  const { viewport, stage, shell, scaleNode, card } = view;
  if (!viewport || !stage || !shell || !scaleNode || !card) return;
  const oldStageWidth = stage.offsetWidth || viewport.clientWidth;
  const oldStageHeight = stage.offsetHeight || viewport.clientHeight;
  const oldCenterX = viewport.scrollLeft + viewport.clientWidth / 2;
  const oldCenterY = viewport.scrollTop + viewport.clientHeight / 2;
  const oldAnchorX = preserveAnchor && oldStageWidth > viewport.clientWidth
    ? oldCenterX / oldStageWidth : 0.5;
  const oldAnchorY = preserveAnchor && oldStageHeight > viewport.clientHeight
    ? oldCenterY / oldStageHeight : 0;

  const minimumHeight = card.classList.contains("encyclopedia-bond") ? Math.ceil(parseFloat(getComputedStyle(card).height) || 1) : 1200;
  const naturalHeight = Math.max(minimumHeight, card.offsetHeight || 0, card.scrollHeight || 0);
  const availableWidth = Math.max(1, viewport.clientWidth);
  const fitScale = Math.min(1, availableWidth / 1000);
  const zoomFactor = encyclopediaArchiveClamp(Number(view.zoomFactor) || 1, 0.8, 3);
  const scale = fitScale * zoomFactor;
  const scaledWidth = Math.max(1, Math.round(1000 * scale));
  const scaledHeight = Math.max(1, Math.round(naturalHeight * scale));
  view.fitScale = fitScale;
  view.scale = scale;
  view.zoomFactor = zoomFactor;

  scaleNode.style.width = "1000px";
  scaleNode.style.height = `${naturalHeight}px`;
  scaleNode.style.setProperty("--archive-scale", String(scale));
  scaleNode.style.setProperty("--archive-card-height", `${naturalHeight}px`);
  shell.style.width = `${scaledWidth}px`;
  shell.style.height = `${scaledHeight}px`;
  shell.style.setProperty("--archive-scaled-width", `${scaledWidth}px`);
  shell.style.setProperty("--archive-scaled-height", `${scaledHeight}px`);
  stage.style.width = `${Math.max(viewport.clientWidth, scaledWidth)}px`;
  stage.style.height = `${Math.max(viewport.clientHeight, scaledHeight)}px`;

  const maxScrollX = Math.max(0, viewport.scrollWidth - viewport.clientWidth);
  const maxScrollY = Math.max(0, viewport.scrollHeight - viewport.clientHeight);
  const rect = anchor ? card.getBoundingClientRect() : null;
  const nextX = anchor ? viewport.scrollLeft + rect.left + anchor.x * scale - anchor.clientX
    : preserveAnchor ? oldAnchorX * stage.offsetWidth - viewport.clientWidth / 2 : maxScrollX / 2;
  const nextY = anchor ? viewport.scrollTop + rect.top + anchor.y * scale - anchor.clientY
    : preserveAnchor ? oldAnchorY * stage.offsetHeight - viewport.clientHeight / 2 : 0;
  viewport.scrollLeft = encyclopediaArchiveClamp(nextX, 0, maxScrollX);
  viewport.scrollTop = encyclopediaArchiveClamp(nextY, 0, maxScrollY);
  updateEncyclopediaZoomControls();
}

function initEncyclopediaArchiveViewport(viewport) {
  if (!viewport) return;
  disposeEncyclopediaArchiveViewport();
  const stage = viewport.querySelector(".encyclopedia-archive-stage");
  const shell = viewport.querySelector(".encyclopedia-archive-shell");
  const scaleNode = viewport.querySelector(".encyclopedia-archive-scale");
  const card = viewport.querySelector(".archive-card");
  if (!stage || !shell || !scaleNode || !card) return;
  const view = encyclopediaArchiveViewState();
  const controller = typeof AbortController === "function" ? new AbortController() : null;
  const options = controller ? { signal: controller.signal } : undefined;
  view.viewport = viewport;
  view.stage = stage;
  view.shell = shell;
  view.scaleNode = scaleNode;
  view.card = card;
  view.abortController = controller;
  view.dragging = false;
  view.moved = false;
  view.suppressClickUntil = 0;

  const pointers = new Map();
  let pinch = null;
  let gestureFrame = 0;
  const pairPosition = () => {
    const [first, second] = [...pointers.values()];
    return { clientX: (first.x + second.x) / 2, clientY: (first.y + second.y) / 2,
      distance: Math.hypot(first.x - second.x, first.y - second.y) };
  };
  const capturePointer = (id) => viewport.setPointerCapture?.(id);
  const releasePointer = (id) => {
    if (viewport.hasPointerCapture?.(id)) viewport.releasePointerCapture(id);
  };
  const rebaseGesture = () => {
    pinch = null;
    view.dragging = false;
    view.pointerId = null;
    if (pointers.size >= 2) {
      const pair = pairPosition();
      const rect = card.getBoundingClientRect();
      pinch = { distance: Math.max(1, pair.distance), zoomFactor: view.zoomFactor,
        x: (pair.clientX - rect.left) / view.scale, y: (pair.clientY - rect.top) / view.scale };
      view.dragging = true;
      view.moved = true;
      for (const id of pointers.keys()) capturePointer(id);
    } else if (pointers.size === 1) {
      const [id, point] = [...pointers][0];
      if (!point.interactive || view.moved) {
        view.dragging = true;
        view.pointerId = id;
        view.startX = point.x;
        view.startY = point.y;
        view.startPanX = viewport.scrollLeft;
        view.startPanY = viewport.scrollTop;
        capturePointer(id);
      }
    }
    viewport.classList.toggle("is-dragging", view.dragging);
  };
  const applyGesture = () => {
    gestureFrame = 0;
    if (view.viewport !== viewport) return;
    if (pinch) {
      const pair = pairPosition();
      view.zoomFactor = encyclopediaArchiveClamp(pinch.zoomFactor * pair.distance / pinch.distance, 0.8, 3);
      positionEncyclopediaArchiveViewport(false, { ...pinch, ...pair });
    } else if (view.dragging && view.moved) {
      const point = pointers.get(view.pointerId);
      viewport.scrollLeft = view.startPanX - (point.x - view.startX);
      viewport.scrollTop = view.startPanY - (point.y - view.startY);
    }
  };
  const flushGesture = () => {
    if (!gestureFrame) return;
    cancelAnimationFrame(gestureFrame);
    applyGesture();
  };
  const stopGestures = () => {
    if (gestureFrame) cancelAnimationFrame(gestureFrame);
    gestureFrame = 0;
    const ids = [...pointers.keys()];
    pointers.clear();
    pinch = null;
    view.dragging = false;
    view.pointerId = null;
    viewport.classList.remove("is-dragging");
    for (const id of ids) releasePointer(id);
  };
  view.stopGestures = stopGestures;

  const onPointerDown = (event) => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    if ([...pointers.values()].some((point) => point.type !== event.pointerType)
        || (pointers.size && event.pointerType !== "touch")) return;
    const interactive = Boolean(event.target.closest?.("summary,button,a,input,select,textarea"));
    // A control tap stays native; a second finger can still start a pinch there.
    if (interactive && event.pointerType !== "touch") return;
    flushGesture();
    if (!pointers.size) view.moved = false;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY, type: event.pointerType, interactive });
    rebaseGesture();
    if (pinch) event.preventDefault();
  };
  const onPointerMove = (event) => {
    const point = pointers.get(event.pointerId);
    if (!point) return;
    point.x = event.clientX;
    point.y = event.clientY;
    if (!view.dragging) return;
    const deltaX = event.clientX - view.startX;
    const deltaY = event.clientY - view.startY;
    if (pinch || Math.hypot(deltaX, deltaY) > 4) view.moved = true;
    if (!view.moved) return;
    event.preventDefault();
    if (!gestureFrame) gestureFrame = requestAnimationFrame(applyGesture);
  };
  const onPointerUp = (event) => {
    if (!pointers.has(event.pointerId)) return;
    flushGesture();
    pointers.delete(event.pointerId);
    if (view.moved) view.suppressClickUntil = performance.now() + (event.pointerType === "touch" ? 300 : 80);
    rebaseGesture();
    releasePointer(event.pointerId);
  };
  const onClick = (event) => {
    if (view.suppressClickUntil && performance.now() < view.suppressClickUntil) {
      event.preventDefault();
      event.stopPropagation();
      view.suppressClickUntil = 0;
    }
  };
  viewport.addEventListener("pointerdown", onPointerDown, options);
  viewport.addEventListener("pointermove", onPointerMove, options);
  window.addEventListener("pointerup", onPointerUp, options);
  window.addEventListener("pointercancel", onPointerUp, options);
  viewport.addEventListener("lostpointercapture", onPointerUp, options);
  viewport.addEventListener("click", onClick, { ...options, capture: true });
  window.addEventListener("blur", stopGestures, options);
  const resize = () => positionEncyclopediaArchiveViewport(true, pinch ? { ...pinch, ...pairPosition() } : null);
  window.addEventListener("resize", resize, options);
  if (typeof ResizeObserver === "function") {
    view.resizeObserver = new ResizeObserver(resize);
    view.resizeObserver.observe(viewport);
    view.resizeObserver.observe(card);
  }
  positionEncyclopediaArchiveViewport(false);
}

function setEncyclopediaZoom(action) {
  const view = encyclopediaArchiveViewState();
  if (!view.viewport) return;
  view.stopGestures?.();
  if (action === "reset") view.zoomFactor = 1;
  else if (action === "in") view.zoomFactor = encyclopediaArchiveClamp((view.zoomFactor || 1) * 1.15, 0.8, 3);
  else if (action === "out") view.zoomFactor = encyclopediaArchiveClamp((view.zoomFactor || 1) / 1.15, 0.8, 3);
  positionEncyclopediaArchiveViewport(true);
}

function renderEncyclopediaCard(entry, detail) {
  const card = $("encyclopediaCard");
  const body = $("encyclopediaCardBody");
  if (!card || !body) return;
  disposeEncyclopediaArchiveViewport();
  card.dataset.portraitMode = ENCYCLOPEDIA_STATE.mode;
  $("encyclopediaCardId").textContent = entry.id;
  $("encyclopediaCardTitle").textContent = detail.NAME || entry.name || entry.id;
  $("encyclopediaCardNameEn").textContent = detail.NAME_EN || entry.nameEn || "";
  body.innerHTML = `<div class="encyclopedia-archive-viewport"><div class="encyclopedia-archive-stage"><div class="encyclopedia-archive-shell"><div class="encyclopedia-archive-scale"></div></div></div></div>`;
  if (ENCYCLOPEDIA_STATE.collection === "bonds") {
    const renderer = window.LucimaBondCard.mount({ host: body.querySelector(".encyclopedia-archive-scale"),
      data: detail, version: ENCYCLOPEDIA_STATE.version, fetchResource: encyclopediaFetch });
    initEncyclopediaArchiveViewport(body.querySelector(".encyclopedia-archive-viewport"));
    encyclopediaArchiveViewState().renderer = renderer;
    void renderer.ready.then(() => {
      if (encyclopediaArchiveViewState().renderer === renderer) positionEncyclopediaArchiveViewport(true);
    });
    updateEncyclopediaSaveButton();
    return;
  }
  const renderer = window.LucimaEncyclopediaCard.mount({
    host: body.querySelector(".encyclopedia-archive-scale"),
    data: detail,
    translations: ENCYCLOPEDIA_STATE.ui || {},
    staticMode: ENCYCLOPEDIA_STATE.mode === "static",
    version: ENCYCLOPEDIA_STATE.version,
  });
  initEncyclopediaArchiveViewport(body.querySelector(".encyclopedia-archive-viewport"));
  encyclopediaArchiveViewState().renderer = renderer;
  updateEncyclopediaSaveButton();
  void loadEncyclopediaResourceConfig(entry).then((config) => {
    const view = encyclopediaArchiveViewState();
    if (view.renderer !== renderer) return;
    view.media = window.LucimaEncyclopediaMedia.mount({
      renderer, entry, data: detail, config,
      fetchResource: encyclopediaFetch, loadRuntime: ensureEncyclopediaSpineRuntime,
    });
    void view.media.setMode(ENCYCLOPEDIA_STATE.mode);
  }).catch(error => console.warn("图鉴图片加载失败：", error));
}

async function openEncyclopediaCard(id) {
  const entry = ENCYCLOPEDIA_STATE.index?.find((item) => item.id === id);
  const detailPage = $("encyclopediaDetailPage");
  const listPage = $("encyclopediaPage");
  const body = $("encyclopediaCardBody");
  if (!entry || !detailPage || !body) return;
  if (ENCYCLOPEDIA_STATE.activeId !== id) {
    encyclopediaArchiveViewState().zoomFactor = 1;
    encyclopediaArchiveViewState().scale = 1;
  }
  disposeEncyclopediaArchiveViewport();
  const generation = ++ENCYCLOPEDIA_STATE.detailGeneration;
  ENCYCLOPEDIA_STATE.activeId = id;
  $("toolboxHome")?.classList.add("hidden");
  listPage?.classList.add("hidden");
  detailPage.classList.remove("hidden");
  const bond = ENCYCLOPEDIA_STATE.collection === "bonds";
  detailPage.querySelector(".tool-page-title h2").textContent = bond ? "羁绊图鉴" : "角色图鉴";
  detailPage.querySelector(".encyclopedia-mode")?.classList.toggle("hidden", bond);
  $("content")?.scrollTo({ top: 0, behavior: "auto" });
  document.body.classList.add("encyclopedia-detail-open");
  body.innerHTML = `<div class="encyclopedia-card-loading">加载 ${encyclopediaEscape(entry.name || entry.id)}…</div>`;
  updateEncyclopediaSaveButton();
  try {
    const detail = await loadEncyclopediaDetail(entry);
    if (ENCYCLOPEDIA_STATE.detailGeneration === generation && ENCYCLOPEDIA_STATE.activeId === id) renderEncyclopediaCard(entry, detail);
  } catch (error) {
    if (ENCYCLOPEDIA_STATE.detailGeneration === generation && ENCYCLOPEDIA_STATE.activeId === id) {
      body.innerHTML = `<div class="encyclopedia-card-loading">图鉴卡片加载失败：${encyclopediaEscape(error.message || "未知错误")}</div>`;
    }
  }
}

function showEncyclopediaList() {
  $("encyclopediaDetailPage")?.classList.add("hidden");
  $("encyclopediaPage")?.classList.remove("hidden");
}

function closeEncyclopediaCard() {
  ENCYCLOPEDIA_STATE.detailGeneration += 1;
  ENCYCLOPEDIA_STATE.activeId = null;
  showEncyclopediaList();
  if (ENCYCLOPEDIA_STATE.pendingCatalog && !ENCYCLOPEDIA_STATE.savingImage) applyEncyclopediaCatalog(ENCYCLOPEDIA_STATE.pendingCatalog);
  document.body.classList.remove("encyclopedia-detail-open");
  disposeEncyclopediaArchiveViewport();
  $("encyclopediaCardBody")?.replaceChildren();
  updateEncyclopediaSaveButton();
}

function updateEncyclopediaSaveButton() {
  const button = $("encyclopediaSaveImage");
  if (!button) return;
  button.disabled = ENCYCLOPEDIA_STATE.savingImage || !ENCYCLOPEDIA_STATE.activeId
    || !$("encyclopediaCardBody")?.querySelector(".encyclopedia-ark2, .encyclopedia-bond");
  button.setAttribute("aria-busy", String(ENCYCLOPEDIA_STATE.savingImage));
  button.querySelector("span").textContent = ENCYCLOPEDIA_STATE.savingImage ? "保存中…" : "保存图片";
  document.querySelectorAll("[data-encyclopedia-collection]").forEach(item => { item.disabled = ENCYCLOPEDIA_STATE.savingImage; });
}

async function saveEncyclopediaImageAndroid(filename, pngBase64) {
  const bridge = window.LucimaFiles;
  if (!bridge?.saveEncyclopediaImageStart || !bridge?.saveEncyclopediaImageChunk) {
    throw new Error("当前 Android 版本不支持保存图鉴图片，请更新应用");
  }
  const read = (raw) => {
    const result = typeof raw === "string" ? JSON.parse(raw) : raw;
    if (!result?.ok) throw new Error(result?.detail || "保存图鉴图片失败");
    return result;
  };
  const started = read(bridge.saveEncyclopediaImageStart(filename));
  let complete = false;
  try {
    const chunkSize = 512 * 1024;
    for (let offset = 0; offset < pngBase64.length; offset += chunkSize) {
      // Yield between synchronous native bridge calls so progress can repaint.
      await new Promise((resolve) => setTimeout(resolve, 0));
      const finalChunk = offset + chunkSize >= pngBase64.length;
      const result = read(bridge.saveEncyclopediaImageChunk(started.token, pngBase64.slice(offset, offset + chunkSize), finalChunk));
      if (finalChunk) {
        complete = true;
        return result;
      }
    }
    throw new Error("图鉴图片数据为空");
  } finally {
    if (!complete) {
      try { bridge.saveEncyclopediaImageCancel?.(started.token); } catch { /* Native cleanup also runs on Activity destruction. */ }
    }
  }
}

async function saveEncyclopediaImage() {
  if ($("encyclopediaSaveImage")?.disabled) return;
  const entry = ENCYCLOPEDIA_STATE.index?.find((item) => item.id === ENCYCLOPEDIA_STATE.activeId);
  if (!entry) return;
  ENCYCLOPEDIA_STATE.savingImage = true;
  updateEncyclopediaSaveButton();
  try {
    const [data, config] = await Promise.all([loadEncyclopediaDetail(entry), loadEncyclopediaResourceConfig(entry)]);
    const { pngBase64 } = await window.LucimaEncyclopediaExport.render({
      entry, data, translations: ENCYCLOPEDIA_STATE.ui || {}, config,
      version: ENCYCLOPEDIA_STATE.version, fetchResource: encyclopediaFetch,
      collection: ENCYCLOPEDIA_STATE.collection,
    });
    const name = data.NAME || entry.name || entry.id;
    const result = runtimePlatform === "android"
      ? await saveEncyclopediaImageAndroid(`LucimaTools-encyclopedia-${entry.id}-${name}.png`, pngBase64)
      : await api("/api/encyclopedia/save-image", { characterId: entry.id, name, pngBase64 });
    if (!result?.ok) throw new Error(result?.detail || "保存图鉴图片失败");
    showMessageToast(`图鉴图片已保存：${result.path}`, "ok");
  } catch (error) {
    showMessageToast(`保存图鉴图片失败：${error.message || "未知错误"}`, "err");
  } finally {
    ENCYCLOPEDIA_STATE.savingImage = false;
    if (ENCYCLOPEDIA_STATE.pendingCatalog && !ENCYCLOPEDIA_STATE.activeId) applyEncyclopediaCatalog(ENCYCLOPEDIA_STATE.pendingCatalog);
    updateEncyclopediaSaveButton();
  }
}

function bindCharacterStatusFilter() {
  const modal = $("encyclopediaStatusModal");
  if (!modal || modal.dataset.bound) return;
  modal.dataset.bound = "1";
  $("encyclopediaStatusModal")?.addEventListener("click", (event) => {
    if (event.target.closest("[data-encyclopedia-status-apply]")) applyEncyclopediaStatusFilter();
    else if (event.target.closest("[data-encyclopedia-status-close]")) closeEncyclopediaStatusFilter();
    else {
      const button = event.target.closest("[data-encyclopedia-status]");
      const draft = ENCYCLOPEDIA_STATE.statusDraft;
      if (!button || !draft) return;
      const id = button.dataset.encyclopediaStatus;
      const selected = !draft.has(id);
      if (selected) draft.add(id);
      else draft.delete(id);
      button.classList.toggle("selected", selected);
      button.setAttribute("aria-pressed", String(selected));
      updateEncyclopediaStatusSelection();
    }
  });
  $("encyclopediaStatusClear")?.addEventListener("click", () => {
    ENCYCLOPEDIA_STATE.statusDraft?.clear();
    $("encyclopediaStatusModal")?.querySelectorAll("[data-encyclopedia-status]").forEach((button) => {
      button.setAttribute("aria-pressed", "false");
      button.classList.remove("selected");
    });
    updateEncyclopediaStatusSelection();
  });
  $("encyclopediaStatusApply")?.addEventListener("click", applyEncyclopediaStatusFilter);
  document.addEventListener("keydown", (event) => {
    const modal = $("encyclopediaStatusModal");
    if (modal && !modal.classList.contains("hidden")) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeEncyclopediaStatusFilter();
      } else if (event.key === "Tab") {
        const controls = [...modal.querySelector(".encyclopedia-status-dialog").querySelectorAll("button:not(:disabled), input:not(:disabled)")];
        const first = controls[0], last = controls[controls.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last?.focus();
        } else if ((!event.shiftKey && document.activeElement === last) || !modal.contains(document.activeElement)) {
          event.preventDefault();
          first?.focus();
        }
      }
      return;
    }
  });
}

async function initEncyclopedia() {
  const collection = ENCYCLOPEDIA_STATE.collection;
  if (ENCYCLOPEDIA_STATE.initialized) {
    if (ENCYCLOPEDIA_STATE.pendingCatalog && !ENCYCLOPEDIA_STATE.activeId) applyEncyclopediaCatalog(ENCYCLOPEDIA_STATE.pendingCatalog);
    void loadEncyclopediaIndex({ force: true }).then(() => {
      if (collection === ENCYCLOPEDIA_STATE.collection) renderEncyclopediaGrid();
    }).catch(() => {});
    return;
  }
  ENCYCLOPEDIA_STATE.initialized = true;
  $("encyclopediaCollection")?.addEventListener("click", event => {
    const button = event.target.closest("[data-encyclopedia-collection]");
    if (button) void switchEncyclopediaCollection(button.dataset.encyclopediaCollection);
  });
  ENCYCLOPEDIA_STATE.mode = frontendStorageGet("encyclopedia_portrait_mode") === "dynamic" ? "dynamic" : "static";
  renderEncyclopediaFilters();
  setEncyclopediaMode(ENCYCLOPEDIA_STATE.mode, false);
  bindEncyclopediaSearch();
  $("encyclopediaFilterGroups")?.addEventListener("click", event => {
    const button = event.target.closest("[data-encyclopedia-filter]");
    if (!button) return;
    const { encyclopediaFilter: type, value } = button.dataset;
    updateCharacterFilter(ENCYCLOPEDIA_STATE.filters, type, value);
    renderEncyclopediaFilters();
    renderEncyclopediaGrid();
    event.currentTarget.querySelector(`[data-encyclopedia-filter="${type}"][data-value="${value}"]`)?.focus({ preventScroll: true });
  });
  $("encyclopediaStatusFilterButton")?.addEventListener("click", openEncyclopediaStatusFilter);
  bindCharacterStatusFilter();
  $("encyclopediaGrid")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-encyclopedia-character]");
    if (button) openEncyclopediaCard(button.dataset.encyclopediaCharacter);
  });
  document.querySelectorAll("[data-encyclopedia-zoom]").forEach((button) => button.addEventListener("click", () => setEncyclopediaZoom(button.dataset.encyclopediaZoom)));
  document.querySelectorAll("[data-encyclopedia-mode]").forEach((button) => button.addEventListener("click", () => setEncyclopediaMode(button.dataset.encyclopediaMode)));
  const checkVisible = () => {
    if (!document.hidden && (!$("encyclopediaPage")?.classList.contains("hidden") || !$("encyclopediaDetailPage")?.classList.contains("hidden"))
        && $("section-toolbox")?.classList.contains("active")) void checkEncyclopediaUpdate().catch(() => {});
  };
  document.addEventListener("visibilitychange", checkVisible);
  window.addEventListener("focus", checkVisible);
  $("encyclopediaBack")?.addEventListener("click", showToolboxHome);
  $("encyclopediaDetailBack")?.addEventListener("click", closeEncyclopediaCard);
  $("encyclopediaCardClose")?.addEventListener("click", closeEncyclopediaCard);
  $("encyclopediaSaveImage")?.addEventListener("click", saveEncyclopediaImage);
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || !$("encyclopediaStatusModal")?.classList.contains("hidden")) return;
    if (event.key === "Escape" && !$("encyclopediaDetailPage")?.classList.contains("hidden")) closeEncyclopediaCard();
  });
  try {
    await loadEncyclopediaIndex({ force: true });
    if (collection !== ENCYCLOPEDIA_STATE.collection) return;
    updateEncyclopediaStatusFilterButton();
    renderEncyclopediaGrid();
  } catch (error) {
    if (collection !== ENCYCLOPEDIA_STATE.collection) return;
    console.error("图鉴索引加载失败：", error);
    const empty = $("encyclopediaEmpty");
    if (empty) {
      empty.textContent = error.message || "暂时无法获取图鉴资料，请联网后重试";
      empty.classList.remove("hidden");
    }
  }
}

function showToolboxPage(tool) {
  const pages = {
    "equipment-filter": "equipmentFilterPage",
    "background-limit-test": "backgroundLimitTestPage",
    encyclopedia: "encyclopediaPage",
    gacha: "gachaPage",
    sale: "equipmentSalePage",
  };
  const page = $(pages[tool]);
  if (!page) return;
  if (tool !== "background-limit-test") stopBackgroundTestPolling();
  $("toolboxHome")?.classList.add("hidden");
  document.querySelectorAll("#section-toolbox .tool-page").forEach((entry) => entry.classList.add("hidden"));
  page.classList.remove("hidden");
  if (tool === "equipment-filter") renderEquipmentFilterWorkspace();
  if (tool === "background-limit-test") enterBackgroundLimitTestPage();
  if (tool === "encyclopedia") initEncyclopedia();
  if (tool === "gacha") enterGachaPage();
  if (tool === "sale") enterEquipmentSale();
}

const BACKGROUND_TEST_POLL_MS = 1000;
let backgroundLimitTestTimer = null;
let backgroundLimitTestPollBusy = false;
let backgroundTestRequestSerial = 0;
let backgroundLimitTest = {
  state: "idle",
  startedAtMs: null,
  stoppedAtMs: null,
  capturedAtMs: null,
  appElapsedMs: 0,
  realElapsedMs: 0,
  error: "",
};

function formatBackgroundDuration(value) {
  const ms = Math.max(0, Number(value) || 0);
  const totalTenths = Math.floor(ms / 100);
  const tenths = totalTenths % 10;
  const seconds = Math.floor(totalTenths / 10) % 60;
  const minutes = Math.floor(totalTenths / 600) % 60;
  const hours = Math.floor(totalTenths / 36000);
  return String(hours).padStart(2, "0") + ":" + String(minutes).padStart(2, "0") + ":" + String(seconds).padStart(2, "0") + "." + tenths;
}

function backgroundTestPageOpen() {
  const section = $("section-toolbox");
  return currentSection === "toolbox"
    && !!section?.classList.contains("active")
    && !$("backgroundLimitTestPage")?.classList.contains("hidden");
}

function backgroundTestTimestamp(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function backgroundTestDurations() {
  let real = Math.max(0, Number(backgroundLimitTest.realElapsedMs) || 0);
  const app = Math.max(0, Number(backgroundLimitTest.appElapsedMs) || 0);
  if (backgroundLimitTest.state === "running" && Number.isFinite(Number(backgroundLimitTest.startedAtMs))) {
    real = Math.max(real, Date.now() - Number(backgroundLimitTest.startedAtMs));
  }
  return { app, real };
}

function setBackgroundTestError(message = "") {
  backgroundLimitTest.error = String(message || "");
  const output = $("backgroundTestError");
  if (output) output.textContent = backgroundLimitTest.error;
}

function applyBackgroundTestSnapshot(snapshot) {
  if (!snapshot || typeof snapshot !== "object") throw new Error("后台计时响应格式无效");
  const allowed = new Set(["idle", "running", "completed"]);
  const state = allowed.has(snapshot.state) ? snapshot.state : "idle";
  backgroundLimitTest = {
    ...backgroundLimitTest,
    state,
    startedAtMs: backgroundTestTimestamp(snapshot.startedAtMs),
    stoppedAtMs: backgroundTestTimestamp(snapshot.stoppedAtMs),
    capturedAtMs: backgroundTestTimestamp(snapshot.capturedAtMs),
    appElapsedMs: Math.max(0, Number(snapshot.appElapsedMs) || 0),
    realElapsedMs: Math.max(0, Number(snapshot.realElapsedMs) || 0),
  };
  if (state !== "running") stopBackgroundTestPolling();
  renderBackgroundLimitTest();
}

function renderBackgroundLimitTest() {
  const running = backgroundLimitTest.state === "running";
  const starting = backgroundLimitTest.state === "starting";
  const stopping = backgroundLimitTest.state === "stopping";
  const durations = backgroundTestDurations();
  const status = $("backgroundTestStatus");
  if (!status) return;
  $("backgroundTestActive").textContent = formatBackgroundDuration(durations.app);
  $("backgroundTestReal").textContent = formatBackgroundDuration(durations.real);
  status.className = "background-test-status" + (running ? " running" : (backgroundLimitTest.state === "completed" ? " completed" : (backgroundLimitTest.error ? " error" : "")));
  status.querySelector("span").textContent = starting ? "正在开始" : (stopping ? "正在停止" : (running ? "计时中" : (backgroundLimitTest.state === "completed" ? "已停止" : "未开始")));
  $("backgroundTestStart").disabled = running || starting || stopping;
  $("backgroundTestStart").textContent = backgroundLimitTest.state === "completed" ? "重新开始" : "开始";
  $("backgroundTestStop").disabled = !running;
  const error = $("backgroundTestError");
  if (error) error.textContent = backgroundLimitTest.error || "";
}

function stopBackgroundTestPolling() {
  if (backgroundLimitTestTimer != null) {
    clearInterval(backgroundLimitTestTimer);
    backgroundLimitTestTimer = null;
  }
}

function startBackgroundTestPolling() {
  stopBackgroundTestPolling();
  if (!backgroundTestPageOpen() || document.hidden || backgroundLimitTest.state !== "running") return;
  backgroundLimitTestTimer = setInterval(pollBackgroundTest, BACKGROUND_TEST_POLL_MS);
}

async function pollBackgroundTest() {
  if (backgroundLimitTestPollBusy || backgroundLimitTest.state !== "running" || !backgroundTestPageOpen()) return;
  const requestSerial = backgroundTestRequestSerial;
  backgroundLimitTestPollBusy = true;
  try {
    const snapshot = await api("/api/diagnostics/runtime", { phase: "snapshot" });
    if (requestSerial !== backgroundTestRequestSerial || backgroundLimitTest.state !== "running"
        || !backgroundTestPageOpen()) return;
    setBackgroundTestError("");
    applyBackgroundTestSnapshot(snapshot);
    if (backgroundLimitTest.state === "running") startBackgroundTestPolling();
  } catch (error) {
    if (requestSerial !== backgroundTestRequestSerial || !backgroundTestPageOpen()) return;
    setBackgroundTestError("无法读取后台计时：" + (error.message || "未知错误"));
    renderBackgroundLimitTest();
  } finally {
    backgroundLimitTestPollBusy = false;
  }
}

async function syncBackgroundTest() {
  const requestSerial = ++backgroundTestRequestSerial;
  try {
    const snapshot = await api("/api/diagnostics/runtime", { phase: "snapshot" });
    if (requestSerial !== backgroundTestRequestSerial || !backgroundTestPageOpen()) return;
    setBackgroundTestError("");
    applyBackgroundTestSnapshot(snapshot);
    if (backgroundLimitTest.state === "running") startBackgroundTestPolling();
  } catch (error) {
    if (requestSerial !== backgroundTestRequestSerial || !backgroundTestPageOpen()) return;
    setBackgroundTestError("无法读取后台计时：" + (error.message || "未知错误"));
    renderBackgroundLimitTest();
  }
}

async function startBackgroundLimitTest() {
  if (backgroundLimitTest.state === "running" || backgroundLimitTest.state === "starting" || backgroundLimitTest.state === "stopping") return;
  const requestSerial = ++backgroundTestRequestSerial;
  const previous = { ...backgroundLimitTest };
  stopBackgroundTestPolling();
  backgroundLimitTest = {
    ...previous,
    state: "starting",
    error: "",
  };
  renderBackgroundLimitTest();
  try {
    const snapshot = await api("/api/diagnostics/runtime", { phase: "start" });
    if (requestSerial !== backgroundTestRequestSerial) return;
    setBackgroundTestError("");
    applyBackgroundTestSnapshot(snapshot);
    if (backgroundLimitTest.state === "running") startBackgroundTestPolling();
  } catch (error) {
    if (requestSerial !== backgroundTestRequestSerial) return;
    backgroundLimitTest.state = previous.state;
    setBackgroundTestError("无法开始后台计时：" + (error.message || "未知错误"));
    renderBackgroundLimitTest();
  }
}

async function stopBackgroundLimitTest() {
  if (backgroundLimitTest.state !== "running") return;
  const requestSerial = ++backgroundTestRequestSerial;
  const previous = { ...backgroundLimitTest };
  stopBackgroundTestPolling();
  backgroundLimitTest.state = "stopping";
  setBackgroundTestError("");
  renderBackgroundLimitTest();
  try {
    const snapshot = await api("/api/diagnostics/runtime", { phase: "stop" });
    if (requestSerial !== backgroundTestRequestSerial) return;
    setBackgroundTestError("");
    applyBackgroundTestSnapshot(snapshot);
  } catch (error) {
    if (requestSerial !== backgroundTestRequestSerial) return;
    backgroundLimitTest.state = previous.state;
    setBackgroundTestError("无法停止后台计时：" + (error.message || "未知错误"));
    renderBackgroundLimitTest();
    startBackgroundTestPolling();
  }
}

function handleBackgroundTestVisibilityChange() {
  if (document.hidden) {
    stopBackgroundTestPolling();
    return;
  }
  if (backgroundTestPageOpen()) void syncBackgroundTest();
}

function enterBackgroundLimitTestPage() {
  renderBackgroundLimitTest();
  void syncBackgroundTest();
}

const EQUIP_FILTER_LS = "ark_equipment_filter_schemes_v2";
const EQUIP_FILTER_EXPORT_FORMAT = "ark-equipment-filter-scheme";
const EQUIP_FILTER_EXPORT_VERSION = 2;
const EQUIP_FILTER_SLOTS = Object.freeze([
  { id: "weapon", part: "Weapon", label: "武器", icon: "weapon.png" },
  { id: "helmet", part: "Helmet", label: "头盔", icon: "helmet.png" },
  { id: "armor", part: "Armor", label: "铠甲", icon: "armor.png" },
  { id: "necklace", part: "Necklace", label: "项链", icon: "necklace.png" },
  { id: "ring", part: "Ring", label: "戒指", icon: "ring.png" },
  { id: "boots", part: "Shoes", label: "鞋子", icon: "boots.png" },
]);
const EQUIP_FILTER_SETS = Object.freeze([
  { id: "Attack", label: "攻击", icon: "Attack" },
  { id: "Defense", label: "防御", icon: "Defense" },
  { id: "Critical", label: "暴击", icon: "Critical" },
  { id: "Health", label: "生命", icon: "Health" },
  { id: "Speed", label: "速度", icon: "Speed" },
  { id: "Hit", label: "命中", icon: "Hit" },
  { id: "Resist", label: "抗性", icon: "Resist" },
  { id: "Lifesteal", label: "吸血", icon: "Lifesteal" },
  { id: "Counter", label: "反击", icon: "Counter" },
  { id: "Destruction", label: "暴伤", icon: "Destruction" },
  { id: "Immunity", label: "免疫", icon: "Immunity" },
  { id: "Penetration", label: "贯穿", icon: "Penetration" },
  { id: "Revenge", label: "复仇", icon: "Revenge" },
  { id: "Injury", label: "创伤", icon: "Injury" },
  { id: "Pinch", label: "追击", icon: "Pinch" },
  { id: "Rage", label: "暴怒", icon: "Rage" },
  { id: "Torrent", label: "飞流", icon: "Riptide" },
]);
// 制作活动沿用客户端 sd_EquipmentSet 表序，名称和图标与背包共用。
const CUSTOMIZED_EQUIP_SETS = Object.freeze(
  ["Attack", "Defense", "Health", "Speed", "Critical", "Destruction", "Hit", "Resist",
    "Lifesteal", "Counter", "Pinch", "Immunity", "Rage", "Penetration", "Revenge", "Injury", "Torrent"]
    .map((id) => EQUIP_FILTER_SETS.find((set) => set.id === id)),
);
const EQUIP_FILTER_STATS = Object.freeze([
  { id: "AttackValue", label: "攻击力", unit: "", icon: "Attack.png" },
  { id: "AttackRate", label: "攻击力%", unit: "%", icon: "Attack.png" },
  { id: "DefenceValue", label: "防御力", unit: "", icon: "Defense.png" },
  { id: "DefenceRate", label: "防御力%", unit: "%", icon: "Defense.png" },
  { id: "HPValue", label: "生命值", unit: "", icon: "Health.png" },
  { id: "HPRate", label: "生命值%", unit: "%", icon: "Health.png" },
  { id: "SpeedValue", label: "速度", unit: "", icon: "Speed.png" },
  { id: "CriticalRate", label: "暴击率", unit: "%", icon: "Critical.png" },
  { id: "CriticalDamageRate", label: "暴击伤害", unit: "%", icon: "CriticalDamage.png" },
  { id: "EffectHitRate", label: "效果命中", unit: "%", icon: "EffectHit.png" },
  { id: "ResistanceRate", label: "效果抵抗", unit: "%", icon: "Resistance.png" },
]);

// 装备过滤器只处理 85 级传说装备。主属性取 +0 的确定值；副属性取
// 85 级传说装备的一次初始 roll 范围，速度忽略带 * 的极低概率上限 5。
const EQUIP_FILTER_MAIN_STATS_BY_SLOT = Object.freeze({
  weapon: ["AttackValue"],
  helmet: ["HPValue"],
  armor: ["DefenceValue"],
  necklace: ["AttackValue", "AttackRate", "DefenceValue", "DefenceRate", "HPValue", "HPRate", "CriticalRate", "CriticalDamageRate"],
  ring: ["AttackValue", "AttackRate", "DefenceValue", "DefenceRate", "HPValue", "HPRate", "EffectHitRate", "ResistanceRate"],
  boots: ["AttackValue", "AttackRate", "DefenceValue", "DefenceRate", "HPValue", "HPRate", "SpeedValue"],
});
const EQUIP_FILTER_SUB_STATS_BY_SLOT = Object.freeze({
  weapon: ["AttackRate", "HPValue", "HPRate", "SpeedValue", "CriticalRate", "CriticalDamageRate", "EffectHitRate", "ResistanceRate"],
  helmet: ["AttackValue", "AttackRate", "DefenceValue", "DefenceRate", "HPRate", "SpeedValue", "CriticalRate", "CriticalDamageRate", "EffectHitRate", "ResistanceRate"],
  armor: ["DefenceRate", "HPValue", "HPRate", "SpeedValue", "CriticalRate", "CriticalDamageRate", "EffectHitRate", "ResistanceRate"],
  necklace: EQUIP_FILTER_STATS.map((stat) => stat.id),
  ring: EQUIP_FILTER_STATS.map((stat) => stat.id),
  boots: EQUIP_FILTER_STATS.map((stat) => stat.id),
});
const EQUIP_FILTER_MAIN_VALUES = Object.freeze({
  AttackValue: 100,
  AttackRate: 12,
  DefenceValue: 60,
  DefenceRate: 12,
  HPValue: 540,
  HPRate: 12,
  SpeedValue: 8,
  CriticalRate: 11,
  CriticalDamageRate: 13,
  EffectHitRate: 12,
  ResistanceRate: 12,
});
const EQUIP_FILTER_SUB_RANGES = Object.freeze({
  AttackValue: { min: 33, max: 46 },
  AttackRate: { min: 4, max: 8 },
  DefenceValue: { min: 28, max: 35 },
  DefenceRate: { min: 4, max: 8 },
  HPValue: { min: 157, max: 202 },
  HPRate: { min: 4, max: 8 },
  SpeedValue: { min: 2, max: 4 },
  CriticalRate: { min: 3, max: 5 },
  CriticalDamageRate: { min: 4, max: 7 },
  EffectHitRate: { min: 4, max: 8 },
  ResistanceRate: { min: 4, max: 8 },
});
const EQUIP_FILTER_MAX_SUBS = 4;
const EQUIP_FILTER_MAX_SCORE = 55;
const EQUIP_FILTER_REFERENCE_SUB_SCORE = 9;
// 与 backend/tasks.py 的 AUX_FACTOR 保持一致。
const EQUIP_FILTER_AUX_FACTORS = Object.freeze({
  AttackValue: 0.17,
  AttackRate: 1.8,
  DefenceValue: 0.2,
  DefenceRate: 1.8,
  HPValue: 0.05,
  HPRate: 1.5,
  SpeedValue: 3.5,
  CriticalRate: 2.0,
  CriticalDamageRate: 1.8,
  EffectHitRate: 1.25,
  ResistanceRate: 1.25,
});

const EQUIP_FILTER_RULE_COLORS = Object.freeze([
  { hex: "#ff7fac", rgb: "255, 127, 172" },
  { hex: "#42c8d7", rgb: "66, 200, 215" },
  { hex: "#f1b44c", rgb: "241, 180, 76" },
  { hex: "#52cf87", rgb: "82, 207, 135" },
  { hex: "#a685ff", rgb: "166, 133, 255" },
  { hex: "#ff6f61", rgb: "255, 111, 97" },
  { hex: "#5e9cff", rgb: "94, 156, 255" },
  { hex: "#d5dbe8", rgb: "213, 219, 232" },
]);

const emptyEquipmentDetailRule = (slot, color = 0) => ({
  id: `detail-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
  color,
  main: ({ weapon: "AttackValue", helmet: "HPValue", armor: "DefenceValue" })[slot] || "",
  subs: [],
  minScore: 30,
  scoreEnabled: false,
  forceScore: 45,
  forceScoreEnabled: false,
  sets: [],
});

function defaultEquipmentFilterRule(
  id,
  color,
  main,
  subs,
  sets,
  { mixRequired = 0, minScore = 35, forceScore = 47, forceScoreEnabled = true } = {},
) {
  return {
    id: `example-${id}`,
    color,
    main,
    subs: subs.map(([stat, value, mode = "fixed"]) => ({ stat, value: String(value), mode })),
    mixRequired,
    minScore,
    scoreEnabled: true,
    forceScore,
    forceScoreEnabled,
    sets,
  };
}

// 首次使用时自带秘密商店与星源商店的装备筛选方案。
const defaultEquipmentFilterSchemes = () => ([
  {
    id: "plan-secret-shop",
    name: "秘密商店",
    slots: {
      weapon: [
        defaultEquipmentFilterRule(
          "secret-shop-weapon-1",
          0,
          "AttackValue",
          [
            ["AttackRate", 4, "mixed"],
            ["CriticalRate", 3, "mixed"],
            ["CriticalDamageRate", 4, "mixed"],
            ["SpeedValue", 2, "mixed"],
          ],
          ["Destruction", "Penetration", "Torrent", "Immunity", "Critical", "Rage", "Lifesteal", "Attack"],
          { mixRequired: 3, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-weapon-2",
          1,
          "AttackValue",
          [
            ["SpeedValue", 2],
            ["HPRate", 4],
            ["ResistanceRate", 4, "mixed"],
            ["HPValue", 157, "mixed"],
          ],
          ["Defense", "Health", "Injury", "Immunity"],
          { mixRequired: 1, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-weapon-3",
          2,
          "AttackValue",
          [
            ["ResistanceRate", 6],
            ["HPRate", 4, "mixed"],
            ["HPValue", 157, "mixed"],
            ["SpeedValue", 2, "mixed"],
          ],
          ["Resist"],
          { mixRequired: 2, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-weapon-4",
          3,
          "AttackValue",
          [
            ["SpeedValue", 4],
          ],
          ["Speed", "Hit", "Revenge"],
          { minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-weapon-5",
          4,
          "AttackValue",
          [
            ["AttackRate", 4, "mixed"],
            ["CriticalRate", 3, "mixed"],
            ["CriticalDamageRate", 4, "mixed"],
            ["HPRate", 4, "mixed"],
          ],
          ["Counter", "Pinch", "Lifesteal"],
          { mixRequired: 3, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-weapon-6",
          5,
          "AttackValue",
          [
            ["HPRate", 4],
            ["HPValue", 157, "mixed"],
            ["ResistanceRate", 4, "mixed"],
            ["EffectHitRate", 4, "mixed"],
          ],
          ["Counter"],
          { mixRequired: 2, minScore: 40 },
        ),
      ],
      helmet: [
        defaultEquipmentFilterRule(
          "secret-shop-helmet-1",
          0,
          "HPValue",
          [
            ["AttackRate", 4, "mixed"],
            ["CriticalRate", 3, "mixed"],
            ["CriticalDamageRate", 4, "mixed"],
            ["SpeedValue", 2, "mixed"],
          ],
          ["Destruction", "Critical", "Penetration", "Lifesteal", "Rage", "Torrent", "Immunity", "Attack"],
          { mixRequired: 3, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-helmet-2",
          1,
          "HPValue",
          [
            ["HPRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
            ["SpeedValue", 2, "mixed"],
            ["ResistanceRate", 4, "mixed"],
          ],
          ["Defense", "Health", "Immunity", "Injury"],
          { mixRequired: 3, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-helmet-3",
          2,
          "HPValue",
          [
            ["ResistanceRate", 6],
            ["HPRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
            ["SpeedValue", 2, "mixed"],
          ],
          ["Resist"],
          { mixRequired: 2, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-helmet-4",
          3,
          "HPValue",
          [
            ["SpeedValue", 4],
          ],
          ["Speed", "Hit", "Revenge"],
          { minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-helmet-5",
          4,
          "HPValue",
          [
            ["AttackRate", 4, "mixed"],
            ["CriticalRate", 3, "mixed"],
            ["CriticalDamageRate", 4, "mixed"],
            ["HPRate", 4, "mixed"],
          ],
          ["Counter", "Pinch", "Lifesteal"],
          { mixRequired: 3, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-helmet-6",
          5,
          "HPValue",
          [
            ["HPRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
            ["ResistanceRate", 4, "mixed"],
            ["DefenceValue", 28, "mixed"],
          ],
          ["Counter"],
          { mixRequired: 3, minScore: 40 },
        ),
      ],
      armor: [
        defaultEquipmentFilterRule(
          "secret-shop-armor-1",
          0,
          "DefenceValue",
          [
            ["SpeedValue", 2],
            ["CriticalRate", 3],
            ["CriticalDamageRate", 4],
          ],
          ["Attack", "Critical", "Lifesteal", "Destruction", "Immunity", "Penetration", "Rage", "Torrent"],
          { minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-armor-2",
          1,
          "DefenceValue",
          [
            ["SpeedValue", 2, "mixed"],
            ["HPRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
            ["ResistanceRate", 4, "mixed"],
          ],
          ["Defense", "Health", "Immunity", "Injury"],
          { mixRequired: 3, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-armor-3",
          2,
          "DefenceValue",
          [
            ["ResistanceRate", 6],
            ["HPRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
            ["SpeedValue", 2, "mixed"],
          ],
          ["Resist"],
          { mixRequired: 2, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-armor-4",
          3,
          "DefenceValue",
          [
            ["SpeedValue", 4],
          ],
          ["Speed", "Hit", "Revenge"],
          { minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-armor-5",
          4,
          "DefenceValue",
          [
            ["CriticalRate", 3, "mixed"],
            ["CriticalDamageRate", 4, "mixed"],
            ["HPRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
          ],
          ["Counter", "Pinch", "Lifesteal"],
          { mixRequired: 3, minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-armor-6",
          5,
          "DefenceValue",
          [
            ["HPRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
            ["ResistanceRate", 4, "mixed"],
            ["HPValue", 157, "mixed"],
          ],
          ["Counter"],
          { mixRequired: 3, minScore: 40 },
        ),
      ],
      necklace: [
        defaultEquipmentFilterRule(
          "secret-shop-necklace-1",
          0,
          "CriticalDamageRate",
          [
            ["SpeedValue", 2, "mixed"],
            ["AttackRate", 4, "mixed"],
            ["CriticalRate", 3, "mixed"],
            ["AttackValue", 33, "mixed"],
          ],
          ["Destruction", "Critical", "Penetration", "Torrent", "Rage", "Attack", "Lifesteal"],
          { mixRequired: 3 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-necklace-2",
          1,
          "CriticalDamageRate",
          [
            ["AttackRate", 4, "mixed"],
            ["CriticalRate", 3, "mixed"],
            ["DefenceRate", 4, "mixed"],
            ["HPRate", 4, "mixed"],
          ],
          ["Counter", "Lifesteal", "Destruction", "Pinch", "Immunity"],
          { mixRequired: 3 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-necklace-3",
          2,
          "HPRate",
          [
            ["DefenceRate", 4],
            ["SpeedValue", 2, "mixed"],
            ["DefenceValue", 28, "mixed"],
            ["HPValue", 157, "mixed"],
            ["ResistanceRate", 4, "mixed"],
          ],
          ["Defense", "Health", "Immunity", "Injury", "Counter"],
          { mixRequired: 2 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-necklace-4",
          3,
          "DefenceRate",
          [
            ["HPRate", 4],
            ["HPValue", 157, "mixed"],
            ["DefenceValue", 28, "mixed"],
            ["SpeedValue", 2, "mixed"],
            ["ResistanceRate", 4, "mixed"],
          ],
          ["Defense", "Health", "Immunity", "Injury", "Counter"],
          { mixRequired: 2 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-necklace-5",
          4,
          "",
          [
            ["SpeedValue", 4],
          ],
          ["Speed", "Hit", "Revenge"],
        ),
        defaultEquipmentFilterRule(
          "secret-shop-necklace-6",
          5,
          "HPRate",
          [
            ["ResistanceRate", 6],
            ["HPValue", 157, "mixed"],
            ["DefenceValue", 28, "mixed"],
            ["SpeedValue", 2, "mixed"],
            ["DefenceRate", 4, "mixed"],
          ],
          ["Resist"],
          { mixRequired: 2 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-necklace-7",
          6,
          "DefenceRate",
          [
            ["ResistanceRate", 6],
            ["HPValue", 157, "mixed"],
            ["DefenceValue", 28, "mixed"],
            ["SpeedValue", 2, "mixed"],
            ["HPRate", 4, "mixed"],
          ],
          ["Resist"],
          { mixRequired: 2 },
        ),
      ],
      ring: [
        defaultEquipmentFilterRule(
          "secret-shop-ring-1",
          0,
          "AttackRate",
          [
            ["CriticalRate", 3, "mixed"],
            ["CriticalDamageRate", 4, "mixed"],
            ["SpeedValue", 2, "mixed"],
            ["AttackValue", 33, "mixed"],
          ],
          ["Attack", "Critical", "Lifesteal", "Destruction", "Penetration", "Rage", "Torrent"],
          { mixRequired: 3 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-ring-2",
          1,
          "AttackRate",
          [
            ["CriticalRate", 3, "mixed"],
            ["CriticalDamageRate", 4, "mixed"],
            ["HPRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
          ],
          ["Critical", "Destruction", "Counter", "Pinch", "Immunity"],
          { mixRequired: 3 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-ring-3",
          2,
          "HPRate",
          [
            ["DefenceRate", 4],
            ["SpeedValue", 2, "mixed"],
            ["DefenceValue", 28, "mixed"],
            ["HPValue", 157, "mixed"],
            ["ResistanceRate", 4, "mixed"],
          ],
          ["Defense", "Health", "Counter", "Immunity", "Injury"],
          { mixRequired: 2 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-ring-4",
          3,
          "DefenceRate",
          [
            ["HPRate", 4],
            ["DefenceValue", 28, "mixed"],
            ["HPValue", 157, "mixed"],
            ["ResistanceRate", 4, "mixed"],
            ["SpeedValue", 2, "mixed"],
          ],
          ["Defense", "Health", "Counter", "Immunity", "Injury"],
          { mixRequired: 2 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-ring-5",
          4,
          "",
          [
            ["SpeedValue", 4],
          ],
          ["Speed", "Hit", "Revenge"],
        ),
        defaultEquipmentFilterRule(
          "secret-shop-ring-6",
          5,
          "ResistanceRate",
          [
            ["DefenceRate", 4, "mixed"],
            ["HPRate", 4, "mixed"],
            ["SpeedValue", 2, "mixed"],
            ["DefenceValue", 28, "mixed"],
            ["HPValue", 157, "mixed"],
          ],
          ["Resist"],
          { mixRequired: 3 },
        ),
      ],
      boots: [
        defaultEquipmentFilterRule(
          "secret-shop-boots-1",
          0,
          "SpeedValue",
          [
            ["AttackRate", 4, "mixed"],
            ["CriticalRate", 3, "mixed"],
            ["CriticalDamageRate", 4, "mixed"],
            ["AttackValue", 33, "mixed"],
          ],
          ["Attack", "Critical", "Lifesteal", "Destruction", "Penetration", "Rage", "Torrent", "Speed", "Revenge"],
          { mixRequired: 3 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-boots-2",
          1,
          "AttackRate",
          [
            ["CriticalRate", 3, "mixed"],
            ["CriticalDamageRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
            ["HPRate", 4, "mixed"],
          ],
          ["Critical", "Destruction", "Counter", "Pinch"],
          { mixRequired: 3 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-boots-3",
          2,
          "HPRate",
          [
            ["DefenceRate", 4],
            ["HPValue", 157, "mixed"],
            ["DefenceValue", 28, "mixed"],
            ["ResistanceRate", 4, "mixed"],
          ],
          ["Defense", "Health", "Immunity", "Injury"],
          { mixRequired: 2 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-boots-4",
          3,
          "DefenceRate",
          [
            ["HPRate", 4],
            ["HPValue", 157, "mixed"],
            ["DefenceValue", 28, "mixed"],
            ["ResistanceRate", 4, "mixed"],
          ],
          ["Defense", "Health", "Immunity"],
          { mixRequired: 2 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-boots-5",
          4,
          "SpeedValue",
          [
            ["HPRate", 4],
            ["DefenceRate", 4],
            ["ResistanceRate", 4, "mixed"],
            ["HPValue", 157, "mixed"],
            ["DefenceValue", 28, "mixed"],
          ],
          ["Defense", "Health", "Immunity", "Injury", "Speed", "Revenge"],
          { mixRequired: 1 },
        ),
        defaultEquipmentFilterRule(
          "secret-shop-boots-6",
          5,
          "SpeedValue",
          [
            ["EffectHitRate", 6],
          ],
          ["Hit"],
        ),
        defaultEquipmentFilterRule(
          "secret-shop-boots-7",
          6,
          "SpeedValue",
          [
            ["ResistanceRate", 6],
            ["HPRate", 4],
            ["DefenceRate", 4],
            ["HPValue", 157],
            ["DefenceValue", 28],
          ],
          ["Resist"],
        ),
        defaultEquipmentFilterRule(
          "secret-shop-boots-8",
          7,
          "HPRate",
          [
            ["ResistanceRate", 6],
            ["DefenceRate", 4, "mixed"],
            ["HPValue", 157, "mixed"],
            ["DefenceValue", 28, "mixed"],
          ],
          ["Resist"],
          { mixRequired: 2 },
        ),
      ],
    },
  },
  {
    id: "plan-star-source-shop",
    name: "星源商店",
    slots: {
      weapon: [
        defaultEquipmentFilterRule(
          "weapon-output",
          0,
          "AttackValue",
          [
            ["SpeedValue", 2],
            ["AttackRate", 4],
            ["CriticalRate", 3],
            ["CriticalDamageRate", 4],
          ],
          ["Destruction", "Torrent", "Penetration"],
          { minScore: 40 },
        ),
      ],
      helmet: [
        defaultEquipmentFilterRule(
          "helmet-output",
          0,
          "HPValue",
          [
            ["SpeedValue", 2],
            ["AttackRate", 4],
            ["CriticalRate", 3],
            ["CriticalDamageRate", 4],
          ],
          ["Destruction", "Torrent", "Penetration"],
          { minScore: 40 },
        ),
        defaultEquipmentFilterRule(
          "helmet-survival",
          1,
          "HPValue",
          [
            ["SpeedValue", 2],
            ["HPRate", 4],
            ["DefenceRate", 4],
            ["ResistanceRate", 4],
          ],
          ["Defense", "Health", "Immunity", "Resist"],
          { minScore: 40 },
        ),
      ],
      armor: [
        defaultEquipmentFilterRule(
          "armor-output",
          0,
          "DefenceValue",
          [
            ["SpeedValue", 2],
            ["CriticalRate", 3],
            ["CriticalDamageRate", 4],
          ],
          ["Destruction", "Penetration", "Torrent"],
          { minScore: 40 },
        ),
      ],
      necklace: [
        defaultEquipmentFilterRule(
          "necklace-output",
          0,
          "CriticalDamageRate",
          [
            ["SpeedValue", 2],
            ["AttackRate", 4],
            ["CriticalRate", 3],
          ],
          ["Destruction", "Penetration", "Torrent", "Critical", "Rage", "Immunity"],
        ),
        defaultEquipmentFilterRule(
          "necklace-hp",
          1,
          "HPRate",
          [
            ["DefenceRate", 4],
            ["SpeedValue", 2],
            ["ResistanceRate", 4],
          ],
          ["Defense", "Health", "Resist", "Injury", "Immunity"],
        ),
        defaultEquipmentFilterRule(
          "necklace-defense",
          2,
          "DefenceRate",
          [
            ["HPRate", 4],
            ["SpeedValue", 2],
            ["ResistanceRate", 4],
          ],
          ["Defense", "Health", "Resist", "Injury", "Immunity"],
        ),
        defaultEquipmentFilterRule(
          "necklace-counter",
          3,
          "HPRate",
          [
            ["DefenceRate", 4],
            ["HPValue", 157, "mixed"],
            ["DefenceValue", 28, "mixed"],
            ["ResistanceRate", 4, "mixed"],
          ],
          ["Counter", "Pinch"],
          { mixRequired: 2 },
        ),
        defaultEquipmentFilterRule(
          "necklace-bruiser",
          4,
          "CriticalDamageRate",
          [
            ["CriticalRate", 3],
            ["HPRate", 4],
            ["DefenceRate", 4],
          ],
          ["Counter", "Lifesteal"],
        ),
        defaultEquipmentFilterRule(
          "necklace-speed",
          5,
          "",
          [["SpeedValue", 4]],
          ["Speed"],
          { minScore: 45, forceScore: 45, forceScoreEnabled: false },
        ),
      ],
      ring: [
        defaultEquipmentFilterRule(
          "ring-output",
          0,
          "AttackRate",
          [
            ["CriticalRate", 3],
            ["CriticalDamageRate", 4],
            ["SpeedValue", 2],
          ],
          ["Destruction", "Penetration", "Torrent", "Critical", "Rage", "Immunity"],
        ),
        defaultEquipmentFilterRule(
          "ring-bruiser",
          1,
          "AttackRate",
          [
            ["CriticalRate", 3],
            ["CriticalDamageRate", 4],
            ["HPRate", 4, "mixed"],
            ["DefenceRate", 4, "mixed"],
          ],
          ["Counter", "Pinch", "Lifesteal"],
          { mixRequired: 1 },
        ),
        defaultEquipmentFilterRule(
          "ring-hp",
          2,
          "HPRate",
          [
            ["SpeedValue", 2],
            ["DefenceRate", 4],
            ["ResistanceRate", 4],
          ],
          ["Defense", "Health", "Immunity", "Injury"],
        ),
        defaultEquipmentFilterRule(
          "ring-resist",
          3,
          "ResistanceRate",
          [
            ["HPRate", 4],
            ["DefenceRate", 4],
            ["SpeedValue", 2],
          ],
          ["Resist"],
        ),
        defaultEquipmentFilterRule(
          "ring-speed",
          4,
          "",
          [["SpeedValue", 4]],
          ["Speed"],
          { minScore: 45, forceScoreEnabled: false },
        ),
      ],
      boots: [
        defaultEquipmentFilterRule(
          "boots-speed-output",
          0,
          "SpeedValue",
          [
            ["AttackRate", 4],
            ["CriticalRate", 3],
            ["CriticalDamageRate", 4],
          ],
          ["Destruction", "Penetration", "Torrent", "Lifesteal", "Rage", "Critical", "Immunity", "Speed"],
        ),
        defaultEquipmentFilterRule(
          "boots-attack-output",
          1,
          "AttackRate",
          [
            ["CriticalRate", 3],
            ["CriticalDamageRate", 4],
          ],
          ["Destruction", "Critical", "Lifesteal", "Counter", "Rage", "Pinch"],
        ),
        defaultEquipmentFilterRule(
          "boots-survival",
          2,
          "SpeedValue",
          [
            ["HPRate", 4],
            ["DefenceRate", 4],
            ["ResistanceRate", 4],
          ],
          ["Defense", "Health", "Resist", "Immunity"],
        ),
      ],
    },
  },
]);

function normalizeEquipmentDetailRule(rule, slot, index) {
  const validSetIds = new Set(EQUIP_FILTER_SETS.map((set) => set.id));
  const mainIds = EQUIP_FILTER_MAIN_STATS_BY_SLOT[slot] || [];
  const requestedMain = String(rule?.main || "");
  const main = mainIds.length === 1 ? mainIds[0] : (mainIds.includes(requestedMain) ? requestedMain : "");
  const validSubIds = new Set((EQUIP_FILTER_SUB_STATS_BY_SLOT[slot] || []).filter((id) => id !== main));
  const usedSubIds = new Set();
  const rawSubs = Array.isArray(rule?.subs) ? rule.subs : [];
  const normalizedSubs = rawSubs.flatMap((sub) => {
    const stat = String(sub?.stat || "");
    if (stat && (!validSubIds.has(stat) || usedSubIds.has(stat))) return [];
    if (stat) usedSubIds.add(stat);
    const range = EQUIP_FILTER_SUB_RANGES[stat];
    return [{
      stat,
      value: stat ? clampFilterValue(sub?.value, range.min, range.max, range.min) : "",
      mode: sub?.mode === "mixed" ? "mixed" : "fixed",
    }];
  }).slice(0, validSubIds.size);
  // Old rules always contained four rows. Drop an entirely blank legacy list,
  // while preserving intentional blank rows alongside configured attributes.
  const subs = normalizedSubs.some((sub) => sub.stat || sub.value) ? normalizedSubs : [];
  const minScore = !rule?.scoreEnabled && Number(rule?.minScore) === 0
    ? 30
    : clampFilterScore(rule?.minScore, 30);
  const forceScore = clampFilterScore(rule?.forceScore, 45);
  return {
    id: String(rule?.id || `detail-${Date.now()}-${index}`),
    color: Number.isFinite(Number(rule?.color)) ? Number(rule.color) % EQUIP_FILTER_RULE_COLORS.length : index % EQUIP_FILTER_RULE_COLORS.length,
    main,
    subs,
    mixRequired: Number.isFinite(Number(rule?.mixRequired)) ? Number(rule.mixRequired) : 0,
    minScore,
    scoreEnabled: rule?.scoreEnabled == null ? minScore > 0 : Boolean(rule.scoreEnabled),
    forceScore,
    forceScoreEnabled: Boolean(rule?.forceScoreEnabled),
    sets: Array.isArray(rule?.sets) ? [...new Set(rule.sets.filter((id) => validSetIds.has(id)))] : [],
  };
}

function normalizeEquipmentFilterScheme(scheme, schemeIndex = 0, preservedId = "") {
  const slots = {};
  EQUIP_FILTER_SLOTS.forEach((slot) => {
    const rules = Array.isArray(scheme?.slots?.[slot.id]) ? scheme.slots[slot.id] : [];
    if (rules.length) slots[slot.id] = rules.map((rule, index) => normalizeEquipmentDetailRule(rule, slot.id, index));
  });
  return {
    id: String(preservedId || scheme?.id || ("plan-" + Date.now() + "-" + schemeIndex)),
    name: String(scheme?.name || "未命名方案").slice(0, 32),
    slots,
  };
}

function loadEquipmentFilterSchemes() {
  try {
    const saved = JSON.parse(frontendStorageGet(EQUIP_FILTER_LS));
    if (Array.isArray(saved) && saved.length) {
      return saved.map((scheme, schemeIndex) => {
        const slots = {};
        EQUIP_FILTER_SLOTS.forEach((slot) => {
          const rules = Array.isArray(scheme?.slots?.[slot.id]) ? scheme.slots[slot.id] : [];
          if (rules.length) slots[slot.id] = rules.map((rule, index) => normalizeEquipmentDetailRule(rule, slot.id, index));
        });
        return {
          id: String(scheme.id || `plan-${Date.now()}-${schemeIndex}`),
          name: String(scheme.name || "未命名方案").slice(0, 32),
          slots,
        };
      });
    }
  } catch { /* 使用内置方案 */ }
  return defaultEquipmentFilterSchemes();
}

let EQUIP_FILTER_SCHEMES_DATA = loadEquipmentFilterSchemes();
let activeFilterSchemeId = EQUIP_FILTER_SCHEMES_DATA[0].id;
let activeFilterSlot = "weapon";
let activeDetailRuleId = EQUIP_FILTER_SCHEMES_DATA[0].slots.weapon?.[0]?.id || null;
let equipmentFilterSchemeOptionSignature = JSON.stringify(
  EQUIP_FILTER_SCHEMES_DATA.map((scheme) => [scheme.id, scheme.name]),
);

function reloadEquipmentFilterSchemesFromSettings() {
  const schemes = loadEquipmentFilterSchemes();
  if (!Array.isArray(schemes) || !schemes.length) return;
  EQUIP_FILTER_SCHEMES_DATA = schemes;
  activeFilterSchemeId = schemes[0].id;
  activeFilterSlot = "weapon";
  activeDetailRuleId = schemes[0].slots.weapon?.[0]?.id || null;
  equipmentFilterSchemeOptionSignature = JSON.stringify(
    schemes.map((scheme) => [scheme.id, scheme.name]),
  );
}

function saveEquipmentFilterSchemes() {
  frontendStorageSet(EQUIP_FILTER_LS, JSON.stringify(EQUIP_FILTER_SCHEMES_DATA));
  syncShopFreeSchemeSnapshot();
  const optionSignature = JSON.stringify(EQUIP_FILTER_SCHEMES_DATA.map((scheme) => [scheme.id, scheme.name]));
  if (optionSignature !== equipmentFilterSchemeOptionSignature) {
    equipmentFilterSchemeOptionSignature = optionSignature;
    refreshFilterSchemeDropdowns();
  } else {
    // 只修改细则不会重建下拉框，但可能改变当前制作目标是否有适用规则。
    document.querySelectorAll(".customized-equip-widget").forEach(root => syncCustomizedEquipControls(root));
  }
}

function syncShopFreeSchemeSnapshot() {
  const email = activeAccount;
  const a = ACCOUNTS[email];
  const cfg = a?.params?.shop_free;
  if (!a || !cfg?.equipmentEnabled) return;
  const schemeId = cfg.equipmentSchemeId || EQUIP_FILTER_SCHEMES_DATA[0]?.id;
  const scheme = EQUIP_FILTER_SCHEMES_DATA.find((item) => item.id === schemeId);
  if (!scheme) return;
  const serialized = JSON.stringify(scheme);
  if (cfg.equipmentSchemeId === scheme.id && JSON.stringify(cfg.equipmentScheme) === serialized) return;
  a.params = {
    ...a.params,
    shop_free: { ...cfg, equipmentSchemeId: scheme.id, equipmentScheme: JSON.parse(serialized) },
  };
  clearTimeout(a.shopFreeSchemeSyncTimer);
  a.shopFreeSchemeSyncTimer = setTimeout(() => {
    if (ACCOUNTS[email] === a) syncToggles(email);
  }, 350);
}

function filterEscape(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function filterRuleColorStyle(rule) {
  const color = EQUIP_FILTER_RULE_COLORS[rule?.color % EQUIP_FILTER_RULE_COLORS.length] || EQUIP_FILTER_RULE_COLORS[0];
  return `--rule-color:${color.hex};--rule-rgb:${color.rgb}`;
}

function activeFilterScheme() {
  return EQUIP_FILTER_SCHEMES_DATA.find((scheme) => scheme.id === activeFilterSchemeId) || EQUIP_FILTER_SCHEMES_DATA[0];
}

function activeSlotRules() {
  const scheme = activeFilterScheme();
  return scheme?.slots?.[activeFilterSlot] || [];
}

function syncActiveDetailRule() {
  const rules = activeSlotRules();
  if (!rules.some((rule) => rule.id === activeDetailRuleId)) activeDetailRuleId = rules[0]?.id || null;
}

function activeDetailRule() {
  syncActiveDetailRule();
  return activeSlotRules().find((rule) => rule.id === activeDetailRuleId) || null;
}

function configuredFilterRuleCount(scheme) {
  return EQUIP_FILTER_SLOTS.reduce((count, slot) => count + (scheme?.slots?.[slot.id]?.length || 0), 0);
}

function filterStat(id) { return EQUIP_FILTER_STATS.find((stat) => stat.id === id); }

function filterStatsByIds(ids) {
  const allowed = new Set(ids);
  return EQUIP_FILTER_STATS.filter((stat) => allowed.has(stat.id));
}

function filterMainStatsForSlot(slot) {
  return filterStatsByIds(EQUIP_FILTER_MAIN_STATS_BY_SLOT[slot] || []);
}

function filterSubStatIdsForRule(rule, slot = activeFilterSlot) {
  return (EQUIP_FILTER_SUB_STATS_BY_SLOT[slot] || []).filter((id) => id !== rule?.main);
}

function filterSubStatsForRow(rule, rowIndex) {
  const selectedElsewhere = new Set((rule?.subs || [])
    .filter((_, index) => index !== rowIndex)
    .map((sub) => sub.stat)
    .filter(Boolean));
  return filterStatsByIds(filterSubStatIdsForRule(rule).filter((id) => !selectedElsewhere.has(id)));
}

function filterStatRange(statId) {
  return EQUIP_FILTER_SUB_RANGES[statId] || null;
}

function clampFilterValue(value, min, max, fallback = "") {
  if (value === "" || value == null) return String(fallback);
  const number = Number(value);
  if (!Number.isFinite(number)) return String(fallback);
  return String(Math.max(min, Math.min(max, Math.round(number))));
}

function clampFilterScore(value, fallback = 30) {
  if (value === "" || value == null) return fallback;
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.max(0, Math.min(EQUIP_FILTER_MAX_SCORE, Math.round(number)));
}

function fixedSubRules(rule) {
  return (rule?.subs || []).filter((sub) => sub.stat && sub.mode !== "mixed");
}

function mixedSubRules(rule) {
  return (rule?.subs || []).filter((sub) => sub.stat && sub.mode === "mixed");
}

function maxMixedRequired(rule) {
  const mixedCount = mixedSubRules(rule).length;
  const remainingSlots = Math.max(0, EQUIP_FILTER_MAX_SUBS - fixedSubRules(rule).length);
  return Math.max(0, Math.min(mixedCount - 1, remainingSlots));
}

function syncMixedRule(rule) {
  const count = mixedSubRules(rule).length;
  const max = maxMixedRequired(rule);
  if (count < 2 || max < 1) {
    rule.mixRequired = 0;
    return;
  }
  const current = Number(rule.mixRequired);
  rule.mixRequired = Number.isFinite(current) && current >= 1 && current <= max ? Math.round(current) : max;
}

function scoreSubValue(sub) {
  const factor = EQUIP_FILTER_AUX_FACTORS[sub?.stat];
  const value = Number(sub?.value);
  return Number.isFinite(factor) && Number.isFinite(value) ? value * factor : 0;
}

function roundAuxScore(total) {
  return Math.ceil(total - 0.5);
}

function combinationSums(values, count, start = 0, total = 0, output = []) {
  if (count === 0) {
    output.push(total);
    return output;
  }
  for (let index = start; index <= values.length - count; index++) {
    combinationSums(values, count - 1, index + 1, total + values[index], output);
  }
  return output;
}

function mixedRequiredForScore(rule) {
  const mixedCount = mixedSubRules(rule).length;
  const remainingSlots = Math.max(0, EQUIP_FILTER_MAX_SUBS - fixedSubRules(rule).length);
  if (!mixedCount || !remainingSlots) return 0;
  if (mixedCount === 1) return 1;
  syncMixedRule(rule);
  return rule.mixRequired;
}

function subScorePreview(rule) {
  const fixed = fixedSubRules(rule);
  const mixed = mixedSubRules(rule);
  if (!fixed.length && !mixed.length) return null;
  const fixedTotal = fixed.reduce((total, sub) => total + scoreSubValue(sub), 0);
  const required = mixedRequiredForScore(rule);
  const referenceCount = Math.max(0, EQUIP_FILTER_MAX_SUBS - fixed.length - required);
  const referenceTotal = referenceCount * EQUIP_FILTER_REFERENCE_SUB_SCORE;
  const mixedTotals = required ? combinationSums(mixed.map(scoreSubValue), required) : [0];
  const scores = mixedTotals.map((total) => roundAuxScore(fixedTotal + total + referenceTotal));
  return { min: Math.min(...scores), max: Math.max(...scores), referenceCount };
}

function subScorePreviewText(rule) {
  const score = subScorePreview(rule);
  if (!score) return "—";
  return score.min === score.max ? String(score.min) : `${score.min}–${score.max}`;
}

function subScorePreviewNote(rule) {
  const score = subScorePreview(rule);
  if (!score?.referenceCount) return "";
  const count = score.referenceCount;
  return `（含 ${count} 条任意属性，参考叠加 ${count * EQUIP_FILTER_REFERENCE_SUB_SCORE} 分）`;
}

function updateSubScorePreview(rule) {
  const output = $("subScorePreviewValue");
  if (output) output.textContent = subScorePreviewText(rule);
  const note = $("subScorePreviewNote");
  if (note) note.textContent = subScorePreviewNote(rule);
}

function filterNumberText(value) {
  const labels = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十"];
  return labels[value] || String(value);
}

function mixedPoolOptionsHTML(rule) {
  const count = mixedSubRules(rule).length;
  syncMixedRule(rule);
  const max = maxMixedRequired(rule);
  if (count < 2 || max < 1) return "";
  const options = Array.from({ length: max }, (_, index) => max - index);
  return `<div class="mixed-pool-options" role="radiogroup" aria-label="混合属性命中数量">
    ${options.map((required) => `<label class="mix-option">
      <input type="radio" name="mix-required-${filterEscape(rule.id)}" value="${required}" data-mix-required ${rule.mixRequired === required ? "checked" : ""}>
      <span class="radio-box" aria-hidden="true"></span><span>混合池中${filterNumberText(count)}选${filterNumberText(required)}</span>
    </label>`).join("")}
  </div>`;
}

function addSubRuleButtonHTML(rule) {
  const disabled = rule.subs.length >= filterSubStatIdsForRule(rule).length;
  return `<div class="sub-rule-add-row">
    <div class="sub-score-preview" title="按当前最低值计算"><span>副属性分预览</span><strong id="subScorePreviewValue">${subScorePreviewText(rule)}</strong><small id="subScorePreviewNote">${subScorePreviewNote(rule)}</small></div>
    <button type="button" class="sub-rule-add" data-add-sub-rule title="添加副属性" aria-label="添加副属性"${disabled ? " disabled" : ""}>+</button>
  </div>`;
}

function filterStatIconHTML(stat) {
  return stat ? `<img class="dd-stat-icon" src="/assets/stats/${stat.icon}" alt="">` : "";
}

function filterStatValueHTML(statId, value) {
  const stat = filterStat(statId);
  if (!stat || value === "" || value == null) return `<span class="stat-value-number">—</span>`;
  return `<span class="stat-value-number">${filterEscape(value)}</span><span class="stat-value-unit${stat.unit ? "" : " empty"}">${stat.unit || ""}</span>`;
}

function filterStatDropdownHTML(cls, selected, placeholder, extraAttrs = "", availableStats = EQUIP_FILTER_STATS) {
  const stat = filterStat(selected);
  const options = [{ id: "", label: placeholder }, ...availableStats];
  const opts = options.map((item) => `<div class="dd-opt${item.id === selected ? " sel" : ""}" data-val="${filterEscape(item.id)}" role="option" aria-selected="${item.id === selected}">${filterStatIconHTML(item.id ? item : null)}<span>${filterEscape(item.label)}</span></div>`).join("");
  return `<div class="dropdown filter-stat-dropdown ${cls}" data-val="${filterEscape(selected || "")}"${extraAttrs}>
    <button type="button" class="dd-btn" aria-haspopup="listbox" aria-expanded="false">
      <span class="dd-cur">${filterStatIconHTML(stat)}<span class="dd-label">${filterEscape(stat?.label || placeholder)}</span></span>
      <span class="dd-caret">▾</span>
    </button>
    <div class="dd-menu hidden" role="listbox">${opts}</div>
  </div>`;
}

function renderFilterSchemeList() {
  closeSchemeTransferMenu();
  const list = $("schemeList");
  if (!list) return;
  list.innerHTML = EQUIP_FILTER_SCHEMES_DATA.map((scheme) => {
    const count = configuredFilterRuleCount(scheme);
    const active = scheme.id === activeFilterSchemeId;
    return `<div class="scheme-item${active ? " active" : ""}" data-scheme-id="${filterEscape(scheme.id)}">
      <button class="scheme-select" type="button">
        <span class="scheme-mark"></span>
        <span class="scheme-copy"><strong>${filterEscape(scheme.name)}</strong><small>${count} 条细则</small></span>
      </button>
      <div class="scheme-actions">
        <button type="button" data-scheme-action="rename" title="重命名" aria-label="重命名"><svg class="scheme-action-icon" aria-hidden="true"><use href="#ui-square-pen"></use></svg></button>
        <button type="button" data-scheme-action="import" title="导入方案" aria-label="导入方案" aria-haspopup="menu" aria-controls="schemeTransferMenu" aria-expanded="false"><svg class="scheme-action-icon" aria-hidden="true"><use href="#ui-upload"></use></svg></button>
        <button type="button" data-scheme-action="export" title="导出方案" aria-label="导出方案" aria-haspopup="menu" aria-controls="schemeTransferMenu" aria-expanded="false"><svg class="scheme-action-icon" aria-hidden="true"><use href="#ui-download"></use></svg></button>
        <button type="button" data-scheme-action="delete" title="删除" aria-label="删除"${EQUIP_FILTER_SCHEMES_DATA.length === 1 ? " disabled" : ""}><svg class="scheme-action-icon" aria-hidden="true"><use href="#ui-trash-2"></use></svg></button>
      </div>
    </div>`;
  }).join("");
  $("schemeCount").textContent = `${EQUIP_FILTER_SCHEMES_DATA.length} 个方案`;
  $("activeSchemeName").textContent = activeFilterScheme()?.name || "—";
}

function renderFilterSlots() {
  const scheme = activeFilterScheme();
  const configuredSlots = new Set(EQUIP_FILTER_SLOTS.filter((slot) => scheme?.slots?.[slot.id]?.length).map((slot) => slot.id));
  $("equipSlotTabs").innerHTML = EQUIP_FILTER_SLOTS.map((slot) => {
    const rules = scheme?.slots?.[slot.id] || [];
    const lights = rules.map((rule, index) => `<i style="${filterRuleColorStyle(rule)}" title="细分规则 ${index + 1}"></i>`).join("");
    return `<button class="slot-tab${slot.id === activeFilterSlot ? " active" : ""}${configuredSlots.has(slot.id) ? " configured" : ""}"
      type="button" data-slot="${slot.id}"><span class="slot-glyph" style="--slot-icon:url('/assets/slots/${slot.icon}')" aria-hidden="true"></span><b>${slot.label}</b><span class="slot-rule-lights">${lights}</span></button>`;
  }).join("");
}

function renderDetailRuleTabs() {
  const rules = activeSlotRules();
  syncActiveDetailRule();
  $("detailRuleCircles").innerHTML = rules.map((rule, index) =>
    `<button class="detail-rule-circle${rule.id === activeDetailRuleId ? " active" : ""}" type="button"
      data-detail-rule="${filterEscape(rule.id)}" style="${filterRuleColorStyle(rule)}" title="细分规则 ${index + 1}">${index + 1}</button>`
  ).join("");
  const index = rules.findIndex((rule) => rule.id === activeDetailRuleId);
  $("detailRuleDuplicate").classList.toggle("hidden", index < 0);
  $("detailRuleDelete").classList.toggle("hidden", index < 0);
}

function updateApplySetButton(rule) {
  const sets = rule?.sets || [];
  $("applySetButton").classList.toggle("has-selection", sets.length > 0);
  $("applySelectedSets").innerHTML = sets.map((setId) => {
    const set = EQUIP_FILTER_SETS.find((item) => item.id === setId);
    return set ? `<img src="/assets/sets/${set.icon}.png" alt="${set.label}" title="${set.label}">` : "";
  }).join("");
}

function renderApplySetGrid(rule) {
  $("applySetGrid").innerHTML = EQUIP_FILTER_SETS.map((set) => {
    const selected = rule?.sets?.includes(set.id);
    return `<button class="apply-set-option${selected ? " selected" : ""}" type="button" data-apply-set="${set.id}">
      <img src="/assets/sets/${set.icon}.png" alt="${set.label}" title="${set.label}"></button>`;
  }).join("");
}

function renderDetailRuleEditor() {
  const rule = activeDetailRule();
  $("detailRuleApplyRow").classList.toggle("hidden", !rule);
  $("detailRuleEmpty").classList.toggle("hidden", !!rule);
  $("detailRuleEditor").classList.toggle("hidden", !rule);
  setApplyPopoverOpen(false);
  if (!rule) return;
  syncMixedRule(rule);
  const targetScore = $("targetSubScore");
  const targetScoreEnabled = $("targetScoreEnabled");
  const targetForceScore = $("targetForceSubScore");
  const targetForceScoreEnabled = $("targetForceScoreEnabled");
  targetScore.value = clampFilterScore(rule.minScore);
  targetScore.disabled = !rule.scoreEnabled;
  targetScoreEnabled.checked = Boolean(rule.scoreEnabled);
  targetScore.closest(".target-score-row").classList.toggle("enabled", Boolean(rule.scoreEnabled));
  targetForceScore.value = clampFilterScore(rule.forceScore, 45);
  targetForceScore.disabled = !rule.forceScoreEnabled;
  targetForceScoreEnabled.checked = Boolean(rule.forceScoreEnabled);
  targetForceScore.closest(".target-score-row").classList.toggle("enabled", Boolean(rule.forceScoreEnabled));
  const mainStats = filterMainStatsForSlot(activeFilterSlot);
  const mainStat = filterStat(rule.main);
  const fixedMain = mainStats.length === 1;
  const mainControl = $("mainStatControl");
  mainControl.classList.toggle("is-fixed", fixedMain);
  mainControl.title = fixedMain ? "85级 +0 固定主属性" : "";
  mainControl.innerHTML = fixedMain
    ? `<div class="main-stat-fixed">${filterStatIconHTML(mainStat)}<span>${filterEscape(mainStat?.label || "—")}</span></div>`
    : filterStatDropdownHTML("main-stat-dropdown", rule.main, "选择主属性", " id=\"mainStatSelect\"", mainStats);
  const mainValue = $("mainStatValue");
  mainValue.innerHTML = filterStatValueHTML(rule.main, EQUIP_FILTER_MAIN_VALUES[rule.main]);
  mainValue.classList.toggle("empty", !mainStat);
  mainValue.title = mainStat ? "85级 +0 主属性值" : "";
  $("subRuleList").innerHTML = rule.subs.map((sub, index) => {
    const stat = filterStat(sub.stat);
    const range = filterStatRange(sub.stat) || { min: 0, max: 0 };
    const value = stat ? clampFilterValue(sub.value, range.min, range.max, range.min) : "";
    return `<div class="sub-rule-row" data-index="${index}">
      <div class="stat-control">
        ${filterStatDropdownHTML("sub-stat-dropdown", sub.stat, "选择副属性", " data-sub-stat", filterSubStatsForRow(rule, index))}
      </div>
      <div class="range-control">
        <input class="sub-value-range" type="range" min="${range.min}" max="${range.max}" step="1" value="${value || range.min}" data-sub-range aria-label="${filterEscape(stat?.label || "副属性")}最低值"${stat ? "" : " disabled"}>
        <label class="range-number"><span class="range-number-content"><input class="sub-value-number" type="number" min="${range.min}" max="${range.max}" step="1" value="${filterEscape(value)}" data-sub-value aria-label="${filterEscape(stat?.label || "副属性")}最低值"${stat ? "" : " disabled"}><b>${stat?.unit || ""}</b></span></label>
      </div>
      <div class="sub-mode" role="group" aria-label="属性匹配方式">
        <button type="button" class="mode-option${sub.mode !== "mixed" ? " active" : ""}" data-sub-mode="fixed">固定</button>
        <button type="button" class="mode-option${sub.mode === "mixed" ? " active" : ""}" data-sub-mode="mixed">混合</button>
      </div>
      <button type="button" class="sub-rule-remove" data-remove-sub-rule title="删除这条副属性" aria-label="删除这条副属性">−</button>
    </div>`;
  }).join("") + addSubRuleButtonHTML(rule) + mixedPoolOptionsHTML(rule);
  if (!fixedMain) {
    bindDropdown($("mainStatSelect"), (value) => {
      const current = activeDetailRule();
      if (!current) return;
      current.main = value;
      const allowed = new Set(filterSubStatIdsForRule(current));
      current.subs = current.subs.filter((sub) => !sub.stat || allowed.has(sub.stat));
      syncMixedRule(current);
      markEquipmentFilterChanged();
    });
  }
  $("subRuleList").querySelectorAll("[data-sub-stat]").forEach((root) => {
    bindDropdown(root, (value) => {
      const index = Number(root.closest(".sub-rule-row")?.dataset.index);
      const current = activeDetailRule();
      if (!current || !current.subs[index]) return;
      current.subs[index].stat = value;
      const range = filterStatRange(value);
      current.subs[index].value = range ? String(range.min) : "";
      markEquipmentFilterChanged();
    });
  });
  updateApplySetButton(rule);
  renderApplySetGrid(rule);
}

function renderFilterCoverage() {
  const rules = activeSlotRules();
  let covered = 0;
  $("coverageGrid").innerHTML = EQUIP_FILTER_SETS.map((set) => {
    const matches = rules.map((rule, index) => ({ rule, index })).filter(({ rule }) => rule.sets.includes(set.id));
    if (matches.length) covered++;
    const lights = matches.map(({ rule, index }) =>
      `<i style="${filterRuleColorStyle(rule)}" title="细分规则 ${index + 1}"></i>`
    ).join("");
    return `<div class="coverage-item${matches.length ? " covered" : ""}" data-coverage-set="${set.id}">
      <img src="/assets/sets/${set.icon}.png" alt="${set.label}" title="${set.label}"><div class="coverage-lights">${lights}</div></div>`;
  }).join("");
  $("coverageCount").textContent = `${covered} / ${EQUIP_FILTER_SETS.length}`;
}

function renderEquipmentFilterWorkspace() {
  syncActiveDetailRule();
  renderFilterSchemeList();
  renderFilterSlots();
  renderDetailRuleTabs();
  renderDetailRuleEditor();
  renderFilterCoverage();
}

function markEquipmentFilterChanged() {
  saveEquipmentFilterSchemes();
  renderEquipmentFilterWorkspace();
}

function addEquipmentFilterScheme() {
  const number = EQUIP_FILTER_SCHEMES_DATA.length + 1;
  const scheme = { id: `plan-${Date.now()}`, name: `新方案 ${number}`, slots: {} };
  EQUIP_FILTER_SCHEMES_DATA.push(scheme);
  activeFilterSchemeId = scheme.id;
  activeDetailRuleId = null;
  saveEquipmentFilterSchemes();
  renderEquipmentFilterWorkspace();
  openEquipmentFilterRename(scheme.id);
}

let schemeRenameTargetId = null;
let schemeRenameReturnFocus = null;

function setSchemeRenameError(message = "") {
  const output = $("schemeRenameError");
  if (output) output.textContent = message;
}

function openEquipmentFilterRename(schemeId, returnFocus) {
  const scheme = EQUIP_FILTER_SCHEMES_DATA.find((item) => item.id === schemeId);
  const modal = $("schemeRenameModal");
  const input = $("schemeRenameInput");
  if (!scheme || !modal || !input) return;
  schemeRenameTargetId = schemeId;
  schemeRenameReturnFocus = returnFocus || null;
  input.value = scheme.name;
  setSchemeRenameError();
  modal.classList.remove("hidden");
  document.body.classList.add("scheme-rename-open");
  input.focus();
  try { input.setSelectionRange(input.value.length, input.value.length); } catch { /* unsupported input selection */ }
}

function closeEquipmentFilterRename() {
  const modal = $("schemeRenameModal");
  if (!modal || modal.classList.contains("hidden")) return;
  modal.classList.add("hidden");
  document.body.classList.remove("scheme-rename-open");
  schemeRenameTargetId = null;
  const returnFocus = schemeRenameReturnFocus;
  schemeRenameReturnFocus = null;
  returnFocus?.focus?.();
}

function saveEquipmentFilterRename() {
  const scheme = EQUIP_FILTER_SCHEMES_DATA.find((item) => item.id === schemeRenameTargetId);
  const input = $("schemeRenameInput");
  if (!scheme || !input) return;
  const value = input.value.trim();
  if (!value) {
    setSchemeRenameError("方案名称不能为空");
    input.focus();
    return;
  }
  scheme.name = value;
  saveEquipmentFilterSchemes();
  closeEquipmentFilterRename();
  renderEquipmentFilterWorkspace();
}

function equipmentFilterExportPayload(scheme) {
  return {
    format: EQUIP_FILTER_EXPORT_FORMAT,
    version: EQUIP_FILTER_EXPORT_VERSION,
    scheme,
  };
}

function showSchemeActionFeedback(button, ok, label) {
  if (!button) return;
  clearTimeout(button._feedbackTimer);
  const icon = button.querySelector(".scheme-action-icon");
  const use = icon?.querySelector("use");
  const originalIconHref = button.dataset.originalIconHref || use?.getAttribute("href") || "";
  button.dataset.originalIconHref = originalIconHref;
  button.dataset.originalTitle ||= button.title;
  button.classList.remove("action-success", "action-error");
  void button.offsetWidth;
  button.classList.add(ok ? "action-success" : "action-error");
  button.title = label;
  use?.setAttribute("href", ok ? "#ui-check" : "#ui-triangle-alert");
  button._feedbackTimer = setTimeout(() => {
    if (!button.isConnected) return;
    button.classList.remove("action-success", "action-error");
    button.title = button.dataset.originalTitle;
    if (originalIconHref) use?.setAttribute("href", originalIconHref);
  }, 1300);
}

let schemeTransferMenuState = null;
let schemeClipboardImportSession = null;

function closeSchemeTransferMenu(restoreFocus = false) {
  const previous = schemeTransferMenuState;
  schemeTransferMenuState = null;
  $("schemeTransferMenu")?.classList.add("hidden");
  previous?.anchor.setAttribute("aria-expanded", "false");
  previous?.anchor.closest(".scheme-item")?.classList.remove("scheme-menu-open");
  if (restoreFocus && previous?.anchor.isConnected) previous.anchor.focus();
}

function closeSchemeTransferMenuIfMoved() {
  const state = schemeTransferMenuState;
  if (!state) return;
  const rect = state.anchor.getBoundingClientRect();
  if (window.innerWidth !== state.viewportWidth || window.innerHeight !== state.viewportHeight
      || ["left", "top", "right", "bottom"].some((key) => Math.abs(rect[key] - state.anchorRect[key]) > .5)) {
    closeSchemeTransferMenu();
  }
}

function openSchemeTransferMenu(schemeId, action, anchor) {
  if (schemeTransferMenuState?.anchor === anchor) { closeSchemeTransferMenu(true); return; }
  closeSchemeTransferMenu();
  const scheme = EQUIP_FILTER_SCHEMES_DATA.find((item) => item.id === schemeId);
  const menu = $("schemeTransferMenu");
  if (!scheme || !menu || !anchor) return;
  const rect = anchor.getBoundingClientRect();
  schemeTransferMenuState = { schemeId, action, anchor, anchorRect: rect,
    viewportWidth: window.innerWidth, viewportHeight: window.innerHeight };
  const importing = action === "import";
  $("schemeTransferContext").textContent = `${importing ? "导入" : "导出"} · ${scheme.name}`;
  menu.setAttribute("aria-label", importing ? "导入方式" : "导出方式");
  const clipboard = menu.querySelector('[data-scheme-transfer="clipboard"]');
  const file = menu.querySelector('[data-scheme-transfer="file"]');
  clipboard.querySelector("span").textContent = importing ? "从剪贴板导入" : "复制到剪贴板";
  clipboard.querySelector("use").setAttribute("href", importing ? "#ui-clipboard" : "#ui-copy");
  file.querySelector("span").textContent = importing ? "从文件导入" : "导出为文件";
  file.querySelector("use").setAttribute("href", importing ? "#ui-folder-open" : "#ui-download");
  menu.classList.remove("hidden");
  anchor.setAttribute("aria-expanded", "true");
  anchor.closest(".scheme-item")?.classList.add("scheme-menu-open");
  const gap = 8;
  menu.style.left = `${Math.max(gap, Math.min(rect.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - gap))}px`;
  const top = rect.bottom + 6 + menu.offsetHeight <= window.innerHeight - gap
    ? rect.bottom + 6 : rect.top - menu.offsetHeight - 6;
  menu.style.top = `${Math.max(gap, Math.min(top, window.innerHeight - menu.offsetHeight - gap))}px`;
  clipboard.focus({ preventScroll: true });
}

async function writeEquipmentFilterClipboard(text) {
  if (runtimePlatform === "android" && window.LucimaFiles?.writeClipboardText) {
    const raw = window.LucimaFiles.writeClipboardText(text);
    const result = typeof raw === "string" ? JSON.parse(raw) : raw;
    if (!result?.ok) throw new Error(result?.detail || "复制方案失败");
    return;
  }
  try {
    if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); return; }
  } catch { /* Older WebViews can still support copying the selected text. */ }
  const previous = document.activeElement;
  const input = document.createElement("textarea");
  input.value = text;
  input.readOnly = true;
  input.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
  document.body.append(input);
  try {
    input.focus({ preventScroll: true });
    input.select();
    input.setSelectionRange(0, input.value.length);
    if (!document.execCommand("copy")) throw new Error("无法复制方案，请使用文件导出");
  } finally {
    input.remove();
    if (previous?.isConnected) previous.focus({ preventScroll: true });
  }
}

async function readEquipmentFilterClipboard() {
  if (runtimePlatform === "android" && window.LucimaFiles?.readClipboardText) {
    const raw = window.LucimaFiles.readClipboardText();
    const result = typeof raw === "string" ? JSON.parse(raw) : raw;
    if (!result?.ok) throw new Error(result?.detail || "无法读取剪贴板");
    return String(result.text || "");
  }
  if (!navigator.clipboard?.readText) throw new Error("请在输入框中手动粘贴方案内容");
  return navigator.clipboard.readText();
}

function closeEquipmentFilterClipboardImport() {
  const previous = schemeClipboardImportSession;
  schemeClipboardImportSession = null;
  $("schemeClipboardModal")?.classList.add("hidden");
  document.body.classList.remove("scheme-clipboard-open");
  if (previous?.returnFocus?.isConnected) previous.returnFocus.focus();
  else if (previous) {
    const item = [...document.querySelectorAll(".scheme-item")].find((entry) => entry.dataset.schemeId === previous.schemeId);
    item?.querySelector('[data-scheme-action="import"]')?.focus();
  }
}

async function pasteEquipmentFilterClipboard(quiet = false) {
  const session = schemeClipboardImportSession;
  const input = $("schemeClipboardInput");
  if (!session || !input || session.reading) return;
  const revision = session.inputRevision;
  session.reading = true;
  $("schemeClipboardPaste").disabled = true;
  try {
    let text;
    try { text = await readEquipmentFilterClipboard(); }
    catch { throw new Error("无法读取剪贴板，请在输入框中手动粘贴方案内容"); }
    if (schemeClipboardImportSession !== session || session.inputRevision !== revision) return;
    if (!text.trim()) throw new Error("剪贴板中没有方案文本");
    if (new TextEncoder().encode(text).length > 1024 * 1024) throw new Error("方案内容超过 1 MB，无法导入");
    input.value = text;
    $("schemeClipboardError").textContent = "";
  } catch (error) {
    if (schemeClipboardImportSession === session && session.inputRevision === revision && !quiet) {
      $("schemeClipboardError").textContent = error.message || "无法读取剪贴板，请手动粘贴方案内容";
    }
  } finally {
    session.reading = false;
    if (schemeClipboardImportSession === session) $("schemeClipboardPaste").disabled = false;
  }
}

function openEquipmentFilterClipboardImport(schemeId, returnFocus) {
  const scheme = EQUIP_FILTER_SCHEMES_DATA.find((item) => item.id === schemeId);
  if (!scheme) return;
  schemeClipboardImportSession = { schemeId, returnFocus, reading: false, inputRevision: 0 };
  $("schemeClipboardInput").value = "";
  $("schemeClipboardError").textContent = "";
  $("schemeClipboardPaste").disabled = false;
  $("schemeClipboardHint").textContent = `导入后将替换“${scheme.name}”的名称和筛选规则。`;
  $("schemeClipboardModal").classList.remove("hidden");
  document.body.classList.add("scheme-clipboard-open");
  $("schemeClipboardInput").focus();
  void pasteEquipmentFilterClipboard(true);
}

function confirmEquipmentFilterClipboardImport() {
  const session = schemeClipboardImportSession;
  if (!session) return;
  try {
    importEquipmentFilterScheme($("schemeClipboardInput").value, "剪贴板", session.schemeId);
    closeEquipmentFilterClipboardImport();
  } catch (error) {
    $("schemeClipboardError").textContent = error.message || "导入失败，请检查方案内容";
  }
}

async function exportEquipmentFilterScheme(schemeId, button, method = "file") {
  const scheme = EQUIP_FILTER_SCHEMES_DATA.find((item) => item.id === schemeId);
  if (!scheme) return;
  try {
    const exportData = equipmentFilterExportPayload(scheme);
    const contents = JSON.stringify(exportData, null, 2) + "\n";
    if (method === "clipboard") {
      if (new TextEncoder().encode(contents).length > 1024 * 1024) throw new Error("方案内容超过 1 MB，无法复制");
      await writeEquipmentFilterClipboard(contents);
      showSchemeActionFeedback(button, true, "已复制");
      showMessageToast(`方案“${scheme.name}”已复制到剪贴板`, "ok");
      return;
    }
    let result;
    if (runtimePlatform === "android" && window.LucimaFiles?.saveEquipmentFilterScheme) {
      const filename = `LucimaTools-equipment-filter-${scheme.name}.json`;
      const raw = window.LucimaFiles.saveEquipmentFilterScheme(filename, contents);
      result = typeof raw === "string" ? JSON.parse(raw) : raw;
      if (!result?.ok) throw new Error(result?.detail || "导出装备筛选方案失败");
    } else {
      result = await api("/api/equipment-filter/export", exportData);
    }
    showSchemeActionFeedback(button, true, "导出成功");
    showMessageToast(`方案“${scheme.name}”已导出至 ${result.path}`, "ok");
  } catch (error) {
    showSchemeActionFeedback(button, false, "导出失败");
    showMessageToast(error.message || "导出装备筛选方案失败", "err");
  }
}

let schemeImportTargetId = null;
let schemeImportReturnFocus = null;
let confirmDialogResolve = null;
let confirmDialogReturnFocus = null;

function openConfirmDialog({ title, message, details = [], confirmLabel = "确认删除", icon = "ui-trash-2", tone = "danger", returnFocus = document.activeElement }) {
  const modal = $("confirmModal");
  if (!modal) return Promise.resolve(false);
  if (confirmDialogResolve) closeConfirmDialog(false);
  $("confirmTitle").textContent = title;
  $("confirmMessage").textContent = message;
  const list = $("confirmDetails");
  if (list) {
    list.replaceChildren(...details.map(({label, value}) => {
      const row = document.createElement("li");
      const name = document.createElement("span");
      name.textContent = label;
      const description = document.createElement("span");
      description.textContent = value;
      row.append(name, description);
      return row;
    }));
    list.classList.toggle("hidden", !details.length);
    list.scrollTop = 0;
  }
  $("confirmAction").textContent = confirmLabel;
  modal.dataset.tone = tone === "warning" ? "warning" : "danger";
  modal.querySelector('.confirm-icon use').setAttribute('href', `#${icon}`);
  confirmDialogReturnFocus = returnFocus || null;
  modal.classList.remove("hidden");
  document.body.classList.add("confirm-dialog-open");
  return new Promise((resolve) => {
    confirmDialogResolve = resolve;
    requestAnimationFrame(() => $("confirmAction")?.focus());
  });
}

function closeConfirmDialog(confirmed = false) {
  const modal = $("confirmModal");
  if (!modal || modal.classList.contains("hidden")) return;
  modal.classList.add("hidden");
  document.body.classList.remove("confirm-dialog-open");
  const resolve = confirmDialogResolve;
  const returnFocus = confirmDialogReturnFocus;
  confirmDialogResolve = null;
  confirmDialogReturnFocus = null;
  returnFocus?.focus?.();
  resolve?.(confirmed);
}

let desktopCloseBusy = false;
let desktopCloseReturnFocus = null;
let desktopCloseMinimizeToTray = false;

function setDesktopCloseError(message = "") {
  const error = $("desktopCloseError");
  if (error) error.textContent = message;
}

function showDesktopCloseDialog() {
  const modal = $("desktopCloseModal");
  const tray = $("desktopCloseTray");
  const confirm = $("desktopCloseConfirm");
  const cancel = $("desktopCloseCancel");
  if (!modal) return false;
  window.LucimaIntro?.clear();
  desktopCloseBusy = false;
  desktopCloseReturnFocus = document.activeElement;
  if (tray) tray.checked = desktopCloseMinimizeToTray;
  if (confirm) confirm.disabled = false;
  if (cancel) cancel.disabled = false;
  setDesktopCloseError();
  modal.classList.remove("hidden");
  document.body.classList.add("desktop-close-open");
  requestAnimationFrame(() => cancel?.focus());
  return true;
}

window.showDesktopCloseDialog = showDesktopCloseDialog;

function hideDesktopCloseDialog() {
  const modal = $("desktopCloseModal");
  if (!modal) return;
  modal.classList.add("hidden");
  document.body.classList.remove("desktop-close-open");
  const returnFocus = desktopCloseReturnFocus;
  desktopCloseReturnFocus = null;
  returnFocus?.focus?.();
}

async function cancelDesktopClose() {
  if (desktopCloseBusy) return;
  const bridge = window.pywebview?.api;
  try {
    await bridge?.cancelClose?.();
  } catch { /* 关闭请求已被原生窗口拦截，页面只需恢复可操作状态 */ }
  hideDesktopCloseDialog();
}

async function confirmDesktopClose() {
  if (desktopCloseBusy) return;
  const modal = $("desktopCloseModal");
  const tray = $("desktopCloseTray");
  const confirm = $("desktopCloseConfirm");
  const cancel = $("desktopCloseCancel");
  const bridge = window.pywebview?.api;
  if (!modal || !bridge?.confirmClose) {
    setDesktopCloseError("桌面窗口桥接尚未就绪，请稍后重试。");
    return;
  }
  desktopCloseBusy = true;
  setDesktopCloseError();
  if (confirm) confirm.disabled = true;
  if (cancel) cancel.disabled = true;
  const minimizeToTray = !!tray?.checked;
  desktopCloseMinimizeToTray = minimizeToTray;
  try {
    const result = await bridge.confirmClose(minimizeToTray);
    if (!result?.ok) throw new Error(result?.detail || "无法完成关闭操作");
    hideDesktopCloseDialog();
  } catch (error) {
    desktopCloseBusy = false;
    if (confirm) confirm.disabled = false;
    if (cancel) cancel.disabled = false;
    setDesktopCloseError(error.message || "无法完成关闭操作");
  }
}

async function openEquipmentFilterImport(schemeId, returnFocus) {
  const scheme = EQUIP_FILTER_SCHEMES_DATA.find((item) => item.id === schemeId);
  if (!scheme) return;
  schemeImportTargetId = schemeId;
  schemeImportReturnFocus = returnFocus || null;
  try {
    if (runtimePlatform === "android" && window.LucimaFiles?.chooseEquipmentFilterFile) {
      window.LucimaFiles.chooseEquipmentFilterFile();
    } else {
      const input = $("schemeImportFile");
      if (!input) throw new Error("系统文件选择器不可用");
      input.value = "";
      input.click();
    }
  } catch (error) {
    finishEquipmentFilterImport();
    showMessageToast(error.message || "无法打开方案文件选择器", "err");
  }
}

function finishEquipmentFilterImport() {
  schemeImportTargetId = null;
  const returnFocus = schemeImportReturnFocus;
  schemeImportReturnFocus = null;
  returnFocus?.focus?.();
}

function parseEquipmentFilterImport(text) {
  let payload;
  try {
    payload = JSON.parse(text);
  } catch {
    throw new Error("无法解析 JSON，请确认内容完整且格式正确");
  }
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    throw new Error("导入内容不是有效的筛选方案");
  }
  if (payload.format && payload.format !== EQUIP_FILTER_EXPORT_FORMAT) {
    throw new Error("这不是装备过滤器的方案文件");
  }
  const version = Number(payload.version == null ? 1 : payload.version);
  if (!Number.isInteger(version) || version < 1) {
    throw new Error("方案版本无效");
  }
  if (version > EQUIP_FILTER_EXPORT_VERSION) {
    throw new Error("方案版本高于当前支持版本，请先更新工具");
  }
  const scheme = payload.scheme || payload;
  if (!scheme || typeof scheme !== "object" || Array.isArray(scheme)) {
    throw new Error("方案数据缺失");
  }
  if (typeof scheme.name !== "string" || !scheme.name.trim()) {
    throw new Error("方案名称缺失");
  }
  if (!scheme.slots || typeof scheme.slots !== "object" || Array.isArray(scheme.slots)) {
    throw new Error("方案的部位规则缺失");
  }
  return scheme;
}

function importEquipmentFilterScheme(text, filename = "方案文件", targetId = schemeImportTargetId) {
  const index = EQUIP_FILTER_SCHEMES_DATA.findIndex((item) => item.id === targetId);
  if (index < 0) throw new Error("导入目标方案已失效，请重新选择导入");
  if (!text?.trim()) throw new Error("方案内容为空");
  if (new TextEncoder().encode(text).length > 1024 * 1024) throw new Error("方案文件超过 1 MB，无法导入");
  const source = parseEquipmentFilterImport(text);
  EQUIP_FILTER_SCHEMES_DATA[index] = normalizeEquipmentFilterScheme(source, index, targetId);
  activeFilterSchemeId = targetId;
  activeDetailRuleId = null;
  saveEquipmentFilterSchemes();
  renderEquipmentFilterWorkspace();
  const importedItem = [...document.querySelectorAll(".scheme-item")].find((item) => item.dataset.schemeId === targetId);
  importedItem?.classList.add("scheme-imported");
  setTimeout(() => importedItem?.classList.remove("scheme-imported"), 900);
  showMessageToast(`已从 ${filename} 导入方案`, "ok");
}

function handleEquipmentFilterImport(filename, text) {
  try {
    importEquipmentFilterScheme(text, filename || "方案文件");
  } catch (error) {
  showMessageToast(error.message || "导入失败，请检查方案文件", "err");
  } finally {
    finishEquipmentFilterImport();
  }
}

window.onLucimaEquipmentFilterFileSelected = (filename, contents) => {
  handleEquipmentFilterImport(filename, contents);
};

window.onLucimaEquipmentFilterFileError = (message) => {
  showMessageToast(message || "读取方案文件失败", "err");
  finishEquipmentFilterImport();
};

function addEquipmentDetailRule() {
  const scheme = activeFilterScheme();
  if (!scheme) return;
  if (!scheme.slots[activeFilterSlot]) scheme.slots[activeFilterSlot] = [];
  const rules = scheme.slots[activeFilterSlot];
  const used = new Set(rules.map((rule) => rule.color));
  let color = EQUIP_FILTER_RULE_COLORS.findIndex((_, index) => !used.has(index));
  if (color < 0) color = rules.length % EQUIP_FILTER_RULE_COLORS.length;
  const rule = emptyEquipmentDetailRule(activeFilterSlot, color);
  rules.push(rule);
  activeDetailRuleId = rule.id;
  markEquipmentFilterChanged();
}

function duplicateActiveEquipmentDetailRule() {
  const rules = activeSlotRules();
  const sourceIndex = rules.findIndex((rule) => rule.id === activeDetailRuleId);
  if (sourceIndex < 0) return;
  const source = rules[sourceIndex];
  const usedColors = new Set(rules.map((rule) => rule.color));
  let color = EQUIP_FILTER_RULE_COLORS.findIndex((_, index) => !usedColors.has(index));
  if (color < 0) color = (Number(source.color) + 1) % EQUIP_FILTER_RULE_COLORS.length;
  const duplicate = {
    ...source,
    id: "detail-" + Date.now() + "-" + Math.random().toString(36).slice(2, 7),
    color,
    subs: (source.subs || []).map((sub) => ({ ...sub })),
    sets: [...(source.sets || [])],
  };
  rules.splice(sourceIndex + 1, 0, duplicate);
  activeDetailRuleId = duplicate.id;
  markEquipmentFilterChanged();
}

function addEquipmentSubRule() {
  const rule = activeDetailRule();
  if (!rule) return;
  if (rule.subs.length >= filterSubStatIdsForRule(rule).length) return;
  rule.subs.push({ stat: "", value: "", mode: "fixed" });
  markEquipmentFilterChanged();
}

function removeEquipmentSubRule(index) {
  const rule = activeDetailRule();
  if (!rule || !rule.subs[index]) return;
  rule.subs.splice(index, 1);
  syncMixedRule(rule);
  markEquipmentFilterChanged();
}

async function deleteActiveEquipmentDetailRule() {
  const rules = activeSlotRules();
  const index = rules.findIndex((rule) => rule.id === activeDetailRuleId);
  if (index < 0) return;
  const confirmed = await openConfirmDialog({
    title: `删除细分规则 ${index + 1}？`,
    message: "该细则的属性与套装配置将一并删除，此操作无法撤销。",
  });
  if (!confirmed) return;
  rules.splice(index, 1);
  activeDetailRuleId = rules[Math.min(index, rules.length - 1)]?.id || null;
  markEquipmentFilterChanged();
}

function setApplyPopoverOpen(open) {
  const popover = $("applySetPopover");
  const button = $("applySetButton");
  if (!popover || !button) return;
  popover.classList.toggle("hidden", !open);
  button.setAttribute("aria-expanded", String(open));
}

function initToolbox() {
  const home = $("toolboxHome");
  const page = $("equipmentFilterPage");
  if (!home || !page || home.dataset.bound) return;
  home.dataset.bound = "1";
  home.addEventListener("click", (event) => {
    const tile = event.target.closest("[data-tool]");
    if (tile) showToolboxPage(tile.dataset.tool);
  });
  $("toolboxBack")?.addEventListener("click", showToolboxHome);
  $("backgroundTestBack")?.addEventListener("click", showToolboxHome);
  $("backgroundTestStart")?.addEventListener("click", startBackgroundLimitTest);
  $("backgroundTestStop")?.addEventListener("click", stopBackgroundLimitTest);
  document.addEventListener("visibilitychange", handleBackgroundTestVisibilityChange);
  $("schemeAdd")?.addEventListener("click", addEquipmentFilterScheme);
  $("schemeList")?.addEventListener("click", async (event) => {
    const action = event.target.closest("[data-scheme-action]");
    const item = event.target.closest(".scheme-item");
    if (!item) return;
    const schemeId = item.dataset.schemeId;
    if (action?.dataset.schemeAction === "rename") {
      openEquipmentFilterRename(schemeId, action);
      return;
    }
    if (action?.dataset.schemeAction === "import") {
      openSchemeTransferMenu(schemeId, "import", action);
      return;
    }
    if (action?.dataset.schemeAction === "export") {
      openSchemeTransferMenu(schemeId, "export", action);
      return;
    }
    if (action?.dataset.schemeAction === "delete") {
      const scheme = EQUIP_FILTER_SCHEMES_DATA.find((entry) => entry.id === schemeId);
      const confirmed = scheme && await openConfirmDialog({
        title: `删除“${scheme.name}”？`,
        message: "方案中的全部部位与筛选细则都会被删除，此操作无法撤销。",
        returnFocus: action,
      });
      if (confirmed) {
        EQUIP_FILTER_SCHEMES_DATA = EQUIP_FILTER_SCHEMES_DATA.filter((entry) => entry.id !== schemeId);
        if (activeFilterSchemeId === schemeId) activeFilterSchemeId = EQUIP_FILTER_SCHEMES_DATA[0].id;
        activeDetailRuleId = null;
        markEquipmentFilterChanged();
      }
      return;
    }
    activeFilterSchemeId = schemeId;
    activeDetailRuleId = null;
    renderEquipmentFilterWorkspace();
  });
  $("equipSlotTabs")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-slot]");
    if (!button) return;
    activeFilterSlot = button.dataset.slot;
    activeDetailRuleId = null;
    renderEquipmentFilterWorkspace();
  });
  $("detailRuleCircles")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-detail-rule]");
    if (!button) return;
    activeDetailRuleId = button.dataset.detailRule;
    renderEquipmentFilterWorkspace();
  });
  $("detailRuleAdd")?.addEventListener("click", addEquipmentDetailRule);
  $("detailRuleDuplicate")?.addEventListener("click", duplicateActiveEquipmentDetailRule);
  $("detailRuleEmptyAdd")?.addEventListener("click", addEquipmentDetailRule);
  $("detailRuleDelete")?.addEventListener("click", deleteActiveEquipmentDetailRule);
  $("subRuleList")?.addEventListener("click", (event) => {
    if (event.target.closest("[data-add-sub-rule]")) {
      addEquipmentSubRule();
      return;
    }
    const removeButton = event.target.closest("[data-remove-sub-rule]");
    if (removeButton) {
      const index = Number(removeButton.closest(".sub-rule-row")?.dataset.index);
      removeEquipmentSubRule(index);
      return;
    }
    const modeButton = event.target.closest("[data-sub-mode]");
    if (!modeButton) return;
    const index = Number(modeButton.closest(".sub-rule-row")?.dataset.index);
    const rule = activeDetailRule();
    if (!rule || !rule.subs[index]) return;
    rule.subs[index].mode = modeButton.dataset.subMode === "mixed" ? "mixed" : "fixed";
    syncMixedRule(rule);
    markEquipmentFilterChanged();
  });
  $("subRuleList")?.addEventListener("change", (event) => {
    const valueInput = event.target.closest("[data-sub-value], [data-sub-range]");
    if (valueInput) {
      const row = valueInput.closest(".sub-rule-row");
      const index = Number(row?.dataset.index);
      const rule = activeDetailRule();
      const rangeConfig = filterStatRange(rule?.subs?.[index]?.stat);
      if (!rule || !rule.subs[index] || !rangeConfig) return;
      const value = clampFilterValue(valueInput.value, rangeConfig.min, rangeConfig.max, rangeConfig.min);
      rule.subs[index].value = value;
      row.querySelector("[data-sub-range]").value = value;
      row.querySelector("[data-sub-value]").value = value;
      updateSubScorePreview(rule);
      saveEquipmentFilterSchemes();
      return;
    }
    const mixInput = event.target.closest("[data-mix-required]");
    if (!mixInput) return;
    const rule = activeDetailRule();
    if (!rule) return;
    rule.mixRequired = Number(mixInput.value);
    updateSubScorePreview(rule);
    saveEquipmentFilterSchemes();
  });
  $("subRuleList")?.addEventListener("input", (event) => {
    const input = event.target.closest("[data-sub-value], [data-sub-range]");
    if (!input) return;
    const row = input.closest(".sub-rule-row");
    const index = Number(row?.dataset.index);
    const rule = activeDetailRule();
    if (!rule || !rule.subs[index]) return;
    const rangeConfig = filterStatRange(rule.subs[index].stat);
    if (!rangeConfig) return;
    const value = clampFilterValue(input.value, rangeConfig.min, rangeConfig.max);
    rule.subs[index].value = value;
    const range = row.querySelector("[data-sub-range]");
    const number = row.querySelector("[data-sub-value]");
    if (input !== range) range.value = value || rangeConfig.min;
    if (input !== number) number.value = value;
    updateSubScorePreview(rule);
    saveEquipmentFilterSchemes();
  });
  $("targetSubScore")?.addEventListener("input", (event) => {
    const rule = activeDetailRule();
    if (!rule) return;
    rule.minScore = clampFilterScore(event.target.value);
    saveEquipmentFilterSchemes();
  });
  $("targetSubScore")?.addEventListener("change", (event) => {
    const rule = activeDetailRule();
    if (!rule) return;
    rule.minScore = clampFilterScore(event.target.value);
    event.target.value = rule.minScore;
    saveEquipmentFilterSchemes();
  });
  $("targetScoreEnabled")?.addEventListener("change", (event) => {
    const rule = activeDetailRule();
    if (!rule) return;
    rule.scoreEnabled = event.target.checked;
    $("targetSubScore").disabled = !rule.scoreEnabled;
    event.target.closest(".target-score-row").classList.toggle("enabled", rule.scoreEnabled);
    saveEquipmentFilterSchemes();
  });
  $("targetForceSubScore")?.addEventListener("input", (event) => {
    const rule = activeDetailRule();
    if (!rule) return;
    rule.forceScore = clampFilterScore(event.target.value, 45);
    saveEquipmentFilterSchemes();
  });
  $("targetForceSubScore")?.addEventListener("change", (event) => {
    const rule = activeDetailRule();
    if (!rule) return;
    rule.forceScore = clampFilterScore(event.target.value, 45);
    event.target.value = rule.forceScore;
    saveEquipmentFilterSchemes();
  });
  $("targetForceScoreEnabled")?.addEventListener("change", (event) => {
    const rule = activeDetailRule();
    if (!rule) return;
    rule.forceScoreEnabled = event.target.checked;
    $("targetForceSubScore").disabled = !rule.forceScoreEnabled;
    event.target.closest(".target-score-row").classList.toggle("enabled", rule.forceScoreEnabled);
    saveEquipmentFilterSchemes();
  });
  $("targetScoreApplyAll")?.addEventListener("click", (event) => {
    const source = activeDetailRule();
    if (!source) return;
    EQUIP_FILTER_SCHEMES_DATA.forEach((scheme) => {
      (scheme?.slots?.[activeFilterSlot] || []).forEach((rule) => {
        rule.minScore = source.minScore;
        rule.scoreEnabled = source.scoreEnabled;
        rule.forceScore = source.forceScore;
        rule.forceScoreEnabled = source.forceScoreEnabled;
      });
    });
    saveEquipmentFilterSchemes();
    const button = event.currentTarget;
    clearTimeout(button._feedbackTimer);
    button.classList.remove("applied");
    void button.offsetWidth;
    button.classList.add("applied");
    button.textContent = "✓";
    button._feedbackTimer = setTimeout(() => {
      if (!button.isConnected) return;
      button.classList.remove("applied");
      button.textContent = "一键复制";
    }, 1200);
  });
  $("applySetButton")?.addEventListener("click", () => {
    setApplyPopoverOpen($("applySetPopover").classList.contains("hidden"));
  });
  $("applySetGrid")?.addEventListener("click", (event) => {
    const option = event.target.closest("[data-apply-set]");
    const rule = activeDetailRule();
    if (!option || !rule) return;
    event.stopPropagation();
    const setId = option.dataset.applySet;
    const index = rule.sets.indexOf(setId);
    if (index >= 0) rule.sets.splice(index, 1);
    else rule.sets.push(setId);
    saveEquipmentFilterSchemes();
    renderApplySetGrid(rule);
    updateApplySetButton(rule);
    renderFilterCoverage();
  });
  document.addEventListener("click", (event) => {
    const picker = event.target.closest(".apply-picker");
    if (!picker && !$("applySetPopover")?.classList.contains("hidden")) setApplyPopoverOpen(false);
  });
  $("schemeRenameModal")?.addEventListener("click", (event) => {
    if (event.target.closest("[data-rename-close]")) closeEquipmentFilterRename();
  });
  $("schemeRenameConfirm")?.addEventListener("click", saveEquipmentFilterRename);
  $("schemeRenameInput")?.addEventListener("input", () => setSchemeRenameError());
  $("schemeTransferMenu")?.addEventListener("click", async (event) => {
    const option = event.target.closest("[data-scheme-transfer]");
    const state = schemeTransferMenuState;
    if (!option || !state) return;
    closeSchemeTransferMenu(true);
    if (state.action === "export") await exportEquipmentFilterScheme(state.schemeId, state.anchor, option.dataset.schemeTransfer);
    else if (option.dataset.schemeTransfer === "clipboard") openEquipmentFilterClipboardImport(state.schemeId, state.anchor);
    else await openEquipmentFilterImport(state.schemeId, state.anchor);
  });
  $("schemeTransferMenu")?.addEventListener("keydown", (event) => {
    const items = [...$("schemeTransferMenu").querySelectorAll('[role="menuitem"]')];
    const index = items.indexOf(document.activeElement);
    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
        : (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      items[next]?.focus();
    } else if (event.key === "Escape") {
      event.preventDefault(); event.stopPropagation(); closeSchemeTransferMenu(true);
    } else if (event.key === "Tab") closeSchemeTransferMenu(true);
  });
  document.addEventListener("click", (event) => {
    const state = schemeTransferMenuState;
    if (state && !$("schemeTransferMenu").contains(event.target) && !state.anchor.contains(event.target)) closeSchemeTransferMenu();
  });
  document.addEventListener("scroll", closeSchemeTransferMenuIfMoved, true);
  window.addEventListener("resize", closeSchemeTransferMenuIfMoved);
  $("schemeClipboardModal")?.addEventListener("click", (event) => {
    if (event.target.closest("[data-clipboard-close]")) closeEquipmentFilterClipboardImport();
  });
  $("schemeClipboardPaste")?.addEventListener("click", () => void pasteEquipmentFilterClipboard());
  $("schemeClipboardConfirm")?.addEventListener("click", confirmEquipmentFilterClipboardImport);
  $("schemeClipboardInput")?.addEventListener("input", () => {
    if (schemeClipboardImportSession) schemeClipboardImportSession.inputRevision++;
    $("schemeClipboardError").textContent = "";
  });
  $("schemeImportFile")?.addEventListener("cancel", finishEquipmentFilterImport);
  $("schemeImportFile")?.addEventListener("change", async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    if (file.size > 1024 * 1024) {
      showMessageToast("方案文件超过 1 MB，无法导入", "err");
      finishEquipmentFilterImport();
      return;
    }
    try {
      handleEquipmentFilterImport(file.name, await file.text());
    } catch (error) {
      showMessageToast(error.message || "读取方案文件失败", "err");
      finishEquipmentFilterImport();
    }
  });
  $("confirmModal")?.addEventListener("click", (event) => {
    if (event.target.closest("[data-confirm-cancel]")) closeConfirmDialog(false);
  });
  $("confirmAction")?.addEventListener("click", () => closeConfirmDialog(true));
  $("desktopCloseModal")?.addEventListener("click", (event) => {
    if (event.target.closest("[data-desktop-close-cancel]")) cancelDesktopClose();
  });
  $("desktopCloseCancel")?.addEventListener("click", cancelDesktopClose);
  $("desktopCloseConfirm")?.addEventListener("click", confirmDesktopClose);
  document.addEventListener("keydown", (event) => {
    const clipboardModal = $("schemeClipboardModal");
    if (clipboardModal && !clipboardModal.classList.contains("hidden")) {
      if (event.key === "Escape") {
        event.preventDefault(); closeEquipmentFilterClipboardImport();
      } else if (event.key === "Tab") {
        const controls = [...clipboardModal.querySelector(".scheme-import-dialog").querySelectorAll("button:not(:disabled), textarea")];
        const first = controls[0], last = controls[controls.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
        else if ((!event.shiftKey && document.activeElement === last) || !clipboardModal.contains(document.activeElement)) {
          event.preventDefault(); first?.focus();
        }
      }
      return;
    }
    if (event.key !== "Escape") return;
    if (!$("desktopCloseModal")?.classList.contains("hidden")) {
      event.preventDefault();
      cancelDesktopClose();
    } else if (!$("confirmModal")?.classList.contains("hidden")) {
      event.preventDefault();
      closeConfirmDialog(false);
    } else if (!$("schemeRenameModal")?.classList.contains("hidden")) {
      event.preventDefault();
      closeEquipmentFilterRename();
    } else if (returnToLoggedInAccount()) {
      event.preventDefault();
    }
  });
}

// ---------- 启动：显示登录页，等待用户选择账号 ----------
async function initApp() {
  await loadFrontendSettings();
  renderSwatches();
  applyTheme(getTheme());
  initBottomLogDock();
  initAccounts();
  initDevGate();
  initToolbox();
  initUpdateUI();
}

initApp();
