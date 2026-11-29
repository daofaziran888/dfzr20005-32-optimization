"""发运交付领域服务：发运前必须校验有机认证有效性，只能发运已入库的批次。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store
from app.services.cert_organic import CertOrganicService


class ShipmentHoneyService(BaseModuleService):
    MODULE = "shipment_honey"
    ENTITY = "发运单"
    OPERATION_TERM = "确认发运"
    LIST_FIELDS = ["收货客户", "物流方式", "发运日期", "温控要求", "关联蜂场", "关联仓储记录", "预计箱数", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["收货客户", "物流方式", "发运日期", "关联蜂场", "关联仓储记录"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认发运": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def validate_create(self, values: dict[str, Any]) -> tuple[bool, str]:
        apiary_id = values.get("关联蜂场")
        warehouse_id = values.get("关联仓储记录")

        if apiary_id is not None:
            try:
                aid = int(apiary_id)
            except (ValueError, TypeError):
                return False, f"关联蜂场 ID 无效：{apiary_id}"
            if not store.exists("apiary_site", aid):
                return False, f"关联蜂场 {aid} 不存在或已被撤回"

        if warehouse_id is not None:
            try:
                wid = int(warehouse_id)
            except (ValueError, TypeError):
                return False, f"关联仓储记录 ID 无效：{warehouse_id}"
            if not store.exists("warehouse_honey", wid):
                return False, f"关联仓储记录 {wid} 不存在或已被撤回"

        return True, ""

    def validate_action(self, entry: dict[str, Any], action: str) -> tuple[bool, str]:
        if action == "确认发运":
            apiary_id = entry.get("关联蜂场")
            warehouse_id = entry.get("关联仓储记录")

            if apiary_id is not None:
                try:
                    aid = int(apiary_id)
                except (ValueError, TypeError):
                    return False, f"关联蜂场 ID 无效：{apiary_id}"

                if not store.exists_confirmed("apiary_site", aid):
                    return False, f"关联蜂场 {aid} 未确认，请先确认蜂场"

                # 校验有机认证
                cert_svc = CertOrganicService()
                valid, msg = cert_svc.check_cert_valid(aid)
                if not valid:
                    return False, f"发运前有机认证校验未通过：{msg}"

            if warehouse_id is not None:
                try:
                    wid = int(warehouse_id)
                except (ValueError, TypeError):
                    return False, f"关联仓储记录 ID 无效：{warehouse_id}"

                if not store.exists_confirmed("warehouse_honey", wid):
                    return False, f"关联仓储记录 {wid} 未确认，只有已入库的批次才可以发运"

        return True, ""