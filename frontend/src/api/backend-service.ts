import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ==================== 课材付款回执 ====================

export type PaymentReceipt = {
  id: number
  凭证号: string
  经手人: string
  实付金额: number
  实付时间: string
  用途: string
  申请编号: string | null
  课程ID: number | null
  课程名称: string
  请领单ID: number | null
  状态: string
  可用核销: boolean
  可用领料: boolean
  可领实物额度: number
  退款金额: number
  人工处理说明: string | null
  文件名: string
  批次ID: number
  领料时间: string | null
  配送确认时间: string | null
}

export type PaymentImportRow = {
  行号: number
  凭证号: string
  结果: string
  说明: string
  回执ID: number | null
}

export type PaymentImportResult = {
  batch: {
    id: number
    文件名: string
    行数: number
    入账数: number
    跳过数: number
    失败数: number
    状态: string
    结果: PaymentImportRow[]
  }
  results: PaymentImportRow[]
  receipts: PaymentReceipt[]
}

export type MaterialRequisition = {
  id: number
  请领单号: string
  课程ID: number
  课程名称: string
  用途: string
  定额金额: number
  状态: string
  对应凭证号: string | null
  经办人: string
}

export type PaymentTodo = {
  course_id: number
  待办: PaymentReceipt[]
  待付款请领单: MaterialRequisition[]
  待财务人工处理: PaymentReceipt[]
  合计可领: number
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  return (await response.json()) as T
}

export async function uploadPaymentFile(payload: {
  file_name: string
  content: string
  uploader?: string
}): Promise<{ ok: boolean; message: string; entry: PaymentImportResult | null }> {
  return postJson('/api/funding/payment-imports', payload)
}

export async function listPaymentReceipts(
  filters: Record<string, string> = {},
): Promise<{ items: PaymentReceipt[]; total: number }> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/funding/payment-receipts?${query}`)
  if (!response.ok) throw new Error('实付回执读取失败')
  return await response.json()
}

export async function listPaymentImports(): Promise<{ items: PaymentImportResult['batch'][] }> {
  const response = await request('/api/funding/payment-imports')
  if (!response.ok) throw new Error('导入批次读取失败')
  return await response.json()
}

export async function runReceiptAction(
  receiptId: number,
  body: { action: string; handler?: string; authority?: string; requisition_id?: number; course_id?: number; method?: string },
): Promise<{ ok: boolean; message: string; entry: PaymentReceipt | null }> {
  return postJson(`/api/funding/payment-receipts/${receiptId}/actions`, body)
}

export async function listMaterialRequisitions(
  courseId?: number,
): Promise<{ items: MaterialRequisition[]; total: number }> {
  const query = courseId ? `?course_id=${courseId}` : ''
  const response = await request(`/api/training/material-requisitions${query}`)
  if (!response.ok) throw new Error('课材请领单读取失败')
  return await response.json()
}

export async function loadPaymentTodo(courseId: number): Promise<PaymentTodo> {
  const response = await request(`/api/training/${courseId}/payment-todo`)
  if (!response.ok) throw new Error('课程课材待办读取失败')
  return await response.json()
}

export async function runTrainingPaymentAction(
  courseId: number,
  body: { action: string; receipt_id?: number; requisition_id?: number; handler?: string },
): Promise<{ ok: boolean; message: string; entry: unknown }> {
  return postJson(`/api/training/${courseId}/payment-actions`, body)
}

export async function runRequisitionAction(
  requisitionId: number,
  body: { action: string; handler?: string },
): Promise<{ ok: boolean; message: string; entry: MaterialRequisition | null }> {
  return postJson(`/api/training/material-requisitions/${requisitionId}/actions`, body)
}
