// 日志尾行只跟踪展示状态。批次跨越多次请求，不占用账号锁，也不参与任务调度。
const taskLog = (() => {
  "use strict";
  const states = new WeakMap();

  function stateOf(account) {
    if (!states.has(account)) states.set(account, { batches: new Map(), active: null });
    return states.get(account);
  }

  function activeBatch({ active, batches }) {
    if (!active?.name) return null;
    // 批次收尾时后端以清理或分解为操作名，保留所属批次的计时和轮次。
    if (active.name === "装备自动分解" && active.stage) return batches.get(active.stage);
    if (active.name === "装备自动分解" || active.name === "清理紧急任务") {
      for (const batch of batches.values()) if (batch.step === active.name) return batch;
    }
    return batches.get(active.name);
  }

  function current(account) {
    const state = states.get(account);
    if (!state) return null;
    const { active, batches } = state;
    // 真实持锁者优先。空档沿用最近执行的批次，其他批次不抢占这一行。
    const batch = active?.name ? activeBatch(state)
      : batches.get(state.last) || batches.values().next().value;
    if (!batch) return active?.name ? active : null;
    const subtask = active?.name && active.name !== batch.name;
    let stage = batch.stage || (!subtask && active?.stage);
    if (batch.counter) {
      // 后端在结算后、释放锁前就会增加 completed。不能只凭持锁状态再加一次。
      const { completed, total, unit } = batch.counter;
      const inFlight = Number(/^第 (\d+) (?:场|抽)$/.exec(active?.stage)?.[1]);
      stage = countStage(Math.min(total, Math.max(completed, inFlight || 1)), total, unit);
    }
    return {
      name: batch.name, stage, step: active?.step || (subtask ? active.name : batch.step),
      elapsedMs: performance.now() - batch.started, waiting: active?.waiting,
    };
  }

  function paint(account) {
    if (ACCOUNTS[activeAccount] !== account) return;
    const task = current(account);
    for (const view of [$("log"), $("bottomLog")]) {
      if (view) renderTaskStatus(view, task);
    }
  }

  function reset(account) {
    if (states.delete(account)) paint(account);
  }

  function countStage(round, total, unit) {
    return round && total ? `第 ${round}/${total} ${unit}` : "";
  }

  // 同一账号的每种连续任务只允许一个实例。旧实例的 finally 不得清掉新任务。
  function start(email, name, total = 0) {
    const account = ACCOUNTS[email];
    const state = stateOf(account);
    const batch = { name, local: true, started: performance.now(), stage: "", step: "" };
    const live = () => states.get(account) === state && state.batches.get(name) === batch;
    function retireStep() {
      state.changed?.add(name);
      if (batch.step) state.changed?.add(batch.step);
      if (activeBatch(state) === batch) state.active = null;
    }
    state.batches.set(name, batch);
    retireStep();
    state.last = name;
    paint(account);
    return {
      progress(round, step = "") {
        if (!live()) return;
        // 进入新一轮或等待选择后，旧请求的步骤已不再适用。
        retireStep();
        if (round) batch.stage = countStage(round, total, "次");
        batch.step = step;
        state.last = name;
        paint(account);
      },
      finish() {
        if (!live()) return;
        retireStep();
        state.batches.delete(name);
        paint(account);
      },
    };
  }

  // 复用日志轮询中的运行快照。重开页面时也能接上仍在后端运行的任务。
  function observe(state, name, running, stage, counter, id) {
    if (typeof running !== "boolean" || state.changed?.has(name)) return;
    let batch = state.batches.get(name);
    if (!running) {
      if (!batch?.local) state.batches.delete(name);
      return;
    }
    if (!batch || (id && id !== batch.id)) {
      batch = { name, id, started: performance.now() };
      state.batches.set(name, batch);
    }
    if (stage) batch.stage = stage;
    if (counter?.total) batch.counter = counter;
  }

  function poll(account) {
    const state = stateOf(account);
    // 从发起轮询到收到结果，某个批次可能已推进或结束。只忽略该批次的旧信息。
    const changed = state.changed = new Set();
    return data => {
      if (states.get(account) !== state || state.changed !== changed) return;
      const active = data.taskStatus;
      const wasBusy = state.active?.name || state.batches.size;
      const stale = changed.has(active?.name) || (active?.name === "装备自动分解" && changed.has(active.stage));
      state.active = stale ? null : active || null;
      const abyss = data.abyssBattle;
      const activity = data.activityProgress;
      observe(state, "主线自动推关", data.mainStoryRunning, data.mainStoryStage?.name);
      observe(state, "活动自动推关", activity?.running, activity?.progress?.stageName);
      if (abyss) {
        const repeat = abyss.mode === "repeat";
        const advance = state.batches.has("深渊自动推关") || active?.name === "深渊自动推关";
        const name = repeat ? "深渊重复战斗" : advance ? "深渊自动推关" : "虚构深渊";
        const counter = repeat ? { completed: abyss.completed || 0, total: abyss.repeatCount, unit: "场" } : null;
        for (const kind of ["深渊重复战斗", "深渊自动推关", "虚构深渊"]) {
          observe(state, kind, abyss.running && name === kind, active?.name === kind ? active.stage : "", counter);
        }
      }
      state.changed = null;
      const owner = activeBatch(state);
      if (owner) state.last = owner.name;
      if (wasBusy || state.active?.name || state.batches.size) paint(account);
    };
  }

  function gacha(email, job) {
    const account = ACCOUNTS[email];
    const state = stateOf(account);
    const name = "自动抽卡";
    if (!job.running && !state.batches.has(name)) return;
    observe(state, name, job.running, "", { completed: job.completed || 0, total: job.requested, unit: "抽" }, job.id);
    if (!job.running && state.active?.name === name) state.active = null;
    paint(account);
  }

  return { start, poll, gacha, current, reset };
})();
