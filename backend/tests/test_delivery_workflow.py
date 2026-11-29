"""发运签收工作流端到端测试。

复现业务场景：
- 一张预计装 12 箱的发运单实际只扫 10 箱，另 2 箱仍在仓位；
- 司机签 10 箱时丢响应，带同一 request_id 重发，只能回查首次原回执；
- 下一班原单补装与另一张可发运单并发竞争同仓位最后 2 箱，只有一单赢；
- 核对两张单的最终实际扣减、原单 10 箱回执与跨班进度；
- 未装箱可退回重拣并留下操作回执；
- 关单核销时发运件数必须与仓库实际扣减件数一致。
"""
from __future__ import annotations

import threading

import pytest

from app.services.delivery import delivery_service
from app.store import (
    BOX_STATUS_IN_STOCK,
    BOX_STATUS_LOADED,
    BOX_STATUS_SIGNED,
    store,
)

WH1_BOXES = [f"WH1-B{i:03d}" for i in range(1, 13)]
FIRST_TEN = WH1_BOXES[:10]
LAST_TWO = WH1_BOXES[10:]


@pytest.fixture()
def fresh_store():
    """每个用例重建内存仓库，避免箱状态互相污染。"""
    store.__init__()
    # 让两张发运单都指向同一个仓储记录 1，才能竞争同一仓位的箱。
    shipment_b = store.find("shipment_honey", 2)
    shipment_b["关联仓储记录"] = 1
    shipment_b["关联蜂场"] = 1
    return store


class TestPartialLoadAndIdempotentSignoff:
    def test_load_10_of_12_leaves_two_in_location(self, fresh_store):
        data, msg = delivery_service.load_boxes(
            1, FIRST_TEN, shift="白班", operator="仓员-马工"
        )
        assert data is not None, msg
        assert data["本次装车箱数"] == 10
        assert data["进度"]["预计箱数"] == 10  # 首次按实扫落库
        # 另外两箱仍在仓位、仍可被拣用
        stock, _ = delivery_service.warehouse_stock(1)
        assert stock["按状态统计"][BOX_STATUS_LOADED] == 10
        assert stock["按状态统计"][BOX_STATUS_IN_STOCK] == 2
        assert set(stock["在库箱号"]) == set(LAST_TWO)

    def test_duplicate_scan_is_idempotent(self, fresh_store):
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        # 同一批箱重复扫（司机/仓员重复触发）：不重复扣减
        data, msg = delivery_service.load_boxes(
            1, FIRST_TEN, shift="白班", operator="马工"
        )
        assert data is not None, msg
        assert data["本次装车箱数"] == 0
        assert set(data["重复扫描已忽略"]) == set(FIRST_TEN)
        stock, _ = delivery_service.warehouse_stock(1)
        assert stock["按状态统计"][BOX_STATUS_LOADED] == 10

    def test_signoff_lost_response_resend_returns_original_receipt(self, fresh_store):
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        request_id = "driver-req-20261129-001"

        # 首次签收成功
        first, msg1 = delivery_service.sign_off(
            1, FIRST_TEN, request_id, shift="白班", driver="司机-王师傅"
        )
        assert first is not None, msg1
        assert first["重发回执"] is False
        receipt_no = first["回执号"]
        first_time = first["签收时间"]

        # 模拟丢响应后司机重复送达、原样重发
        second, msg2 = delivery_service.sign_off(
            1, FIRST_TEN, request_id, shift="白班", driver="司机-王师傅"
        )
        assert second is not None, msg2
        assert second["重发回执"] is True
        assert second["回执号"] == receipt_no
        assert second["签收时间"] == first_time
        assert second["签收箱数"] == 10

        # 库存没有被重复耗掉：仍只有 10 箱已签收
        stock, _ = delivery_service.warehouse_stock(1)
        assert stock["按状态统计"][BOX_STATUS_SIGNED] == 10
        # 回执表也只有一张
        assert len(store.signoff_receipts(1)) == 1

    def test_new_request_resigning_same_box_is_rejected(self, fresh_store):
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN, "req-A", shift="白班", driver="王师傅")
        # 换一个 request_id 再签同样的箱：必须拒绝，提示回查原回执
        data, msg = delivery_service.sign_off(
            1, FIRST_TEN, "req-B", shift="夜班", driver="王师傅"
        )
        assert data is None
        assert "已由回执" in msg and "不能重复签收" in msg
        assert len(store.signoff_receipts(1)) == 1

    def test_receipt_query_by_original_request_id(self, fresh_store):
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN, "req-query-1", shift="白班", driver="王师傅")
        receipt, msg = delivery_service.get_receipt("req-query-1")
        assert receipt is not None, msg
        assert receipt["签收箱号"] == sorted(FIRST_TEN)

    def test_partial_signoff_does_not_consume_remaining_stock(self, fresh_store):
        """部分签收（只签其中 3 箱）不能自动耗掉余下库存。"""
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        data, msg = delivery_service.sign_off(
            1, FIRST_TEN[:3], "req-partial", shift="白班", driver="王师傅"
        )
        assert data is not None, msg
        assert data["签收箱数"] == 3
        stock, _ = delivery_service.warehouse_stock(1)
        # 3 签收 + 7 在途已装车 + 2 在库，余下 9 箱一箱都没被自动耗掉
        assert stock["按状态统计"][BOX_STATUS_SIGNED] == 3
        assert stock["按状态统计"][BOX_STATUS_LOADED] == 7
        assert stock["按状态统计"][BOX_STATUS_IN_STOCK] == 2


