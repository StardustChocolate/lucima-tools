// 两种商店共用刷新流程。每次任务归属于登录时的账号对象，切换页面只重画。
const shopRefresh = (() => {
  "use strict";

  const current = run => ACCOUNTS[run.email]?.shopRuns?.[run.id] === run;
  const buying = run => Object.values(run?.result?.cardStates || {}).includes("buying");
  const cardIndex = (star, card, fallback) => {
    const index = star ? card.shopIndex : card.index;
    return Number.isInteger(index) ? index : fallback;
  };

  // 只在关键操作时写本机开发者日志。每轮请求自带同一编号，不为每次刷新单独打点。
  function trace(run, event) {
    void api("/api/diagnostics/shop", {
      id: run.traceId, seq: ++run.seq, shop: run.star ? "star" : "secret", event,
      phase: buying(run) ? "buying" : run.result?.kind || "idle", round: run.round,
      requests: run.requests.size, matches: run.result?.cards?.length || 0,
      waiting: !!run.pending, active: run.email === activeAccount,
    }).catch(() => {});
  }

  // 后端只撤回尚未取得账号锁的操作。已提交的购买和刷新必须等回包，不能自动重发。
  function cancelWaiting(run) {
    const requests = [...run.requests].filter(item => !item.cancelSent);
    if (!requests.length) return;
    const requestIds = requests.map(item => item.requestId);
    for (const item of requests) item.cancelSent = true;
    void api("/api/tasks/cancel-wait", { account: run.email, requestIds }).catch(() => {
      for (const item of requests) item.cancelSent = false;
    });
  }

  // 复用日志轮询。等账号锁没有总时限，失去本地服务响应或实际执行过久仍会超时。
  function observeWaiting(account, ids) {
    if (!account.shopRuns || !ids?.length) return;
    for (const run of Object.values(account.shopRuns)) {
      for (const request of run.requests) {
        if (ids.includes(request.requestId)) request.keepWaiting();
      }
    }
  }

  // 连续刷新由前端编排。下线后即使旧请求返回，也不能再更新状态或触发下一次消费。
  async function request(run, path, body = {}) {
    const controller = new AbortController();
    let timeout;
    controller.requestId = run.traceId + (++run.requestSeq).toString(16).padStart(8, "0");
    controller.keepWaiting = () => {
      clearTimeout(timeout);
      timeout = setTimeout(() => controller.abort(), 90000);
    };
    controller.keepWaiting();
    run.requests.add(controller);
    try {
      const response = api(path, {
        ...body, account: run.email,
        shopRun: { id: run.traceId, round: run.round, epoch: run.epoch, revision: run.revision,
          requestId: controller.requestId, shelfId: run.result?.shelfId },
      }, { signal: controller.signal });
      // WebView 中止传输和 JS 收到结果可能不同步，先释放本轮等待。
      const aborted = new Promise((_, reject) => {
        controller.signal.addEventListener("abort", () => reject(new DOMException("请求已取消", "AbortError")), {once:true});
      });
      const data = await Promise.race([response, aborted]);
      if (!current(run)) return;
      if (data.status) applyStatus(run.email, data.status, data.nextClaims);
      return data;
    } catch (error) {
      if (!current(run)) return;
      if (controller.signal.aborted || error.name === "TypeError") cancelWaiting(run);
      if (controller.signal.aborted) {
        run.stopRequested = true;
        trace(run, "timeout");
        throw new DOMException("商店请求超时，已停止刷新，请核对结果后再操作", "TimeoutError");
      }
      throw error;
    } finally {
      clearTimeout(timeout);
      run.requests.delete(controller);
    }
  }

  function settle(run, action) {
    const resolve = run.pending;
    if (!resolve) return;
    run.pending = null;
    if (action !== "stop") run.status.progress(run.round);
    resolve(action);
  }

  function stop(run, reason) {
    if (!run.running || run.stopRequested) return;
    trace(run, reason);
    run.stopRequested = true;
    cancelWaiting(run);
    if (!buying(run)) settle(run, "stop");
    if (reason === "stop" && run.requests.size) {
      logTo(run.email, run.tag + " 已请求停止，等待当前操作结束", "warn");
    }
    paint(run);
  }

  function stopAll(account, reason) {
    for (const run of Object.values(account?.shopRuns || {})) {
      // 停止刷新后仍可手动买本轮命中装备，切换登录时也要撤回这类等待。
      if (run.running && !run.stopRequested) stop(run, reason);
      else cancelWaiting(run);
    }
  }

  function dispose(account, reason) {
    if (!account?.shopRuns) return;
    const runs = Object.values(account.shopRuns);
    for (const run of runs) {
      if (run.running || run.requests.size) trace(run, reason);
      cancelWaiting(run);
      run.running = false;
      run.status?.finish();
      run.stopRequested = true;
      settle(run, "stop");
      for (const controller of run.requests) controller.abort();
      if (reason === "relogin") show(run, null);
    }
    delete account.shopRuns;
  }

  function resultHTML(state, star) {
    const prefix = star ? "star-source" : "secret-shop";
    if (state?.cards?.length) {
      const cardStates = state.cardStates || {};
      const buying = Object.values(cardStates).includes("buying");
      return `<div class="star-source-result-head"><span>第 ${state.round} 次刷新命中</span>
        <div class="star-source-result-actions"><b>${state.cards.length} 件装备</b>
          ${state.kind === "matched" ? `<button type="button" class="btn ghost ${prefix}-skip"${buying ? " disabled" : ""}>跳过</button>` : ""}
        </div></div>
        <div class="star-source-card-grid">${state.cards.map((card, position) => {
          const shelfIndex = cardIndex(star, card, position);
          const cardState = cardStates[shelfIndex] || "";
          const stateTag = cardState === "bought" ? "buy" : "";
          const buttonText = {buying: "购买中…", bought: "已购买", unknown: "待核对"}[cardState] || "购买";
          const error = (state.cardErrors || {})[shelfIndex];
          return `<div class="star-source-card-item">${equipCardHTML(card, stateTag)}
            <div class="star-source-card-actions"><button type="button" class="btn primary ${prefix}-buy" data-${star ? "shop" : "shelf"}-index="${shelfIndex}"${cardState ? " disabled" : ""}>${buttonText}</button></div>
            ${error ? `<div class="star-source-card-error">${filterEscape(error)}</div>` : ""}
          </div>`;
        }).join("")}</div>`;
    }
    const icon = `<img class="star-source-empty-icon" src="/assets/${star ? "items/109" : "ui/equipment"}.png" alt="">`;
    if (state?.kind === "querying") {
      return `<div class="card-empty">${icon}<div class="ce-text">正在同步商店状态</div></div>`;
    }
    if (state?.kind === "running") {
      return `<div class="card-empty">${icon}<div class="ce-text">正在刷新 ${state.round} / ${state.total}</div></div>`;
    }
    if (state?.kind === "error") {
      return `<div class="card-empty">${icon}<div class="ce-text">${filterEscape(state.message || "刷新失败")}</div></div>`;
    }
    if (state?.kind === "stopped") {
      return `<div class="card-empty">${icon}<div class="ce-text">${state.paused ? "已暂停刷新" : "已停止刷新"}，已刷新 ${state.total} 次</div></div>`;
    }
    if (state?.kind === "empty") {
      if (state.equipmentEnabled === false) {
        return `<div class="card-empty">${icon}<div class="ce-text">已完成 ${state.total} 次刷新</div></div>`;
      }
      const summaries = [];
      if (state.purchasedMatches) summaries.push(`已购买 ${state.purchasedMatches} 件命中装备`);
      if (state.skippedMatches) summaries.push(`已跳过 ${state.skippedMatches} 轮命中装备`);
      return `<div class="card-empty">${icon}<div class="ce-text">已完成 ${state.total} 次刷新<br>${summaries.length ? summaries.join("，") : "没有符合方案的装备"}</div></div>`;
    }
    if (star) return `<div class="card-empty">${icon}<div class="ce-text">命中的装备将在这里显示</div></div>`;
    return `<div class="card-empty">${icon}<div class="ce-text">命中筛选方案的<b>传说装备</b><br>会在这里等待购买或跳过</div></div>`;
  }

  function paint(run) {
    if (!current(run) || run.email !== activeAccount) return;
    const { id, star, result, running, stopRequested } = run;
    const root = $((star ? "starshop-" : "shop-") + id);
    if (!root) return;
    const button = root.querySelector(star ? ".star-source-start" : ".shop-start");
    const stopping = running && stopRequested;
    button.disabled = stopping || (!running && buying(run));
    button.classList.toggle("task-stop-button", running);
    button.textContent = stopping ? "停止中…" : running ? "停止" : buying(run) ? "购买中…" : "▶ 开始刷新";

    const area = root.querySelector(".star-source-card-area");
    area.classList.toggle("has-results", !!result?.cards?.length);
    area.innerHTML = resultHTML(result, star);
    if (!result?.cards?.length) return;
    const prefix = star ? ".star-source-" : ".secret-shop-";
    const live = () => current(run) && run.email === activeAccount && run.result === result
      && root.isConnected && !activeAcc().removing && !activeAcc().refreshPending;
    const skip = area.querySelector(prefix + "skip");
    if (skip) {
      skip.disabled = stopping || buying(run);
      skip.onclick = () => {
        if (!live() || buying(run)) return;
        if (run.pending) settle(run, "skip");
        else if (!run.running) show(run, { kind: "stopped", total: run.round });
      };
    }
    area.querySelectorAll(prefix + "buy").forEach((button, position) => {
      if (stopping) button.disabled = true;
      button.onclick = () => {
        if (!live() || button.disabled || (run.running && !run.pending)) return;
        const card = result.cards[position];
        void buy(run, card, cardIndex(star, card, position));
      };
    });
  }

  function show(run, result) {
    run.result = result;
    paint(run);
  }

  async function buy(run, card, index) {
    const { email, star, tag, result } = run;
    if (result.cardStates[index]) return;
    result.cardStates[index] = "buying";
    if (run.running) run.status.progress(run.round, "购买装备");
    delete result.cardErrors[index];
    paint(run);
    try {
      const response = await request(run, star ? "/api/star-source/buy" : "/api/shop/buy", { index });
      if (!current(run)) return;
      if (response.cancelled) {
        delete result.cardStates[index];
        return;
      }
      if (response.ok) {
        result.cardStates[index] = "bought";
        const name = [card.setCN, card.slotCN].filter(Boolean).join("·") || "目标装备";
        logTo(email, tag + " 已购买 " + name, "ok");
      } else {
        delete result.cardStates[index];
        result.cardErrors[index] = response.detail || "购买失败";
        logTo(email, tag + " " + result.cardErrors[index], "err");
      }
    } catch (error) {
      if (!current(run)) return;
      const uncertain = error.name === "TimeoutError" || error.name === "TypeError" || error.httpStatus >= 500;
      if (uncertain) {
        run.stopRequested = true;
        result.cardStates[index] = "unknown";
      } else delete result.cardStates[index];
      result.cardErrors[index] = uncertain && error.name !== "TimeoutError"
        ? "购买结果未确认，请先核对商店状态" : error.message;
      const detail = error.networkError
        ? requestFailure("购买结果未确认", error) + "，请先核对商店状态"
        : "购买出错：" + result.cardErrors[index];
      logTo(email, tag + " " + filterEscape(detail), "err");
      trace(run, "error");
    } finally {
      if (current(run)) {
        // 支持同时购买多件，不能在第一笔返回后就允许下一轮覆盖当前货架。
        if (!buying(run)) {
          if (run.stopRequested) settle(run, "stop");
          else if (result.cards.every((c, i) => result.cardStates[cardIndex(star, c, i)] === "bought")) {
            settle(run, "bought");
          } else if (run.pending) run.status.progress(run.round, "等待选择");
        }
        paint(run);
      }
    }
  }

  function choose(run, cards, shelfId) {
    // 刷新过程中已点停止，仍展示本次命中的装备，但不进入等待。
    const decision = run.stopRequested ? Promise.resolve("stop") : new Promise(resolve => {
      run.pending = resolve;
    });
    if (run.pending) run.status.progress(run.round, "等待选择");
    show(run, { kind: "matched", round: run.round, cards, shelfId, cardStates: {}, cardErrors: {} });
    trace(run, "matched");
    return decision;
  }

  async function start(id, star, cfg) {
    const email = activeAccount;
    const account = ACCOUNTS[email];
    if (!account || account.removing || account.refreshPending) return;
    const runs = account.shopRuns ||= Object.create(null);
    if (runs[id]?.running || buying(runs[id])) return;
    const filter = star || cfg.legOn;
    const scheme = filter && EQUIP_FILTER_SCHEMES_DATA.find(item => item.id === cfg.schemeId);
    const tag = star ? "[星源商店刷新]" : "[秘密商店刷新(钻石)]";
    const run = runs[id] = {
      email, id, star, tag, epoch: account.inventoryTargetEpoch, revision: account.stateRevision,
      traceId: crypto.getRandomValues(new Uint32Array(1))[0].toString(16).padStart(8, "0"),
      seq: 0, requestSeq: 0, round: 0, running: false, stopRequested: false, pending: null, requests: new Set(),
    };
    if (filter && (!scheme || !starSourceSchemeCanMatch(scheme))) {
      const message = !scheme ? "请选择有效的筛选方案" : "当前方案尚未配置任何适用套装";
      show(run, { kind: "error", message });
      logTo(email, tag + " " + message, "warn");
      return;
    }
    const snapshot = scheme ? JSON.parse(JSON.stringify(scheme)) : null;
    const payload = star ? { scheme: snapshot }
      : { useGold: true, autoBuy: cfg.wantedIds, equipmentScheme: snapshot };
    const path = star ? "/api/star-source/refresh" : "/api/shop/reset";
    const total = clampCount(cfg.count);
    const gained = {};
    let completed = 0, skippedMatches = 0, purchasedMatches = 0, paused = false;
    run.running = true;
    run.status = taskLog.start(email, star ? "星源商店" : "秘密商店", total);
    try {
      trace(run, "start");
      logTo(email, tag + " 开始刷新：" + total + " 次" + (scheme ? "，方案“" + scheme.name + "”" : ""));
      if (star) {
        show(run, { kind: "querying" });
        const initial = await request(run, "/api/star-source/query");
        if (!current(run)) return;
        if (initial.cancelled) run.stopRequested = true;
        else if (!initial.ok) throw new Error("同步商店状态失败：" + (initial.error || "未知错误"));
      }
      for (let round = 1; round <= total && !run.stopRequested; round++) {
        await waitRequestDelayBetweenIterations(round, () => run.stopRequested);
        if (!current(run)) return;
        if (run.stopRequested) break;
        run.round = round;
        run.status.progress(round);
        show(run, { kind: "running", round, total });
        const response = await request(run, path, payload);
        if (!current(run)) return;
        if (response.cancelled) { run.stopRequested = true; break; }
        if (response.refreshed !== false) completed = round;
        if (!star) {
          addShopGain(gained, response.bought);
          for (const line of response.preBoughtLines || []) logTo(email, tag + " " + line, "ok");
        }
        if (!response.ok) throw new Error("第 " + round + " 次刷新失败：" + (response.error || "未知错误"));
        const buyErrors = response.buyErrors || [];
        const cards = (star ? response.matches : response.legendaryMatches) || [];
        for (const line of response.boughtLines || []) logTo(email, tag + " 第 " + round + " 次：" + line, "ok");
        const prefix = response.refreshed === false ? " 补购：" : " 第 " + round + " 次：";
        for (const line of buyErrors) logTo(email, tag + prefix + filterEscape(line), "err");
        if (!star && response.hold) {
          paused = true;
          run.stopRequested = true;
          logTo(email, tag + " " + filterEscape(response.hold.message), "warn");
        }
        if (cards.length) {
          if (!run.stopRequested) {
            logTo(email, tag + " 第 " + round + " 次命中 " + cards.length + " 件装备，等待选择", "ok");
          }
          const decision = await choose(run, cards, response.shelfId);
          if (!current(run)) return;
          if (run.stopRequested || decision === "stop") break;
          trace(run, decision);
          purchasedMatches += Object.values(run.result.cardStates).filter(s => s === "bought").length;
          if (decision === "skip") skippedMatches++;
          if (round < total && !buyErrors.length) {
            logTo(email, tag + (decision === "bought" ? " 本轮命中装备已全部购买，继续刷新" : " 已跳过本轮命中，继续刷新"));
            show(run, { kind: "running", round, total });
          }
        } else if (!star && !paused && !response.boughtLines?.length && !buyErrors.length) {
          logTo(email, tag + " 第 " + round + " 次：无目标道具");
        }
        // 暂停时仍保留同轮命中的装备供手动选择，不会自动继续扣钻。
        if (paused) break;
        if (buyErrors.length) throw new Error("有自动购买目标未购成，已停止刷新");
      }
      if (run.stopRequested) {
        if (!run.result?.cards?.length) show(run, { kind: "stopped", total: completed, paused });
      } else {
        show(run, { kind: "empty", total: completed, skippedMatches, purchasedMatches, equipmentEnabled: filter });
      }
    } catch (error) {
      if (!current(run)) return;
      const summary = run.round ? "第 " + run.round + " 次刷新中断" : "同步商店状态失败";
      const message = error.networkError ? requestFailure(summary, error) : error.message;
      show(run, { kind: "error", message });
      trace(run, "error");
    } finally {
      if (current(run)) {
        run.running = false;
        run.status.finish();
        settle(run, "stop");
        paint(run);
        trace(run, "end");
        const failed = run.result?.kind === "error";
        let text = failed ? run.result.message : run.stopRequested
          ? (paused ? "已暂停" : "已停止") + "，已完成 " + completed + " 次刷新" : "已完成 " + completed + " 次刷新";
        if (star && !failed && !run.stopRequested) {
          if (purchasedMatches) text += "，共购买 " + purchasedMatches + " 件命中装备";
          if (skippedMatches) text += "，共跳过 " + skippedMatches + " 轮命中装备";
          if (!purchasedMatches && !skippedMatches) text += "，未发现符合方案的装备";
        }
        const summary = !star && shopGainSummary(gained);
        logTo(email, tag + " " + filterEscape(text) + (summary ? "，" + summary : ""),
          failed ? "err" : run.stopRequested ? "warn" : "ok");
        if (!account.removing && !account.refreshPending) refreshAccountStatus(email);
      }
    }
  }

  function bind(root, id, star, onStart) {
    const account = activeAcc();
    root.querySelector(star ? ".star-source-start" : ".shop-start").onclick = () => {
      if (!account || activeAcc() !== account || !root.isConnected) return;
      const run = account.shopRuns?.[id];
      if (run?.running) stop(run, "stop");
      else onStart();
    };
    const run = account?.shopRuns?.[id];
    if (run) {
      paint(run);
      if (run.running || buying(run)) trace(run, "restore");
    }
  }

  return { bind, start, stopAll, dispose, resultHTML, observeWaiting };
})();
