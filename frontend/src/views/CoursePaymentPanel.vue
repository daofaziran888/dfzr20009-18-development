<template>
  <section class="payment-panel">
    <template v-if="moduleKey === 'funding'">
      <div class="payment-head">
        <div>
          <h3>课材付款回执</h3>
          <p class="page-desc">上传课程报账文件，把经手人与实付金额记入实付回执，供培训课程领料使用。同一凭证号只记一次实付金额。</p>
        </div>
        <div class="page-actions">
          <label class="upload-label btn primary" :class="{ disabled: uploading }">
            {{ uploading ? '上传入账中…' : '上传课程报账文件' }}
            <input
              type="file"
              accept=".csv,.json,.txt,text/csv,application/json"
              data-testid="upload-payment-file"
              :disabled="uploading"
              @change="onFile"
            />
          </label>
          <input v-model="uploader" class="uploader" placeholder="上传人" data-testid="uploader" />
        </div>
      </div>

      <div v-if="errorMessage" class="error-text" role="alert">{{ errorMessage }}</div>

      <div v-if="importResult" class="import-result" data-testid="import-result">
        <p>
          批次 #{{ importResult.batch.id }}（{{ importResult.batch.文件名 }}）：
          入账 {{ importResult.batch.入账数 }} 笔，跳过 {{ importResult.batch.跳过数 }} 笔，失败 {{ importResult.batch.失败数 }} 笔。
        </p>
        <table class="data-table">
          <thead><tr><th>行号</th><th>凭证号</th><th>结果</th><th>说明</th></tr></thead>
          <tbody>
            <tr v-for="row in importResult.results" :key="row.行号" :data-testid="`import-row-${row.行号}`">
              <td>{{ row.行号 }}</td>
              <td>{{ row.凭证号 || '—' }}</td>
              <td>{{ row.结果 }}</td>
              <td>{{ row.说明 }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="filter-bar">
        <label class="filter-item"><span>回执状态</span>
          <select v-model="receiptStatus" data-testid="receipt-status" @change="loadReceipts">
            <option value="">全部</option>
            <option v-for="status in receiptStatuses" :key="status" :value="status">{{ status }}</option>
          </select>
        </label>
        <button class="btn" type="button" @click="loadReceipts">刷新实付回执</button>
      </div>

      <div class="table-scroll"><table class="data-table">
        <thead><tr>
          <th>凭证号</th><th>经手人</th><th>实付金额</th><th>实付时间</th>
          <th>用途</th><th>课程</th><th>请领单</th><th>状态</th><th>可领/退款</th><th>操作</th>
        </tr></thead>
        <tbody>
          <template v-for="receipt in receipts" :key="receipt.id">
            <tr :data-testid="`receipt-${receipt.id}`" :data-status="receipt.状态">
              <td>{{ receipt.凭证号 }}</td>
              <td>{{ receipt.经手人 }}</td>
              <td>{{ receipt.实付金额.toFixed(2) }}</td>
              <td>{{ receipt.实付时间 }}</td>
              <td>{{ receipt.用途 || '—' }}</td>
              <td>{{ receipt.课程名称 || '—' }}</td>
              <td>{{ requisitionLabel(receipt.请领单ID) }}</td>
              <td>{{ receipt.状态 }}<span v-if="receipt.人工处理说明" class="reason">（{{ receipt.人工处理说明 }}）</span></td>
              <td>
                <span v-if="receipt.可领实物额度">可领 {{ receipt.可领实物额度.toFixed(2) }}</span>
                <span v-else-if="receipt.退款金额">退款 {{ receipt.退款金额.toFixed(2) }}</span>
                <span v-else>—</span>
              </td>
              <td class="row-actions">
                <template v-if="receipt.状态 === '待财务人工处理'">
                  <button class="link" type="button" :data-testid="`reassign-${receipt.id}`" @click="startReassign(receipt)">重认款项</button>
                  <button class="link" type="button" :data-testid="`refund-${receipt.id}`" @click="startRefund(receipt)">原路退款</button>
                </template>
                <template v-else-if="receipt.状态 === '已入账' && receipt.可用领料">
                  <button class="link" type="button" :data-testid="`pickup-${receipt.id}`" @click="pickupReceipt(receipt)">确认领料</button>
                  <button class="link" type="button" :data-testid="`delivery-${receipt.id}`" @click="deliverReceipt(receipt)">确认配送</button>
                </template>
                <span v-else>—</span>
              </td>
            </tr>
            <tr v-if="activeAction && activeAction.id === receipt.id" class="action-row">
              <td :colspan="10">
                <form class="inline-form" @submit.prevent="submitAction">
                  <label v-if="activeAction.kind === 'reassign'"><span>重认到请领单</span>
                    <select v-model="actionForm.requisition_id" data-testid="reassign-requisition">
                      <option value="">— 请选择 —</option>
                      <option v-for="req in pendingRequisitions(receipt)" :key="req.id" :value="req.id">
                        {{ req.请领单号 }}（{{ req.定额金额.toFixed(2) }} 元，{{ req.用途 }}）
                      </option>
                    </select>
                  </label>
                  <label><span>经办人</span><input v-model="actionForm.handler" data-testid="action-handler" required /></label>
                  <label><span>授权依据</span><input v-model="actionForm.authority" data-testid="action-authority" required /></label>
                  <button class="btn primary" type="submit" data-testid="action-submit">确认{{ activeAction.kind === 'reassign' ? '重认' : '退款' }}</button>
                  <button class="btn" type="button" @click="activeAction = null">取消</button>
                </form>
                <p class="page-desc">重认后原申请保持不可核销；退款按银行程序原路退回。</p>
              </td>
            </tr>
          </template>
          <tr v-if="!receipts.length"><td colspan="10" class="empty-state">暂无实付回执，可先上传课程报账文件</td></tr>
        </tbody>
      </table></div>
    </template>

    <template v-else-if="moduleKey === 'training'">
      <div class="payment-head">
        <div>
          <h3>课材领料待办</h3>
          <p class="page-desc">核对付费导入结果关联的实付回执后确认定额领料；本班材料只配送一趟。</p>
        </div>
        <label class="filter-item"><span>课程</span>
          <select v-model.number="selectedCourse" data-testid="todo-course" @change="loadTodo">
            <option v-for="course in courseRows" :key="course.id" :value="Number(course.id)">
              {{ course.课程名称 }}（ID:{{ course.id }}）
            </option>
          </select>
        </label>
      </div>

      <div v-if="errorMessage" class="error-text" role="alert">{{ errorMessage }}</div>

      <div v-if="todo" class="stat-row">
        <article class="stat-card"><span class="stat-label">待领料回执</span><strong class="stat-value">{{ todo.待办.length }}</strong></article>
        <article class="stat-card"><span class="stat-label">合计可领金额</span><strong class="stat-value">{{ todo.合计可领.toFixed(2) }}</strong></article>
        <article class="stat-card"><span class="stat-label">待付款请领单</span><strong class="stat-value">{{ todo.待付款请领单.length }}</strong></article>
        <article class="stat-card"><span class="stat-label">待财务人工处理</span><strong class="stat-value">{{ todo.待财务人工处理.length }}</strong></article>
      </div>

      <div v-if="todo" class="table-scroll"><table class="data-table">
        <thead><tr><th>来源</th><th>凭证/单号</th><th>经手人</th><th>金额</th><th>状态</th><th>配送</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="receipt in todo.待办" :key="`r-${receipt.id}`" :data-testid="`todo-receipt-${receipt.id}`">
            <td>实付回执</td>
            <td>{{ receipt.凭证号 }}</td>
            <td>{{ receipt.经手人 }}</td>
            <td>{{ receipt.实付金额.toFixed(2) }}</td>
            <td>{{ receipt.状态 }}</td>
            <td>{{ receipt.配送确认时间 || '—' }}</td>
            <td class="row-actions">
              <button class="link" type="button" :data-testid="`todo-pickup-${receipt.id}`" @click="trainingPickup(receipt)">确认定额领料</button>
              <button class="link" type="button" :data-testid="`todo-delivery-${receipt.id}`" @click="trainingDeliver(receipt)">确认配送</button>
            </td>
          </tr>
          <tr v-for="req in todo.待付款请领单" :key="`q-${req.id}`" :data-testid="`todo-requisition-${req.id}`">
            <td>课材请领单</td>
            <td>{{ req.请领单号 }}</td>
            <td>{{ req.经办人 }}</td>
            <td>{{ req.定额金额.toFixed(2) }}</td>
            <td>{{ req.状态 }}</td>
            <td>—</td>
            <td class="row-actions">
              <button class="link" type="button" :data-testid="`todo-requisition-pickup-${req.id}`" @click="requisitionPickup(req)">确认领料</button>
            </td>
          </tr>
          <tr v-if="!todo.待办.length && !todo.待付款请领单.length">
            <td colspan="7" class="empty-state">本课程暂无课材领料待办</td>
          </tr>
        </tbody>
      </table></div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import {
  listMaterialRequisitions,
  listPaymentReceipts,
  loadPaymentTodo,
  runReceiptAction,
  runRequisitionAction,
  runTrainingPaymentAction,
  uploadPaymentFile,
} from '@/api/backend-service'
import type {
  MaterialRequisition,
  PaymentImportResult,
  PaymentReceipt,
  PaymentTodo,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string; courseRows: EntryRow[] }>()
const emit = defineEmits<{ changed: [] }>()

const uploader = ref('财务台')
const uploading = ref(false)
const errorMessage = ref('')
const importResult = ref<PaymentImportResult | null>(null)
const receipts = ref<PaymentReceipt[]>([])
const receiptStatus = ref('')
const receiptStatuses = ['已入账', '待财务人工处理', '已领料', '已退款']
const requisitions = ref<MaterialRequisition[]>([])

type ActiveAction = { id: number; kind: 'reassign' | 'refund' }
const activeAction = ref<ActiveAction | null>(null)
const actionForm = ref<{ requisition_id: number | ''; handler: string; authority: string }>({
  requisition_id: '', handler: '', authority: '',
})

const todo = ref<PaymentTodo | null>(null)
const selectedCourse = ref<number | null>(null)

function receiptLabel(id: number | null): string {
  if (!id) return '—'
  const req = requisitions.value.find((item) => Number(item.id) === Number(id))
  return req ? req.请领单号 : `#${id}`
}
function requisitionLabel(id: number | null): string { return receiptLabel(id) }
function pendingRequisitions(receipt: PaymentReceipt): MaterialRequisition[] {
  return requisitions.value.filter((req) =>
    req.状态 === '待付款' &&
    (!receipt.课程ID || Number(req.课程ID) === Number(receipt.课程ID)) &&
    Math.abs(Number(req.定额金额) - Number(receipt.实付金额)) < 0.005)
}

async function loadReceipts(): Promise<void> {
  errorMessage.value = ''
  try {
    const [receiptPayload, reqPayload] = await Promise.all([
      listPaymentReceipts(receiptStatus.value ? { status: receiptStatus.value } : {}),
      listMaterialRequisitions(),
    ])
    receipts.value = receiptPayload.items
    requisitions.value = reqPayload.items
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '实付回执读取失败'
  }
}

async function onFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  errorMessage.value = ''
  uploading.value = true
  try {
    const content = await file.text()
    const result = await uploadPaymentFile({ file_name: file.name, content, uploader: uploader.value })
    importResult.value = result.entry
    if (!result.ok) errorMessage.value = result.message
    await loadReceipts()
    emit('changed')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '报账文件上传失败'
  } finally {
    uploading.value = false
    input.value = ''
  }
}