class TestConcurrentReloadCompetition:
    def test_two_shipments_compete_for_last_two_boxes(self, fresh_store):
        # 原单先装 10 箱并签收
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN, "req-first-10", shift="白班", driver="王师傅")

        results: dict[str, object] = {}
        barrier = threading.Barrier(2)

        def reload_original():
            barrier.wait()  # 尽量让两个补装请求同时进入
            data, msg = delivery_service.load_boxes(
                1, LAST_TWO, shift="夜班", operator="接班仓员", remark="原单补装"
            )
            results["original"] = (data, msg)

        def reload_competitor():
            barrier.wait()
            data, msg = delivery_service.load_boxes(
                2, LAST_TWO, shift="夜班", operator="另一单仓员", remark="第二张单抢装"
            )
            results["competitor"] = (data, msg)

        t1 = threading.Thread(target=reload_original)
        t2 = threading.Thread(target=reload_competitor)
        t1.start(); t2.start(); t1.join(); t2.join()

        ok_side = None
        fail_side = None
        for side in ("original", "competitor"):
            data, msg = results[side]
            if data is not None:
                assert ok_side is None, "两张单不能同时赢走同一批箱"
                ok_side = side
                assert data["本次装车箱数"] == 2
            else:
                fail_side = side
                assert "占用" in msg and "不能重复扣减" in msg
        assert ok_side is not None and fail_side is not None

        # 仓库视角：最后两箱只被扣减一次，总扣减 = 12
        stock, _ = delivery_service.warehouse_stock(1)
        assert stock["按状态统计"].get(BOX_STATUS_IN_STOCK, 0) == 0
        assert stock["总箱数"] == 12

        # 输的一方重试同样的箱仍然失败（箱已不属于在库）
        loser_id = 1 if fail_side == "original" else 2
        retry, retry_msg = delivery_service.load_boxes(
            loser_id, LAST_TWO, shift="夜班", operator="重试仓员"
        )
        assert retry is None
        assert "占用" in retry_msg

    def test_original_shipment_can_continue_after_losing_competition(self, fresh_store):
        """原单没抢到两箱时，已签的 10 箱回执与进度仍可跨班查回，并可退回/关单。"""
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN, "req-keep-10", shift="白班", driver="王师傅")

        # 让第二张单赢走最后两箱
        winner, msg = delivery_service.load_boxes(2, LAST_TWO, shift="夜班", operator="竞争单")
        assert winner is not None, msg

        # 原单补装失败
        retry, retry_msg = delivery_service.load_boxes(
            1, LAST_TWO, shift="夜班", operator="接班仓员"
        )
        assert retry is None

        # 跨班重进旧发运单：已签箱、待完成箱、原回执全部能对上
        progress, _ = delivery_service.shipment_progress(1)
        assert progress["已签收箱"] == sorted(FIRST_TEN)
        assert progress["已签收箱数"] == 10
        assert progress["待完成箱数"] == 0  # 预计 10 箱已全部签完
        assert len(progress["回执列表"]) == 1
        assert progress["回执列表"][0]["请求幂等键"] == "req-keep-10"

        # 第二张单的实际扣减就是那 2 箱
        progress_b, _ = delivery_service.shipment_progress(2)
        assert progress_b["已装车待签收箱"] == sorted(LAST_TWO)
        stock, _ = delivery_service.warehouse_stock(1)
        assert stock["按状态统计"][BOX_STATUS_SIGNED] == 10
        assert stock["按状态统计"][BOX_STATUS_LOADED] == 2

    def test_reenter_old_shipment_matches_signed_vs_deducted(self, fresh_store):
        """并发补装期间重新进入旧发运单，已签与实际扣减必须对得上。"""
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN, "req-reenter", shift="白班", driver="王师傅")
        delivery_service.load_boxes(2, LAST_TWO, shift="夜班", operator="竞争单")

        ledger, _ = delivery_service.outbound_ledger(1)
        records = ledger
        # 10 条装车出库记录，全部关联到同一张回执
        assert len(records) == 10
        assert all(r["关联回执号"] == records[0]["关联回执号"] for r in records)
        assert {r["箱号"] for r in records} == set(FIRST_TEN)


