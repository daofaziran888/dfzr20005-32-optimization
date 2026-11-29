"""发运签收工作流接口契约。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class LoadBoxesPayload(BaseModel):
    box_codes: list[str] = Field(default_factory=list)
    shift: str = Field(default="白班", description="操作班次，跨班续作时用于留痕")
    operator: str = Field(default="仓员", description="实际操作人")
    remark: str | None = None


class SignOffPayload(BaseModel):
    box_codes: list[str] = Field(default_factory=list)
    request_id: str = Field(description="司机端生成的请求幂等键，重发必须保持不变")
    shift: str = "白班"
    driver: str = Field(default="司机", description="签收司机")
    remark: str | None = None


class ReturnBoxesPayload(BaseModel):
    box_codes: list[str] = Field(default_factory=list)
    shift: str = "白班"
    operator: str = "仓员"
    remark: str | None = None


class CloseShipmentPayload(BaseModel):
    shift: str = "白班"
    operator: str = "仓员"


class ReceiptQuery(BaseModel):
    request_id: str
