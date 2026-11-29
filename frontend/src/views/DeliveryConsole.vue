<template>
  <section class="page" data-testid="delivery-console">
    <header class="page-head">
      <div>
        <h2>发运签收工作台</h2>
        <p class="page-desc">
          箱级装车、司机签收回执幂等、并发补装竞争、退回重拣与关单核销；
          发运件数与仓库实际扣减逐箱相符，跨班可凭原单继续核对。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" data-testid="refresh" @click="reloadAll">刷新进度</button>
      </div>
    </header>

    <div class="console-grid">
      <!-- 左：发运单选择与跨班进度 -->
      <div class="panel">
        <h3>发运单进度（跨班可续）</h3>
        <label class="create-field">
          <span>选择发运单</span>
          <select v-model.number="shipmentId" data-testid="select-shipment" @change="reloadAll">
            <option v-for="row in shipments" :key="row.id" :value="Number(row.id)">
              #{{ row.id }} {{ row['登记编号'] }}｜{{ row['收货客户'] }}｜{{ row.status }}
            </option>
          </select>
        </label>

        <div v-if="progress" class="progress-box" data-testid="progress-box">
          <div class="stat-row">
            <article class="stat-card">
              <span class="stat-label">已签收箱</span>
              <strong class="stat-value">{{ progress.已签收箱数 }}</strong>
            </article>
            <article class="stat-card">
              <span class="stat-label">已装车待签收</span>
              <strong class="stat-value">{{ progress.已装车待签收箱.length }}</strong>
            </article>
            <article class="stat-card">
              <span class="stat-label">待完成</span>
              <strong class="stat-value">{{ progress.待完成箱数 }}</strong>
            </article>
            <article class="stat-card">
              <span class="stat-label">关单状态</span>
              <strong class="stat-value">{{ progress.关单状态 }}</strong>
            </article>
          </div>
          <dl class="dag-detail">
            <dt>已签收箱</dt><dd>{{ progress.已签收箱.join('、') || '—' }}</dd>
            <dt>已装车待签收箱</dt><dd>{{ progress.已装车待签收箱.join('、') || '—' }}</dd>
            <dt>同仓储仍在库可装箱</dt><dd>{{ progress.同仓储仍在库可装箱.join('、') || '无' }}</dd>
          </dl>
        </div>

        <h4>签收回执（重发只回原结果）</h4>
        <table class="data-table">
          <thead>
            <tr><th>回执号</th><th>请求幂等键</th><th>箱数</th><th>班次</th><th>签收时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="r in progress?.回执列表 ?? []" :key="r.回执号">
              <td>{{ r.回执号 }}</td>
              <td>{{ r.请求幂等键 }}</td>
              <td>{{ r.签收箱号.length }}</td>
              <td>{{ r.班次 }}</td>
              <td>{{ r.签收时间 }}</td>
            </tr>
            <tr v-if="!(progress?.回执列表.length)">
              <td colspan="5" class="empty-state">暂无回执</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 右：操作区 -->
      <div class="panel">
        <h3>现场操作</h3>
        <div class="op-form">
          <label class="create-field"><span>班次</span>
            <input v-model="form.shift" data-testid="input-shift" placeholder="白班 / 夜班" />
          </label>
          <label class="create-field"><span>操作人 / 司机</span>
            <input v-model="form.operator" data-testid="input-operator" placeholder="仓员或司机姓名" />
          </label>
          <label class="create-field"><span>箱号（逗号或换行分隔）</span>
            <textarea v-model="form.boxText" rows="3" data-testid="input-boxes" placeholder="WH1-B001, WH1-B002"></textarea>
          </label>
          <label class="create-field"><span>签收请求幂等键 request_id（重发保持不变）</span>
            <input v-model="form.requestId" data-testid="input-request-id" placeholder="司机端生成，断线重发原样带回" />
          </label>
          <label class="create-field"><span>备注</span>
            <input v-model="form.remark" data-testid="input-remark" />
          </label>
          <div class="op-buttons">
            <button class="btn primary" type="button" data-testid="btn-load" @click="onLoad">扫码装车/补装</button>
            <button class="btn primary" type="button" data-testid="btn-signoff" @click="onSignOff">司机签收</button>
            <button class="btn" type="button" data-testid="btn-return" @click="onReturn">退回重拣</button>
            <button class="btn" type="button" data-testid="btn-close" @click="onClose">关单核销</button>
          </div>
        </div>

        <h4>回执回查</h4>
        <div class="op-buttons">
          <input v-model="receiptQueryId" data-testid="input-receipt-query" placeholder="输入原 request_id" />
          <button class="btn" type="button" data-testid="btn-receipt-query" @click="onQueryReceipt">回查原回执</button>
        </div>

        <p v-if="message" class="result-text" :class="{ 'error-text': !lastOk }" data-testid="op-message">
          {{ message }}
        </p>
      </div>
    </div>

    <!-- 库存对账 -->
    <div class="panel" v-if="stock">
      <h3>仓库库存对账（实际扣减 = 发运签收）</h3>
      <p>仓储记录 #{{ stock.仓储记录id }} {{ stock.登记编号 }}｜总箱数 {{ stock.总箱数 }}</p>
      <table class="data-table">
        <thead><tr><th>仓位</th><th>在库</th><th>已锁定</th><th>已装车</th><th>已签收</th></tr></thead>
        <tbody>
          <tr v-for="(states, location) in stock.按仓位统计" :key="location">
            <td>{{ location }}</td>
            <td>{{ states['在库'] ?? 0 }}</td>
            <td>{{ states['已锁定'] ?? 0 }}</td>
            <td>{{ states['已装车'] ?? 0 }}</td>
            <td>{{ states['已签收'] ?? 0 }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 可核对出库台账 -->
    <div class="panel">
      <h3>可核对出库台账（成品仓储关联实际签收）</h3>
      <table class="data-table">
        <thead>
          <tr><th>ID</th><th>类型</th><th>发运单</th><th>箱号</th><th>仓位</th><th>状态</th><th>关联回执</th><th>班次</th><th>时间</th></tr>
        </thead>
        <tbody>
          <tr v-for="r in ledger" :key="r.id" :data-testid="`ledger-${r.id}`">
            <td>{{ r.id }}</td>
            <td>{{ r.类型 }}</td>
            <td>#{{ r.关联发运单 }}</td>
            <td>{{ r.箱号 }}</td>
            <td>{{ r.仓位 ?? '—' }}</td>
            <td>{{ r.状态 }}</td>
            <td>{{ r.关联回执号 ?? '—' }}</td>
            <td>{{ r.班次 }}</td>
            <td>{{ r.操作时间 }}</td>
          </tr>
          <tr v-if="!ledger.length">
            <td colspan="9" class="empty-state">暂无出库记录</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import {
  closeShipment,
  getOutboundLedger,
  getShipmentProgress,
  getWarehouseStock,
  loadBoxes,
  queryReceipt,
  returnBoxes,
  signOff,
  type OutboundRecord,
  type ShipmentProgress,
  type WarehouseStock,
} from '@/api/delivery-service'
import { listEntries } from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const shipments = ref<EntryRow[]>([])
const shipmentId = ref(1)
const progress = ref<ShipmentProgress | null>(null)
const ledger = ref<OutboundRecord[]>([])
const stock = ref<WarehouseStock | null>(null)
const message = ref('')
const lastOk = ref(true)
const receiptQueryId = ref('')

const form = reactive({
  shift: '白班',
  operator: '',
  boxText: '',
  requestId: '',
  remark: '',
})

function parseBoxes(): string[] {
  return form.boxText
    .split(/[\s,，、\n]+/)
    .map((code) => code.trim())
    .filter(Boolean)
}

function showResult(ok: boolean, text: string) {
  lastOk.value = ok
  message.value = text
}

async function reloadAll() {
  const progressResult = await getShipmentProgress(shipmentId.value)
  progress.value = progressResult.entry
  ledger.value = await getOutboundLedger()
  const selected = shipments.value.find((row) => Number(row.id) === shipmentId.value)
  const warehouseId = Number(selected?.['关联仓储记录'] ?? 1)
  const stockResult = await getWarehouseStock(warehouseId)
  stock.value = stockResult.entry
}

async function onLoad() {
  const result = await loadBoxes(shipmentId.value, parseBoxes(), form.shift, form.operator || '仓员', form.remark)
  showResult(result.ok, result.message)
  if (result.ok) await reloadAll()
}

async function onSignOff() {
  if (!form.requestId.trim()) {
    showResult(false, '签收必须填写 request_id，断线重发时原样带回才能回查原回执')
    return
  }
  const result = await signOff(
    shipmentId.value,
    parseBoxes(),
    form.requestId.trim(),
    form.shift,
    form.operator || '司机',
    form.remark,
  )
  showResult(
    result.ok,
    result.entry?.重发回执 ? `${result.message}（原回执 ${result.entry.回执号}）` : result.message,
  )
  if (result.ok) await reloadAll()
}

async function onReturn() {
  const result = await returnBoxes(shipmentId.value, parseBoxes(), form.shift, form.operator || '仓员', form.remark)
  showResult(result.ok, result.message)
  if (result.ok) await reloadAll()
}

async function onClose() {
  const result = await closeShipment(shipmentId.value, form.shift, form.operator || '仓员')
  showResult(result.ok, result.message)
  if (result.ok) await reloadAll()
}

async function onQueryReceipt() {
  const result = await queryReceipt(receiptQueryId.value.trim())
  showResult(result.ok, result.ok ? `已回查原回执：${JSON.stringify(result.entry)}` : result.message)
}

onMounted(async () => {
  const page = await listEntries('shipment_honey', {})
  shipments.value = page.items
  if (page.items.length) shipmentId.value = Number(page.items[0].id)
  await reloadAll()
})
</script>

<style scoped>
.console-grid {
  display: grid;
  grid-template-columns: 1.2fr 1fr;
  gap: 14px;
}
.panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px 16px;
  margin-bottom: 14px;
}
.panel h3 {
  margin: 0 0 10px;
  font-size: 15px;
}
.panel h4 {
  margin: 14px 0 6px;
  font-size: 13px;
  color: var(--muted);
}
.progress-box {
  margin: 10px 0;
}
.op-form textarea {
  width: 100%;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 8px;
  font-family: inherit;
}
.op-buttons {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-top: 6px;
}
.op-buttons input {
  flex: 1;
  min-width: 200px;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 8px;
}
.result-text {
  margin-top: 12px;
  font-size: 13px;
}
select {
  width: 100%;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 8px;
}
</style>