class TestReturnAndClose:
    def test_return_unloaded_boxes_writes_receipt_and_restores_stock(self, fresh_store):
        # 先锁一箱再退回：用装车后未签收的箱演示退回重拣
        delivery_service.load_boxes(1, FIRST_TEN[:2], shift="白班", operator="马工")
        data, msg = delivery_service.return_boxes(
            1, FIRST_TEN[:2], shift="夜班", operator="接班仓员", remark="客户改约，退回重拣"
        )
        assert data is not None, msg
        assert data["本次退回箱数"] == 2
        stock, _ = delivery_service.warehouse_stock(1)
        assert stock["按状态统计"][BOX_STATUS_IN_STOCK] == 12
        # 实际操作回执：台账里同时有装车与退回两类记录
        ledger, _ = delivery_service.outbound_ledger(1)
        types = {r["类型"] for r in ledger}
        assert "装车出库" in types and "退回重拣" in types
        # 退回的箱可以被另一张发运单重新拣走
        reused, msg = delivery_service.load_boxes(
            2, FIRST_TEN[:2], shift="夜班", operator="另一单仓员"
        )
        assert reused is not None, msg
        assert reused["本次装车箱数"] == 2

    def test_signed_box_cannot_be_returned(self, fresh_store):
        delivery_service.load_boxes(1, FIRST_TEN[:1], shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN[:1], "req-no-return", shift="白班", driver="王师傅")
        data, msg = delivery_service.return_boxes(1, FIRST_TEN[:1], shift="夜班", operator="马工")
        assert data is None
        assert "已签收" in msg

    def test_close_blocked_when_loaded_boxes_unsigned(self, fresh_store):
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN[:3], "req-3", shift="白班", driver="王师傅")
        data, msg = delivery_service.close_shipment(1, shift="夜班", operator="关单仓员")
        assert data is None
        assert "已装车未签收" in msg

    def test_close_success_when_deduction_matches_signoff(self, fresh_store):
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN, "req-close-10", shift="白班", driver="王师傅")
        data, msg = delivery_service.close_shipment(1, shift="夜班", operator="关单仓员")
        assert data is not None, msg
        assert data["核销箱数"] == data["仓库实际扣减箱数"] == 10
        shipment = store.find("shipment_honey", 1)
        assert shipment["关单状态"] == "已关单"
        # 关单后不能再变更
        again, again_msg = delivery_service.load_boxes(1, LAST_TWO, shift="夜班", operator="马工")
        assert again is None
        assert "已关单" in again_msg

    def test_close_after_partial_return_matches_actual_deduction(self, fresh_store):
        """装 3 箱退回 2 箱、剩 1 箱签收后关单：只核销实际扣减的 1 箱。"""
        boxes = FIRST_TEN[:3]
        delivery_service.load_boxes(1, boxes, shift="白班", operator="马工")
        delivery_service.return_boxes(1, boxes[:2], shift="夜班", operator="接班仓员")
        delivery_service.sign_off(1, boxes[2:], "req-ret-close", shift="夜班", driver="王师傅")
        data, msg = delivery_service.close_shipment(1, shift="夜班", operator="关单仓员")
        assert data is not None, msg
        assert data["核销箱数"] == 1
        ledger, _ = delivery_service.outbound_ledger(1)
        # 退回的两条装车记录保持「已退回」，未被误核销；签收箱已核销
        load_records = [r for r in ledger if r["类型"] == "装车出库"]
        assert sorted(r["状态"] for r in load_records) == ["已核销", "已退回", "已退回"]
        stock, _ = delivery_service.warehouse_stock(1)
        assert stock["按状态统计"][BOX_STATUS_SIGNED] == 1
        assert stock["按状态统计"][BOX_STATUS_IN_STOCK] == 11

    def test_ledger_links_outbound_to_actual_signoff(self, fresh_store):
        """成品仓储把可核对出库记录关联实际签收，再核销已装车的箱。"""
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN, "req-ledger", shift="白班", driver="王师傅")
        delivery_service.close_shipment(1, shift="夜班", operator="关单仓员")
        ledger, _ = delivery_service.outbound_ledger(1)
        for record in ledger:
            assert record["状态"] == "已核销"
            assert record["关联回执号"] is not None
            assert record["核销班次"] == "夜班"