function startReassign(receipt: PaymentReceipt): void {
  activeAction.value = { id: receipt.id, kind: 'reassign' }
  actionForm.value = { requisition_id: pendingRequisitions(receipt)[0]?.id ?? '', handler: '', authority: '' }
}
function startRefund(receipt: PaymentReceipt): void {
  activeAction.value = { id: receipt.id, kind: 'refund' }
  actionForm.value = { requisition_id: '', handler: '', authority: '' }
}
async function submitAction(): Promise<void> {
  if (!activeAction.value) return
  errorMessage.value = ''
  try {
    const body = activeAction.value.kind === 'reassign'
      ? {
          action: '重认款项',
          handler: actionForm.value.handler,
          authority: actionForm.value.authority,
          requisition_id: Number(actionForm.value.requisition_id),
        }
      : { action: '原路退款', handler: actionForm.value.handler, authority: actionForm.value.authority }
    const result = await runReceiptAction(activeAction.value.id, body)
    if (!result.ok) throw new Error(result.message)
    activeAction.value = null
    await loadReceipts()
    emit('changed')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

async function pickupReceipt(receipt: PaymentReceipt): Promise<void> {
  errorMessage.value = ''
  try {
    const result = await runReceiptAction(receipt.id, {
      action: '确认领料', handler: uploader.value, course_id: receipt.课程ID ?? undefined,
    })
    if (!result.ok) throw new Error(result.message)
    await loadReceipts()
    emit('changed')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '领料失败'
  }
}
async function deliverReceipt(receipt: PaymentReceipt): Promise<void> {
  errorMessage.value = ''
  try {
    const result = await runReceiptAction(receipt.id, {
      action: '确认配送', handler: uploader.value, course_id: receipt.课程ID ?? undefined,
    })
    if (!result.ok) throw new Error(result.message)
    await loadReceipts()
    emit('changed')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '配送确认失败'
  }
}

async function loadTodo(): Promise<void> {
  if (selectedCourse.value == null) return
  errorMessage.value = ''
  try {
    todo.value = await loadPaymentTodo(selectedCourse.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '课程课材待办读取失败'
  }
}
async function trainingPickup(receipt: PaymentReceipt): Promise<void> {
  if (selectedCourse.value == null) return
  errorMessage.value = ''
  try {
    const result = await runTrainingPaymentAction(selectedCourse.value, {
      action: '确认领料', receipt_id: receipt.id, handler: '课程端',
    })
    if (!result.ok) throw new Error(result.message)
    await loadTodo()
    emit('changed')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '领料失败'
  }
}
async function trainingDeliver(receipt: PaymentReceipt): Promise<void> {
  if (selectedCourse.value == null) return
  errorMessage.value = ''
  try {
    const result = await runTrainingPaymentAction(selectedCourse.value, {
      action: '确认配送', receipt_id: receipt.id, handler: '课程端',
    })
    if (!result.ok) throw new Error(result.message)
    await loadTodo()
    emit('changed')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '配送确认失败'
  }
}
async function requisitionPickup(req: MaterialRequisition): Promise<void> {
  errorMessage.value = ''
  try {
    const result = await runRequisitionAction(req.id, { action: '确认领料', handler: '课程端' })
    if (!result.ok) throw new Error(result.message)
    await loadTodo()
    emit('changed')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '领料失败'
  }
}

onMounted(async () => {
  if (props.moduleKey === 'funding') {
    await loadReceipts()
  } else if (props.moduleKey === 'training') {
    selectedCourse.value = props.courseRows.length ? Number(props.courseRows[0].id) : null
    await loadTodo()
  }
})
</script>

<style scoped>
.payment-panel { margin: 18px 0; }
.payment-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; }
.payment-head h3 { margin: 0 0 4px; font-size: 18px; }
.upload-label { position: relative; overflow: hidden; display: inline-flex; align-items: center; }
.upload-label.disabled { opacity: .6; }
.upload-label input[type='file'] { position: absolute; inset: 0; opacity: 0; cursor: pointer; }
.uploader { border: 1px solid var(--border); border-radius: 6px; padding: 8px; max-width: 140px; }
.import-result { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 12px; margin: 12px 0; }
.reason { color: #b42318; font-size: 12px; }
.action-row td { background: #f7faf8; }
.inline-form { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; }
.inline-form label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.inline-form input, .inline-form select { padding: 6px 10px; border: 1px solid var(--border); border-radius: 6px; }
</style>
