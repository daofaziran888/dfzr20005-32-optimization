import { request } from './client'
import type { ActionResult } from '@/data/types'

/** 发运签收工作流接口：与后端 app/routers/delivery.py 一一对应。 */

export type ShipmentProgress = {
  发运单id: number
  登记编号: string | null
  发运单状态: string
  关单状态: string
  预计箱数: number | null
  已锁定待装车箱: string[]
  已装车待签收箱: string[]
  已签收箱: string[]
  已装车箱数: number
  已签收箱数: number
  待完成箱数: number
  同仓储仍在库可装箱: string[]
  回执列表: {
    回执号: string
    请求幂等键: string
    签收箱号: string[]
    班次: string
    签收时间: string
  }[]
  出库台账: {
    id: number
    类型: string
    箱号: string
    仓位: string | null
    状态: string
    关联回执号: string | null
    班次: string
    操作时间: string
  }[]
}

export type OutboundRecord = {
  id: number
  类型: string
  关联发运单: number
  关联仓储记录: number
  箱号: string
  仓位: string | null
  状态: string
  关联回执号: string | null
  班次: string
  操作人: string
  操作时间: string
}

export type WarehouseStock = {
  仓储记录id: number
  登记编号: string | null
  总箱数: number
  按状态统计: Record<string, number>
  按仓位统计: Record<string, Record<string, number>>
  在库箱号: string[]
}

type WorkflowResult<T> = ActionResult & { entry: T | null }

async function post<T>(path: string, body: Record<string, unknown>): Promise<WorkflowResult<T>> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  return (await response.json()) as WorkflowResult<T>
}

async function get<T>(path: string): Promise<WorkflowResult<T>> {
  const response = await request(path)
  return (await response.json()) as WorkflowResult<T>
}

export function loadBoxes(
  shipmentId: number,
  boxCodes: string[],
  shift: string,
  operator: string,
  remark = '',
) {
  return post<{
    本次装车箱: string[]
    本次装车箱数: number
    重复扫描已忽略: string[]
    进度: ShipmentProgress
  }>(`/api/shipments/${shipmentId}/load`, { box_codes: boxCodes, shift, operator, remark })
}

export function signOff(
  shipmentId: number,
  boxCodes: string[],
  requestId: string,
  shift: string,
  driver: string,
  remark = '',
) {
  return post<{
    回执号: string
    请求幂等键: string
    签收箱号: string[]
    签收箱数: number
    班次: string
    司机: string
    签收时间: string
    重发回执: boolean
    进度: ShipmentProgress
  }>(`/api/shipments/${shipmentId}/signoff`, {
    box_codes: boxCodes,
    request_id: requestId,
    shift,
    driver,
    remark,
  })
}

export function queryReceipt(requestId: string) {
  return post<Record<string, unknown>>('/api/shipments/receipt/query', { request_id: requestId })
}

export function returnBoxes(
  shipmentId: number,
  boxCodes: string[],
  shift: string,
  operator: string,
  remark = '',
) {
  return post<{ 本次退回箱: string[]; 本次退回箱数: number; 进度: ShipmentProgress }>(
    `/api/shipments/${shipmentId}/return`,
    { box_codes: boxCodes, shift, operator, remark },
  )
}

export function closeShipment(shipmentId: number, shift: string, operator: string) {
  return post<{
    发运单id: number
    核销箱数: number
    仓库实际扣减箱数: number
    已核销出库记录: number[]
    进度: ShipmentProgress
  }>(`/api/shipments/${shipmentId}/close`, { shift, operator })
}

export function getShipmentProgress(shipmentId: number) {
  return get<ShipmentProgress>(`/api/shipments/${shipmentId}/progress`)
}

export async function getOutboundLedger(shipmentId?: number) {
  const query = shipmentId ? `?shipment_id=${shipmentId}` : ''
  const result = await get<{ records: OutboundRecord[] }>(`/api/shipments/ledger/outbound${query}`)
  return result.entry?.records ?? []
}

export function getWarehouseStock(warehouseId: number) {
  return get<WarehouseStock>(`/api/shipments/warehouses/${warehouseId}/stock`)
}
