"""发运签收工作流路由：装车、幂等签收、补装、退回重拣、关单核销与对账查询。

业务判断全部在 DeliveryWorkflowService 内完成，路由层只做参数解包和结果转译。
"""
from __future__ import annotations

from fastapi import APIRouter

from app.delivery_schemas import (
    CloseShipmentPayload,
    LoadBoxesPayload,
    ReceiptQuery,
    ReturnBoxesPayload,
    SignOffPayload,
)
from app.schemas import ActionResult
from app.services.delivery import delivery_service

router = APIRouter(prefix="/api/shipments", tags=["发运签收工作流"])


def _result(payload, message: str) -> ActionResult:
    return ActionResult(ok=payload is not None, message=message, entry=payload)


@router.post("/{shipment_id}/load", response_model=ActionResult)
def load_boxes(shipment_id: int, payload: LoadBoxesPayload) -> ActionResult:
    """扫码装车（含补装）：箱级原子扣减，重复扫描幂等。"""
    data, message = delivery_service.load_boxes(
        shipment_id,
        payload.box_codes,
        shift=payload.shift,
        operator=payload.operator,
        remark=payload.remark or "",
    )
    return _result(data, message)


@router.post("/{shipment_id}/signoff", response_model=ActionResult)
def sign_off(shipment_id: int, payload: SignOffPayload) -> ActionResult:
    """司机签收：request_id 幂等，重发/重复送达只回首次原回执。"""
    data, message = delivery_service.sign_off(
        shipment_id,
        payload.box_codes,
        payload.request_id,
        shift=payload.shift,
        driver=payload.driver,
        remark=payload.remark or "",
    )
    return _result(data, message)


@router.post("/receipt/query", response_model=ActionResult)
def query_receipt(payload: ReceiptQuery) -> ActionResult:
    """凭原 request_id 回查签收凭据。"""
    data, message = delivery_service.get_receipt(payload.request_id)
    return _result(data, message)


@router.post("/{shipment_id}/return", response_model=ActionResult)
def return_boxes(shipment_id: int, payload: ReturnBoxesPayload) -> ActionResult:
    """未装/未签收箱退回仓位重新拣货，写出库台账留痕。"""
    data, message = delivery_service.return_boxes(
        shipment_id,
        payload.box_codes,
        shift=payload.shift,
        operator=payload.operator,
        remark=payload.remark or "",
    )
    return _result(data, message)


@router.post("/{shipment_id}/close", response_model=ActionResult)
def close_shipment(shipment_id: int, payload: CloseShipmentPayload) -> ActionResult:
    """仓员凭可核对出库记录关单核销。"""
    data, message = delivery_service.close_shipment(
        shipment_id, shift=payload.shift, operator=payload.operator
    )
    return _result(data, message)


@router.get("/{shipment_id}/progress")
def shipment_progress(shipment_id: int) -> ActionResult:
    """跨班进度：已签箱、待完成箱、同仓位仍在库可装箱。"""
    data, message = delivery_service.shipment_progress(shipment_id)
    return _result(data, message)


@router.get("/ledger/outbound")
def outbound_ledger(shipment_id: int | None = None) -> ActionResult:
    """可核对出库台账（成品仓储视角，可按发运单过滤）。"""
    records, message = delivery_service.outbound_ledger(shipment_id)
    return ActionResult(ok=True, message=message, entry={"records": records})


@router.get("/warehouses/{warehouse_id}/stock")
def warehouse_stock(warehouse_id: int) -> ActionResult:
    """仓库库存对账：按状态/仓位统计实际扣减。"""
    data, message = delivery_service.warehouse_stock(warehouse_id)
    return _result(data, message)
