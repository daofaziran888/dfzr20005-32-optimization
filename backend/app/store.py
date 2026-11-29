"""内存数据仓库：给每个业务模块准备一份可筛选、可流转的示例数据。

真实项目里这里会换成数据库访问层；当前实现只依赖标准库，保证克隆下来就能起。

发运/出库相关的箱级库存（warehouse_box）、出库台账（outbound_record）和
司机签收回执（signoff_receipt）也放在这里。所有写操作统一走 :meth:`Store.transaction`
持有的可重入锁，保证并发补装时同一仓位的同一批箱只会被一张发运单赢走。
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Iterator

from app.seed import SEED_ROWS

# 箱级库存状态：在库 -> 已锁定(预留给某张单) -> 已装车(已出库待签收) -> 已签收(完成)
#                                          \-> 已退回(释放回在库或退回重拣)
BOX_STATUS_IN_STOCK = "在库"
BOX_STATUS_LOCKED = "已锁定"
BOX_STATUS_LOADED = "已装车"
BOX_STATUS_SIGNED = "已签收"
BOX_STATUS_RETURNED = "已退回"

# 出库台账记录类型与状态
OUT_BOUND_LOAD = "装车出库"
OUT_BOUND_RETURN = "退回重拣"
OUT_BOUND_STATUS_PENDING = "待签收"
OUT_BOUND_STATUS_SIGNED = "已签收"
OUT_BOUND_STATUS_RETURNED = "已退回"
OUT_BOUND_STATUS_WRITTEN_OFF = "已核销"


class Store:
    def __init__(self) -> None:
        self._tables: dict[str, list[dict[str, Any]]] = {
            name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()
        }
        # 全局可重入锁：同一线程内「装车 -> 出库台账 -> 签收」可嵌套调用，
        # 不同线程（两张发运单并发补装同一批箱）之间互斥。
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 锁
    @contextmanager
    def transaction(self) -> Iterator[None]:
        """统一的事务边界：领域服务内所有多表写操作都在锁内完成，保证原子性。"""
        with self._lock:
            yield

    # --------------------------------------------------------------- 通用表
    def module_names(self) -> list[str]:
        return sorted(self._tables)

    def rows(self, module: str) -> list[dict[str, Any]]:
        return self._tables.setdefault(module, [])

    def find(self, module: str, entry_id: int) -> dict[str, Any] | None:
        for row in self.rows(module):
            if int(row.get("id", 0)) == entry_id:
                return row
        return None

    def find_by_field(self, module: str, field: str, value: Any) -> list[dict[str, Any]]:
        """查找指定模块中字段匹配的所有记录。"""
        results = []
        for row in self.rows(module):
            if str(row.get(field, "")) == str(value):
                results.append(row)
        return results

    def next_id(self, module: str) -> int:
        rows = self.rows(module)
        return max((int(row.get("id", 0)) for row in rows), default=0) + 1

    def exists(self, module: str, entry_id: int) -> bool:
        """检查记录是否存在且未被撤回。"""
        entry = self.find(module, entry_id)
        return entry is not None and entry.get("status") != "已撤回"

    def exists_confirmed(self, module: str, entry_id: int) -> bool:
        """检查记录是否存在且已确认。"""
        entry = self.find(module, entry_id)
        return entry is not None and entry.get("status") == "已确认"

    def get_confirmed_ids(self, module: str) -> set[int]:
        """获取模块中所有已确认记录的ID集合。"""
        return {
            int(row["id"]) for row in self.rows(module)
            if row.get("status") == "已确认"
        }

    def get_active_treatments(self, module: str, colony_id: int) -> list[dict[str, Any]]:
        """获取指定蜂群的有效病害防治记录（休药期内）。"""
        from datetime import date, datetime
        today = date.today()
        active = []
        for row in self.rows(module):
            if row.get("status") != "已确认":
                continue
            linked_colony = row.get("关联蜂群")
            if linked_colony is not None and int(linked_colony) != colony_id:
                continue
            withdrawal_str = row.get("休药期限")
            if withdrawal_str:
                try:
                    withdrawal_date = datetime.strptime(withdrawal_str, "%Y-%m-%d").date()
                    if withdrawal_date >= today:
                        active.append(row)
                except (ValueError, TypeError):
                    pass
        return active

    # ----------------------------------------------------- 箱级库存（发运域）
    def find_box(self, box_code: str) -> dict[str, Any] | None:
        for box in self.rows("warehouse_box"):
            if box.get("箱号") == box_code:
                return box
        return None

    def boxes_of_warehouse(self, warehouse_id: int) -> list[dict[str, Any]]:
        return [
            box for box in self.rows("warehouse_box")
            if int(box.get("关联仓储记录", 0)) == warehouse_id
        ]

    def available_boxes(self, warehouse_id: int, location: str | None = None) -> list[dict[str, Any]]:
        """可被任一发运单装车的箱：必须仍在库；已锁定/已装车的箱不会再被第二张单看到。"""
        result = []
        for box in self.boxes_of_warehouse(warehouse_id):
            if box.get("状态") != BOX_STATUS_IN_STOCK:
                continue
            if location is not None and box.get("仓位") != location:
                continue
            result.append(box)
        return result

    def claim_box(self, box_code: str, shipment_id: int) -> tuple[dict[str, Any] | None, str]:
        """箱级 CAS：只有仍在库的箱才能被锁定给指定发运单。

        并发补装同一批箱时，只有一个线程能把状态从「在库」改走，其余线程拿到冲突原因。
        必须在 transaction 锁内调用。
        """
        box = self.find_box(box_code)
        if box is None:
            return None, f"箱号 {box_code} 不存在"
        current = box.get("状态")
        if current == BOX_STATUS_LOCKED and int(box.get("锁定发运单", 0) or 0) == shipment_id:
            return box, ""  # 同一张单重复扫描，幂等返回
        if current == BOX_STATUS_LOADED and int(box.get("关联发运单", 0) or 0) == shipment_id:
            return box, ""  # 同一张单已装车，重复扫描幂等返回
        if current != BOX_STATUS_IN_STOCK:
            owner = box.get("关联发运单") or box.get("锁定发运单")
            return None, f"箱号 {box_code} 当前为「{current}」，已被发运单 {owner} 占用，不能重复扣减"
        box["状态"] = BOX_STATUS_LOCKED
        box["锁定发运单"] = shipment_id
        return box, ""

    def release_box(self, box_code: str, shipment_id: int) -> tuple[dict[str, Any] | None, str]:
        """释放本单锁定但未装车的箱（退回重拣）。必须在 transaction 锁内调用。"""
        box = self.find_box(box_code)
        if box is None:
            return None, f"箱号 {box_code} 不存在"
        if box.get("状态") == BOX_STATUS_IN_STOCK:
            return box, ""
        owner = box.get("关联发运单") or box.get("锁定发运单")
        if owner is not None and int(owner) != shipment_id:
            return None, f"箱号 {box_code} 不属于发运单 {shipment_id}，无权释放"
        box["状态"] = BOX_STATUS_IN_STOCK
        box["锁定发运单"] = None
        box["关联发运单"] = None
        return box, ""

    def boxes_of_shipment(self, shipment_id: int) -> list[dict[str, Any]]:
        """一张发运单当前持有的全部箱（已锁定 + 已装车 + 已签收）。"""
        return [
            box for box in self.rows("warehouse_box")
            if int(box.get("关联发运单", 0) or box.get("锁定发运单", 0) or 0) == shipment_id
        ]

    # ----------------------------------------------------------- 出库/签收台账
    def outbound_records(self, shipment_id: int | None = None) -> list[dict[str, Any]]:
        rows = self.rows("outbound_record")
        if shipment_id is None:
            return rows
        return [r for r in rows if int(r.get("关联发运单", 0)) == shipment_id]

    def signoff_receipts(self, shipment_id: int | None = None) -> list[dict[str, Any]]:
        rows = self.rows("signoff_receipt")
        if shipment_id is None:
            return rows
        return [r for r in rows if int(r.get("关联发运单", 0)) == shipment_id]

    def find_receipt_by_request(self, request_id: str) -> dict[str, Any] | None:
        for receipt in self.rows("signoff_receipt"):
            if receipt.get("请求幂等键") == request_id:
                return receipt
        return None

    # ----------------------------------------------------------------- 概览
    def overview(self) -> dict[str, object]:
        modules: list[dict[str, object]] = []
        for name in self.module_names():
            rows = self.rows(name)
            modules.append({
                "name": name,
                "created": len(rows),
                "pending": sum(1 for row in rows if row.get("pending")),
                "abnormal": sum(1 for row in rows if row.get("abnormal")),
            })
        cards = [
            {"label": "业务模块", "value": len(modules)},
            {"label": "今日新增", "value": sum(int(item["created"]) for item in modules)},
            {"label": "待处理", "value": sum(int(item["pending"]) for item in modules)},
            {"label": "异常量", "value": sum(int(item["abnormal"]) for item in modules)},
        ]
        return {"cards": cards, "modules": modules}


store = Store()
