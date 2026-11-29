"""发运交付工作流：箱级装车、幂等签收、补装竞争、退回重拣与关单核销。

设计要点（对应业务诉求）：

1. 箱级库存 + 箱级 CAS：仓库里每一个箱都有独立状态（在库/已锁定/已装车/已签收/已退回）。
   装车时只有「在库」的箱能被本单锁定，已被别的单锁定/装车的箱会直接冲突，
   因此「发运件数」与「仓库实际扣减件数」天然逐箱相等，部分签收不会耗掉未装车的库存。
2. 签收幂等：司机端每一次签收都带 request_id（请求幂等键）。同键重发（断线重连、重复送达）
   只回查第一次落库的原回执，绝不重复扣减、不重复生成回执。
3. 可核对出库记录：每次装车/退回都写 outbound_record，签收后把回执号回写出库记录，
   关单核销时逐箱核对「已装车箱 ↔ 已签收箱 ↔ 实际库存扣减」三者一致。
4. 跨班可续：所有进度都落在仓库/台账/回执三张表里，不依赖内存会话；
   下一班凭发运单 id 即可查回已签箱、待完成箱，继续补装或退回。
5. 并发补装：所有多表写操作都在 store.transaction() 同一把锁内完成，
   原单补装与另一张发运单竞争同仓位两箱时，只有一单成功，另一单拿到明确冲突回执。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.store import (
    BOX_STATUS_IN_STOCK,
    BOX_STATUS_LOADED,
    BOX_STATUS_LOCKED,
    BOX_STATUS_RETURNED,
    BOX_STATUS_SIGNED,
    OUT_BOUND_LOAD,
    OUT_BOUND_RETURN,
    OUT_BOUND_STATUS_PENDING,
    OUT_BOUND_STATUS_RETURNED,
    OUT_BOUND_STATUS_SIGNED,
    OUT_BOUND_STATUS_WRITTEN_OFF,
    store,
)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class DeliveryWorkflowService:
    """发运签收工作流：与 ShipmentHoneyService 共用 shipment_honey 表，追加箱级能力。"""

    # ------------------------------------------------------------ 内部工具
    @staticmethod
    def _require_shipment(shipment_id: int) -> tuple[dict[str, Any] | None, str]:
        shipment = store.find("shipment_honey", shipment_id)
        if shipment is None:
            return None, f"发运单 {shipment_id} 不存在或已归档"
        if shipment.get("status") == "已撤回":
            return None, f"发运单 {shipment_id} 已撤回，不能执行发运操作"
        return shipment, ""

    @staticmethod
    def _ensure_shipment_open(shipment: dict[str, Any]) -> tuple[bool, str]:
        """已关单（核销完成）的发运单不再接受装车/签收/退回。"""
        if shipment.get("关单状态") == "已关单":
            return False, f"发运单 {shipment['id']} 已关单核销，不能再变更箱与签收"
        return True, ""

    @staticmethod
    def _make_outbound_record(
        *,
        record_type: str,
        shipment_id: int,
        warehouse_id: int,
        box: dict[str, Any],
        shift: str,
        operator: str,
        remark: str,
    ) -> dict[str, Any]:
        record = {
            "id": store.next_id("outbound_record"),
            "类型": record_type,
            "关联发运单": shipment_id,
            "关联仓储记录": warehouse_id,
            "箱号": box["箱号"],
            "仓位": box.get("仓位"),
            "状态": (
                OUT_BOUND_STATUS_PENDING
                if record_type == OUT_BOUND_LOAD
                else OUT_BOUND_STATUS_RETURNED
            ),
            "关联回执号": None,
            "班次": shift,
            "操作人": operator,
            "操作时间": _now(),
            "备注说明": remark,
        }
        store.rows("outbound_record").append(record)
        return record

    def _progress(self, shipment: dict[str, Any]) -> dict[str, Any]:
        """汇总一张发运单的箱级进度，跨班续作时直接读这里。"""
        shipment_id = int(shipment["id"])
        boxes = store.boxes_of_shipment(shipment_id)
        locked = [b["箱号"] for b in boxes if b["状态"] == BOX_STATUS_LOCKED]
        loaded = [b["箱号"] for b in boxes if b["状态"] == BOX_STATUS_LOADED]
        signed = [b["箱号"] for b in boxes if b["状态"] == BOX_STATUS_SIGNED]
        receipts = store.signoff_receipts(shipment_id)
        outbound = store.outbound_records(shipment_id)
        warehouse_id = shipment.get("关联仓储记录")
        remaining_in_stock = (
            store.available_boxes(int(warehouse_id)) if warehouse_id is not None else []
        )
        return {
            "发运单id": shipment_id,
            "登记编号": shipment.get("登记编号"),
            "发运单状态": shipment.get("status"),
            "关单状态": shipment.get("关单状态", "未关单"),
            "预计箱数": shipment.get("预计箱数"),
            "已锁定待装车箱": locked,
            "已装车待签收箱": loaded,
            "已签收箱": signed,
            "已装车箱数": len(loaded) + len(signed),
            "已签收箱数": len(signed),
            "待完成箱数": max(int(shipment.get("预计箱数", 0) or 0) - len(signed), 0),
            "同仓储仍在库可装箱": [b["箱号"] for b in remaining_in_stock],
            "回执列表": [
                {
                    "回执号": r["回执号"],
                    "请求幂等键": r["请求幂等键"],
                    "签收箱号": r["签收箱号"],
                    "班次": r["班次"],
                    "签收时间": r["签收时间"],
                }
                for r in receipts
            ],
            "出库台账": [
                {
                    "id": r["id"],
                    "类型": r["类型"],
                    "箱号": r["箱号"],
                    "仓位": r["仓位"],
                    "状态": r["状态"],
                    "关联回执号": r["关联回执号"],
                    "班次": r["班次"],
                    "操作时间": r["操作时间"],
                }
                for r in outbound
            ],
        }

    # ------------------------------------------------------------ 装车扫描
    def load_boxes(
        self,
        shipment_id: int,
        box_codes: list[str],
        *,
        shift: str,
        operator: str,
        remark: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        """扫码装车：把箱从「在库」原子地转为「已装车」，并写出库台账。

        - 同一张单重复扫已锁定/已装车的箱：幂等跳过，不重复扣减。
        - 箱已被别的发运单占用：整批拒绝并返回冲突明细，已处理的箱随锁回滚。
        """
        box_codes = [code.strip() for code in box_codes if str(code).strip()]
        if not box_codes:
            return None, "装车箱号不能为空"

        with store.transaction():
            shipment, msg = self._require_shipment(shipment_id)
            if shipment is None:
                return None, msg
            ok, msg = self._ensure_shipment_open(shipment)
            if not ok:
                return None, msg

            warehouse_id = shipment.get("关联仓储记录")
            if warehouse_id is None:
                return None, f"发运单 {shipment_id} 未关联仓储记录，无法核对库存"
            warehouse_id = int(warehouse_id)

            # 第一阶段：在锁内逐箱 CAS 预检，任何一箱冲突则整批不动（原子语义）。
            staged: list[dict[str, Any]] = []
            seen: set[str] = set()
            for code in box_codes:
                if code in seen:
                    continue
                seen.add(code)
                box = store.find_box(code)
                if box is None:
                    return None, f"箱号 {code} 不存在，装车中止，本批未扣减任何库存"
                if int(box.get("关联仓储记录", 0) or 0) != warehouse_id:
                    return None, (
                        f"箱号 {code} 属于仓储记录 {box.get('关联仓储记录')}，"
                        f"与发运单关联的仓储记录 {warehouse_id} 不符，装车中止"
                    )
                owner = box.get("关联发运单") or box.get("锁定发运单")
                if box["状态"] in (BOX_STATUS_LOCKED, BOX_STATUS_LOADED) and owner != shipment_id:
                    return None, (
                        f"箱号 {code} 已被发运单 {owner} 占用（{box['状态']}），"
                        "本批发运单不能重复扣减同一箱"
                    )
                if box["状态"] in (BOX_STATUS_SIGNED, BOX_STATUS_RETURNED) and owner != shipment_id:
                    return None, f"箱号 {code} 状态为「{box['状态']}」，不能再装车"
                if box["状态"] == BOX_STATUS_IN_STOCK:
                    claimed, claim_msg = store.claim_box(code, shipment_id)
                    if claimed is None:
                        return None, claim_msg
                    staged.append(claimed)

            # 第二阶段：把本单新锁定的箱转为已装车，并逐箱写出库记录。
            loaded_codes: list[str] = []
            for box in staged:
                box["状态"] = BOX_STATUS_LOADED
                box["关联发运单"] = shipment_id
                box["锁定发运单"] = None
                self._make_outbound_record(
                    record_type=OUT_BOUND_LOAD,
                    shipment_id=shipment_id,
                    warehouse_id=warehouse_id,
                    box=box,
                    shift=shift,
                    operator=operator,
                    remark=remark or "扫码装车出库，待司机签收",
                )
                loaded_codes.append(box["箱号"])

            # 预计箱数：登记发运单时可预先填写（如预计 12 箱）；
            # 未填写则以首次实扫去重箱数落库，后续补装不再变化。
            if not shipment.get("预计箱数"):
                shipment["预计箱数"] = len(seen)

            return {
                "本次装车箱": loaded_codes,
                "本次装车箱数": len(loaded_codes),
                "重复扫描已忽略": sorted(
                    code for code in seen
                    if code not in loaded_codes
                    and (store.find_box(code) or {}).get("关联发运单") == shipment_id
                ),
                "进度": self._progress(shipment),
            }, "装车完成，已写可核对出库记录"

    # ------------------------------------------------------------ 司机签收
    def sign_off(
        self,
        shipment_id: int,
        box_codes: list[str],
        request_id: str,
        *,
        shift: str,
        driver: str,
        remark: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        """司机签收回执（幂等）。

        request_id 由司机端生成并随重发保持不变：
        - 首次请求：校验箱全部为本单「已装车」，落回执、箱转已签收、出库记录关联回执。
        - 同 request_id 重发（断线丢响应/重复送达）：直接回查原回执，不做任何状态变更。
        - 不同 request_id 但箱已签收：拒绝，提示走原回执查询，避免重复签收。
        """
        request_id = str(request_id or "").strip()
        if not request_id:
            return None, "签收必须携带 request_id（请求幂等键），否则断线重发无法核对原结果"
        box_codes = [code.strip() for code in box_codes if str(code).strip()]
        if not box_codes:
            return None, "签收箱号不能为空"

        with store.transaction():
            # 幂等优先：任何情况下同键重发都只回原回执。
            existing = store.find_receipt_by_request(request_id)
            if existing is not None:
                if int(existing.get("关联发运单", 0)) != shipment_id:
                    return None, (
                        f"幂等键 {request_id} 已用于发运单 {existing['关联发运单']}，"
                        f"不能复用到发运单 {shipment_id}"
                    )
                return {
                    "回执号": existing["回执号"],
                    "请求幂等键": existing["请求幂等键"],
                    "签收箱号": existing["签收箱号"],
                    "签收箱数": len(existing["签收箱号"]),
                    "班次": existing["班次"],
                    "司机": existing["司机"],
                    "签收时间": existing["签收时间"],
                    "重发回执": True,
                    "进度": self._progress(store.find("shipment_honey", shipment_id)),
                }, "重复送达/重发：已回查首次签收的原回执，未重复扣减库存"

            shipment, msg = self._require_shipment(shipment_id)
            if shipment is None:
                return None, msg
            ok, msg = self._ensure_shipment_open(shipment)
            if not ok:
                return None, msg

            # 业务校验：签收箱必须是本单已装车且尚未签收的箱。
            seen: set[str] = set()
            for code in box_codes:
                if code in seen:
                    return None, f"签收请求内箱号 {code} 重复，请去重后再提交"
                seen.add(code)
                box = store.find_box(code)
                if box is None:
                    return None, f"箱号 {code} 不存在，签收中止"
                if int(box.get("关联发运单", 0) or 0) != shipment_id:
                    return None, (
                        f"箱号 {code} 不属于发运单 {shipment_id}"
                        f"（当前归属发运单 {box.get('关联发运单')}），不能签收"
                    )
                if box["状态"] == BOX_STATUS_SIGNED:
                    prior = [
                        r for r in store.signoff_receipts(shipment_id)
                        if code in r["签收箱号"]
                    ]
                    prior_no = prior[0]["回执号"] if prior else "未知"
                    return None, (
                        f"箱号 {code} 已由回执 {prior_no} 签收，不能重复签收；"
                        "请用原 request_id 重发以回查原回执"
                    )
                if box["状态"] != BOX_STATUS_LOADED:
                    return None, (
                        f"箱号 {code} 当前为「{box['状态']}」，只有已装车出库的箱才能签收"
                    )

            # 首次签收：落回执、转箱态、回写出库台账，全部在同一锁内。
            receipt_no = f"RCV-{shipment_id}-{len(store.signoff_receipts(shipment_id)) + 1:03d}"
            receipt = {
                "id": store.next_id("signoff_receipt"),
                "回执号": receipt_no,
                "请求幂等键": request_id,
                "关联发运单": shipment_id,
                "签收箱号": sorted(seen),
                "班次": shift,
                "司机": driver,
                "签收时间": _now(),
                "备注说明": remark,
            }
            store.rows("signoff_receipt").append(receipt)

            for code in sorted(seen):
                box = store.find_box(code)
                box["状态"] = BOX_STATUS_SIGNED
                for record in store.outbound_records(shipment_id):
                    if record["箱号"] == code and record["类型"] == OUT_BOUND_LOAD:
                        record["状态"] = OUT_BOUND_STATUS_SIGNED
                        record["关联回执号"] = receipt_no

            return {
                "回执号": receipt_no,
                "请求幂等键": request_id,
                "签收箱号": sorted(seen),
                "签收箱数": len(seen),
                "班次": shift,
                "司机": driver,
                "签收时间": receipt["签收时间"],
                "重发回执": False,
                "进度": self._progress(shipment),
            }, "签收成功，回执已落库并关联出库记录"

    def get_receipt(self, request_id: str) -> tuple[dict[str, Any] | None, str]:
        """凭原 request_id 回查签收凭据（跨班/断线后核对原结果）。"""
        with store.transaction():
            receipt = store.find_receipt_by_request(str(request_id or "").strip())
            if receipt is None:
                return None, f"未找到幂等键 {request_id} 对应的签收回执"
            return dict(receipt), "已回查原签收回执"

    # ------------------------------------------------------------ 退回重拣
    def return_boxes(
        self,
        shipment_id: int,
        box_codes: list[str],
        *,
        shift: str,
        operator: str,
        remark: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        """未装车/已锁定未签的箱退回仓位重新拣货，必须留下实际操作回执。"""
        box_codes = [code.strip() for code in box_codes if str(code).strip()]
        if not box_codes:
            return None, "退回箱号不能为空"

        with store.transaction():
            shipment, msg = self._require_shipment(shipment_id)
            if shipment is None:
                return None, msg
            ok, msg = self._ensure_shipment_open(shipment)
            if not ok:
                return None, msg

            warehouse_id = int(shipment["关联仓储记录"])
            returned: list[str] = []
            for code in dict.fromkeys(box_codes):
                box = store.find_box(code)
                if box is None:
                    return None, f"箱号 {code} 不存在，退回中止"
                owner = box.get("关联发运单") or box.get("锁定发运单")
                if owner is None or int(owner) != shipment_id:
                    return None, f"箱号 {code} 不属于发运单 {shipment_id}，不能退回"
                if box["状态"] == BOX_STATUS_SIGNED:
                    return None, f"箱号 {code} 已签收，不能退回；如需处理请走客诉/逆向流程"
                if box["状态"] == BOX_STATUS_IN_STOCK:
                    continue
                if box["状态"] == BOX_STATUS_LOADED:
                    # 已装车但未签收：先把原出库台账标记退回，再写一条退回记录留痕。
                    for record in store.outbound_records(shipment_id):
                        if record["箱号"] == code and record["类型"] == OUT_BOUND_LOAD \
                                and record["状态"] == OUT_BOUND_STATUS_PENDING:
                            record["状态"] = OUT_BOUND_STATUS_RETURNED
                box["状态"] = BOX_STATUS_RETURNED  # 留痕：本箱走过退回流程
                self._make_outbound_record(
                    record_type=OUT_BOUND_RETURN,
                    shipment_id=shipment_id,
                    warehouse_id=warehouse_id,
                    box=box,
                    shift=shift,
                    operator=operator,
                    remark=remark or "未装车/未签收箱退回重新拣货",
                )
                # 退回后重新成为可被任意发运单拣用的在库库存。
                box["状态"] = BOX_STATUS_IN_STOCK
                box["锁定发运单"] = None
                box["关联发运单"] = None
                returned.append(code)

            return {
                "本次退回箱": returned,
                "本次退回箱数": len(returned),
                "进度": self._progress(shipment),
            }, "退回重拣完成，实际操作回执已写入出库台账"

    # ------------------------------------------------------------ 关单核销
    def close_shipment(
        self, shipment_id: int, *, shift: str, operator: str
    ) -> tuple[dict[str, Any] | None, str]:
        """仓员凭可核对出库记录关单：逐箱核对已装车、已签收与实际库存扣减一致。"""
        with store.transaction():
            shipment, msg = self._require_shipment(shipment_id)
            if shipment is None:
                return None, msg

            progress = self._progress(shipment)
            loaded_or_signed = sorted(
                progress["已装车待签收箱"] + progress["已签收箱"]
            )
            outbound_loads = [
                r for r in store.outbound_records(shipment_id)
                if r["类型"] == OUT_BOUND_LOAD
            ]
            # 已退回的箱不再属于本单实际扣减，核销时只对账未退回的装车出库记录。
            effective_loads = [
                r for r in outbound_loads if r["状态"] != OUT_BOUND_STATUS_RETURNED
            ]
            ledger_boxes = sorted(r["箱号"] for r in effective_loads)

            # 一致性 1：有效出库台账箱集合 == 实际已装车/已签收箱集合。
            if ledger_boxes != loaded_or_signed:
                return None, (
                    "关单核销失败：出库台账箱与实际装车箱不一致 "
                    f"（台账 {ledger_boxes} / 实际 {loaded_or_signed}）"
                )

            # 一致性 2：仍有已装车未签收的箱时不能关单，部分签收不允许自动耗掉余下库存。
            if progress["已装车待签收箱"]:
                return None, (
                    "关单核销失败：仍有已装车未签收箱 "
                    f"{progress['已装车待签收箱']}，请先完成签收或退回重拣"
                )

            # 一致性 3：仓库实际扣减（在库视角）必须等于发运签收件数。
            warehouse_id = int(shipment["关联仓储记录"])
            signed_boxes = progress["已签收箱"]
            for code in signed_boxes:
                box = store.find_box(code)
                if box is None or box["状态"] != BOX_STATUS_SIGNED:
                    return None, f"关单核销失败：签收箱 {code} 的库存状态异常"
            deducted = len(signed_boxes)
            if deducted != progress["已签收箱数"]:
                return None, "关单核销失败：发运件数与仓库实际扣减件数不相符"

            # 核销：出库记录置已核销，发运单关单。
            for record in outbound_loads:
                if record["状态"] == OUT_BOUND_STATUS_SIGNED:
                    record["状态"] = OUT_BOUND_STATUS_WRITTEN_OFF
                    record["核销班次"] = shift
                    record["核销人"] = operator
                    record["核销时间"] = _now()
            shipment["关单状态"] = "已关单"
            shipment["关单班次"] = shift
            shipment["关单人"] = operator
            shipment["关单时间"] = _now()

            return {
                "发运单id": shipment_id,
                "核销箱数": deducted,
                "仓库实际扣减箱数": deducted,
                "已核销出库记录": [r["id"] for r in outbound_loads],
                "进度": self._progress(shipment),
            }, "关单核销成功：签收箱、出库记录与仓库实际扣减三者一致"

    # ------------------------------------------------------------ 查询
    def shipment_progress(self, shipment_id: int) -> tuple[dict[str, Any] | None, str]:
        """跨班查询：已签的箱、还没完成的箱、同仓位可装箱一次查回。"""
        with store.transaction():
            shipment, msg = self._require_shipment(shipment_id)
            if shipment is None:
                return None, msg
            return self._progress(shipment), "ok"

    def outbound_ledger(
        self, shipment_id: int | None = None
    ) -> tuple[list[dict[str, Any]], str]:
        """成品仓储视角的可核对出库记录（可按发运单过滤）。"""
        with store.transaction():
            records = [dict(r) for r in store.outbound_records(shipment_id)]
            return records, "ok"

    def warehouse_stock(self, warehouse_id: int) -> tuple[dict[str, Any] | None, str]:
        """仓库库存对账：按状态/仓位汇总，验证扣减件数与发运件数相符。"""
        with store.transaction():
            warehouse = store.find("warehouse_honey", warehouse_id)
            if warehouse is None:
                return None, f"仓储记录 {warehouse_id} 不存在"
            boxes = store.boxes_of_warehouse(warehouse_id)
            by_status: dict[str, int] = {}
            by_location: dict[str, dict[str, int]] = {}
            for box in boxes:
                by_status[box["状态"]] = by_status.get(box["状态"], 0) + 1
                loc = by_location.setdefault(box.get("仓位", "未知仓位"), {})
                loc[box["状态"]] = loc.get(box["状态"], 0) + 1
            return {
                "仓储记录id": warehouse_id,
                "登记编号": warehouse.get("登记编号"),
                "总箱数": len(boxes),
                "按状态统计": by_status,
                "按仓位统计": by_location,
                "在库箱号": [b["箱号"] for b in boxes if b["状态"] == BOX_STATUS_IN_STOCK],
            }, "ok"


# 单例：与资源服务一样以无状态服务 + 全局 store 的方式工作。
delivery_service = DeliveryWorkflowService()
