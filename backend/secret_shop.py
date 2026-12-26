"""同一账号的免费、钻石商店共用一份待购记录。写入均在账号锁内完成。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from uuid import uuid4

from . import runtime_data as resources


def gold_balance(state: dict) -> int | None:
    for item in ((state or {}).get("ItemContainer") or {}).get("Items") or []:
        if str(item.get("StaticID")) == "1" and item.get("Count") is not None:
            return int(item["Count"])
    return None


@resources.cached
def _prices() -> dict:
    # 旧版已下载的限购表没有价格，资源更新前用随应用分发的同一张表。
    path = "backend/commodity_catalog.json"
    catalog = resources.read_json(path, {}).get("commodities", {})
    if "price" not in catalog.get("SecretShop2", {}):
        catalog = resources.Snapshot().read(path, {}).get("commodities", {})
    return {key: row["price"] for key, row in catalog.items()
            if row.get("store") == "SecretShop" and row.get("currency") == "1"
            and isinstance(row.get("price"), int) and row["price"] > 0}


def gold_price(record: dict) -> int | None:
    return _prices().get(record.get("StaticID"))


def _oid(value):
    return value.get("$oid") if isinstance(value, dict) else value


def slot_key(record: dict, index: int) -> tuple:
    """服务器复用同一档的 _id，不能让上一轮的跳过决定跨货架生效。"""
    stamp = record.get("LastResetTime")
    drop = ((record.get("DropResult") or {}).get("Items") or [{}])[0]
    goods = drop.get("Item") or drop.get("Equipment") or {}
    return (_oid(record.get("_id")) or index, stamp.get("$date") if isinstance(stamp, dict) else stamp,
            record.get("StaticID"), goods.get("StaticID"), goods.get("Count"), _oid(goods.get("_id")))


@dataclass(frozen=True)
class Pending:
    key: tuple
    source: str
    sid: str | None  # 装备没有道具 ID，只允许自动购买模式补买。
    label: str
    price: int | None
    reason: str
    rejected_at: int | None = None

    def affordable(self, gold: int | None) -> bool:
        if self.reason != "gold" or gold is None:
            return False
        return (gold >= (self.price or 1)
                and (self.rejected_at is None or gold > self.rejected_at))


class ShopGuard:
    def __init__(self):
        self._hold = (None, ())
        self.skipped = set()

    @property
    def pending(self) -> tuple[Pending, ...]:
        return self._hold[1]

    def _publish(self, items):
        # 状态接口不占账号锁，令牌和内容一起替换。旧页面不能跳过另一批待购商品。
        items = tuple(items)
        if self.pending != items:
            self._hold = (uuid4().hex if items else None, items)

    def retain(self, item: Pending):
        if item not in self.pending:
            self._publish([p for p in self.pending if p.key != item.key] + [item])

    def purchased(self, key):
        # 个别成功回包只有产出而没有 CommodityRecord，同一货架不能再买同一档。
        self.skipped.add(key)
        self._publish(p for p in self.pending if p.key != key)

    def refresh(self):
        self._publish(())
        self.skipped.clear()

    def reconcile(self, records, *, login=False):
        available = {slot_key(rec, i) for i, rec in enumerate(records) if not rec.get("BuyCount")}
        self.skipped.intersection_update(available)
        # 只有全量快照能核实失去响应的购买。售罄即移除，仍在售时允许重试。
        self._publish(replace(p, reason="retry", rejected_at=None)
                      if login and (p.reason != "gold" or p.rejected_at is not None) else p
                      for p in self.pending if p.key in available)

    def deselect(self, source, wanted, equipment_keys=()):
        def keep(item):
            if item.source != source:
                return True
            return item.sid in wanted if item.sid is not None else item.key in equipment_keys

        self._publish(p for p in self.pending if keep(p))

    def release(self, token, wanted=None) -> bool:
        if not token or token != self._hold[0]:
            return False
        if wanted is None:
            self.skipped.update(p.key for p in self.pending)
            self._publish(())
        else:
            self.deselect("manual", wanted)
        return True

    def auto_ready(self, state, wanted, auto_equipment):
        gold = gold_balance(state)
        for item in self.pending:
            selected = item.sid in wanted if item.sid is not None else auto_equipment
            if not selected:
                if item.source == "auto":
                    return True  # 在账号锁内解除已取消勾选的待购项。
            elif item.reason == "retry" or item.affordable(gold):
                return True
        return False

    def view(self, state):
        token, items = self._hold
        if not items:
            return None
        names = "、".join(p.label for p in items)
        total = sum(p.price for p in items) if all(p.price for p in items) else None
        gold = gold_balance(state)
        reason = ""
        if any(p.reason == "unknown" for p in items):
            note = "购买结果未确认，请重新登录核对"
        elif any(p.reason == "rejected" for p in items):
            note = "购买失败，请核对后再试"
        elif total and gold is not None and gold < total:
            reason = "金币不足，"
            note = f"需 {total:,} 金币，还差 {total - gold:,}"
        elif any(p.reason == "gold" and not p.affordable(gold) for p in items):
            note = "金币不足，等待补购"
        else:
            note = "等待补购"
        message = f"{reason}已保留{names}，{note}，暂停刷新"
        return {"id": token, "names": names, "note": note, "message": message,
                "manualIds": [p.sid for p in items if p.source == "manual" and p.sid]}