class TestCrossShiftContinuation:
    def test_planned_twelve_actual_ten_keeps_two_pending(self, fresh_store):
        """预计装 12 箱实扫 10 箱：另 2 箱仍在仓位，待完成数应为 2 而非 0。"""
        fresh_store.find("shipment_honey", 1)["预计箱数"] = 12
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="马工")
        delivery_service.sign_off(1, FIRST_TEN, "req-plan-12", shift="白班", driver="王师傅")

        progress, _ = delivery_service.shipment_progress(1)
        assert progress["预计箱数"] == 12
        assert progress["已签收箱数"] == 10
        assert progress["待完成箱数"] == 2
        assert set(progress["同仓储仍在库可装箱"]) == set(LAST_TWO)

        # 下一班补装 2 箱后待完成归零
        delivery_service.load_boxes(1, LAST_TWO, shift="夜班", operator="接班仓员")
        progress, _ = delivery_service.shipment_progress(1)
        assert progress["待完成箱数"] == 2  # 已装车但还没签收
        delivery_service.sign_off(1, LAST_TWO, "req-plan-12-tail", shift="夜班", driver="王师傅")
        progress, _ = delivery_service.shipment_progress(1)
        assert progress["待完成箱数"] == 0
        assert progress["已签收箱数"] == 12

    def test_next_shift_resees_signed_and_pending_boxes(self, fresh_store):
        delivery_service.load_boxes(1, FIRST_TEN, shift="白班", operator="白班仓员")
        delivery_service.sign_off(1, FIRST_TEN, "req-shift", shift="白班", driver="王师傅")

        # 重建服务对象模拟换班/进程重启：进度完全来自持久化的表
        from app.services.delivery import DeliveryWorkflowService
        new_shift_service = DeliveryWorkflowService()
        progress, msg = new_shift_service.shipment_progress(1)
        assert progress is not None, msg
        assert progress["已签收箱数"] == 10
        assert set(progress["同仓储仍在库可装箱"]) == set(LAST_TWO)
        receipt, _ = new_shift_service.get_receipt("req-shift")
        assert receipt is not None
        assert receipt["签收箱号"] == sorted(FIRST_TEN)

    def test_full_scenario_end_to_end(self, fresh_store):
        """题目主链路一镜到底：10 箱装车 -> 丢响应重发 -> 竞争两箱 -> 对账关单。"""
        # 1) 预计 12 箱实扫 10 箱
        load, _ = delivery_service.load_boxes(
            1, FIRST_TEN, shift="白班", operator="马工", remark="实扫10箱，2箱仍在仓位"
        )
        assert load["进度"]["已装车箱数"] == 10

        # 2) 签收丢响应，重发拿回原回执
        first, _ = delivery_service.sign_off(
            1, FIRST_TEN, "req-e2e-001", shift="白班", driver="王师傅"
        )
        resent, _ = delivery_service.sign_off(
            1, FIRST_TEN, "req-e2e-001", shift="白班", driver="王师傅"
        )
        assert resent["回执号"] == first["回执号"]
        assert resent["重发回执"] is True

        # 3) 夜班补装与另一张单竞争最后两箱：原单抢到
        won, msg = delivery_service.load_boxes(
            1, LAST_TWO, shift="夜班", operator="接班仓员", remark="原单补装"
        )
        assert won is not None, msg
        lost, lost_msg = delivery_service.load_boxes(
            2, LAST_TWO, shift="夜班", operator="竞争单仓员"
        )
        assert lost is None and "占用" in lost_msg

        # 4) 补装的 2 箱签收（新 request_id）
        tail, msg = delivery_service.sign_off(
            1, LAST_TWO, "req-e2e-002", shift="夜班", driver="王师傅"
        )
        assert tail is not None and tail["签收箱数"] == 2

        # 5) 最终对账：发运 12 = 签收 12 = 仓库实际扣减 12，第二张单扣减 0
        stock, _ = delivery_service.warehouse_stock(1)
        assert stock["按状态统计"][BOX_STATUS_SIGNED] == 12
        assert stock["按状态统计"].get(BOX_STATUS_IN_STOCK, 0) == 0
        progress_b, _ = delivery_service.shipment_progress(2)
        assert progress_b["已装车箱数"] == 0

        # 6) 关单核销成功，两张回执都可回查
        closed, msg = delivery_service.close_shipment(1, shift="夜班", operator="关单仓员")
        assert closed is not None, msg
        assert closed["核销箱数"] == 12
        for req in ("req-e2e-001", "req-e2e-002"):
            receipt, _ = delivery_service.get_receipt(req)
            assert receipt is not None
