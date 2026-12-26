"""账号锁的运行状态。只记录持锁者和等待者，不参与调度。"""
from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar


class WaitCancelled(Exception):
    """取消尚未取得账号锁的操作。已开始的操作仍需等待结果。"""


class TaskState:
    def __init__(self):
        # 读状态、请求取消都不能等待长时间的战斗或网络操作。
        self.guard = threading.Lock()
        self.active = None
        self.waiting = set()
        self.stage_events = set()
        # 停止请求可能先于对应的操作到达本地 HTTP 服务。
        self.cancelled = deque(maxlen=256)

    def cancel(self, request_ids):
        with self.guard:
            self.cancelled.extend(request_ids)

    @contextmanager
    def stage_batch(self, event):
        with self.guard:
            self.stage_events.add(event)
        try:
            yield
        finally:
            with self.guard:
                self.stage_events.discard(event)

    def stop_stage_batches(self):
        """重登或下线时唤醒旧会话中的关间等待。"""
        with self.guard:
            for event in self.stage_events:
                event.set()

    def has_waiters(self):
        with self.guard:
            return bool(self.waiting)

    def snapshot(self):
        with self.guard:
            if not self.active and not self.waiting:
                return None
            row = dict(self.active or {})
            if self.active:
                row["elapsedMs"] = int((time.monotonic() - row.pop("started")) * 1000)
            row["waiting"] = len(self.waiting)
            row["waitingIds"] = [key for key in self.waiting if isinstance(key, str)]
            return row


_current = ContextVar("account_task", default=None)
# 本地请求失去接收端时，只撤回还在等锁的操作，已发出的消费仍须处理结果。
request_abandoned = ContextVar("request_abandoned", default=None)


def task_step(step="", *, name=None, stage=None):
    """只更新当前操作的描述。切换批次内的任务时才重新计时。"""
    current = _current.get()
    if current is None:
        return
    state, row = current
    with state.guard:
        if name is not None and name != row["name"]:
            row.update(name=name, stage="", started=time.monotonic())
        if stage is not None:
            row["stage"] = stage
        row["step"] = step


@contextmanager
def _acquire(lock, blocking, check):
    if blocking and (not check or not hasattr(lock, "acquire")):
        with lock:
            yield True
        return
    if not blocking:
        if not lock.acquire(blocking=False):
            yield False
            return
    else:
        while not lock.acquire(timeout=0.2):
            check()
    try:
        yield True
    finally:
        lock.release()


def state_for(account):
    state = getattr(account, "task_state", None)
    if state is None:
        state = vars(account).setdefault("task_state", TaskState())
    return state


@contextmanager
def account_task(account, name, stage="", *, blocking=True, check=None, request_id=None):
    """沿用原账号锁。可中止的操作等待期间轮询取消信号，持锁后再确认一次。"""
    state = state_for(account)
    key = request_id or object()

    def check_wait():
        if check:
            check()
        if request_id:
            with state.guard:
                if key in state.cancelled:
                    raise WaitCancelled()

    with state.guard:
        if blocking:
            state.waiting.add(key)
    try:
        with _acquire(account.lock, blocking, check_wait if check or request_id else None) as acquired:
            if not acquired:
                yield False
                return
            if check:
                check()
            with state.guard:
                state.waiting.discard(key)
                if request_id and key in state.cancelled:
                    raise WaitCancelled()
                row = dict(name=name, stage=stage, step="", started=time.monotonic())
                state.active = row
            token = _current.set((state, row))
            try:
                yield True
            finally:
                _current.reset(token)
                with state.guard:
                    state.active = None
    finally:
        with state.guard:
            state.waiting.discard(key)
