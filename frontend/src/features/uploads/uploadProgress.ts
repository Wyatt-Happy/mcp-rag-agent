export type UploadIndexNodeKey = 'embedding' | 'index_write' | 'index_verify'
export type UploadIndexNodeStatus = 'pending' | 'queued' | 'running' | 'completed' | 'failed' | 'skipped'

export type UploadIndexNode = {
  key: UploadIndexNodeKey
  status: UploadIndexNodeStatus
  started_at: string | null
  finished_at: string | null
  completed_units: number | null
  total_units: number | null
  reason_code: string | null
}

export type UploadProgress = {
  id: number; upload_id: string; name: string; revision: number; status: string; routing_status: string
  version_id: number | null; version_generation: number | null
  received_bytes: number; total_bytes: number; received_percent: number; progress_percent: number; stage: string
  terminal: boolean; qa_ready: boolean; processing_complete?: boolean; reason_code: string; retry_action: string
  chunk_count: number; updated_at: string; failed_pages?: number[]
  index_attempt?: number | null; nodes?: UploadIndexNode[]
}

export type ActiveUploadSummary = {
  id: string
  name: string
  percent: number
  stageLabel: string
  tone: ProgressTone
  indeterminate?: boolean
  groupId: number | null
  groupName: string
  shareStatus?: string
}

export type ProgressTone = 'active' | 'green' | 'amber' | 'red' | 'muted'

export const uploadStages: Record<string, string> = {
  receiving: '正在接收', received: '已接收，等待处理', classifying: '正在准备处理',
  awaiting_administrator: '等待管理员处理', awaiting_dispatch: '等待解析任务', queued: '解析排队', parsing: '正在解析',
  awaiting_review: '等待自动发布', indexing: '正在索引', index_pending: '待索引或重新核验问答权限',
  qa_ready: '可问答', failed: '处理失败', cancelled: '已取消', model_changed: '模型已变更，需要重新上传',
}

export const uploadMainStages = ['文件接收', '归属与排队', '内容解析', '发布与索引', '可问答'] as const

export const uploadIndexNodeOrder: readonly UploadIndexNodeKey[] = ['embedding', 'index_write', 'index_verify']

export const uploadNodeLabels: Record<UploadIndexNodeKey, string> = {
  embedding: '生成向量',
  index_write: '写入 Milvus',
  index_verify: '复核索引',
}

export const uploadNodeStatusLabels: Record<UploadIndexNodeStatus, string> = {
  pending: '待开始',
  queued: '排队中',
  running: '处理中',
  completed: '已完成',
  failed: '失败',
  skipped: '无需重复执行',
}

const validNodeKeys = new Set<string>(uploadIndexNodeOrder)
const validNodeStatuses = new Set<string>(Object.keys(uploadNodeStatusLabels))
const positive = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) > 0
const nonnegative = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) >= 0
const nullableIso = (value: unknown): value is string | null =>
  value === null || (typeof value === 'string' && value.length > 0 && value.length <= 64 && Number.isFinite(Date.parse(value)))

export function validUploadIndexNode(value: unknown): value is UploadIndexNode {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const node = value as UploadIndexNode
  return typeof node.key === 'string' && validNodeKeys.has(node.key)
    && typeof node.status === 'string' && validNodeStatuses.has(node.status)
    && nullableIso(node.started_at) && nullableIso(node.finished_at)
    && (node.completed_units === null || nonnegative(node.completed_units))
    && (node.total_units === null || nonnegative(node.total_units))
    && (node.reason_code === null || typeof node.reason_code === 'string' && node.reason_code.length <= 128)
}

export function validUploadIndexNodes(value: unknown): value is UploadIndexNode[] {
  if (!Array.isArray(value) || value.length !== uploadIndexNodeOrder.length) return false
  const seen = new Set<string>()
  for (const item of value) {
    if (!validUploadIndexNode(item) || seen.has(item.key)) return false
    seen.add(item.key)
  }
  return seen.size === uploadIndexNodeOrder.length
}

export function validUploadProgress(value: unknown): value is UploadProgress {
  if (!value || typeof value !== 'object') return false
  const row = value as UploadProgress
  const hasNodes = row.nodes !== undefined
  const hasAttempt = row.index_attempt !== undefined
  if (hasNodes && !validUploadIndexNodes(row.nodes)) return false
  if (hasAttempt && row.index_attempt !== null && !nonnegative(row.index_attempt)) return false
  return positive(row.id) && typeof row.upload_id === 'string' && typeof row.name === 'string'
    && positive(row.revision) && typeof row.status === 'string' && typeof row.routing_status === 'string'
    && (row.version_id === null || positive(row.version_id)) && (row.version_generation === null || positive(row.version_generation))
    && nonnegative(row.received_bytes) && positive(row.total_bytes) && row.received_bytes <= row.total_bytes
    && row.received_percent === Math.floor(row.received_bytes * 100 / row.total_bytes)
    && nonnegative(row.progress_percent) && row.progress_percent <= 100
    && typeof row.stage === 'string' && Object.hasOwn(uploadStages, row.stage) && typeof row.terminal === 'boolean'
    && typeof row.qa_ready === 'boolean' && row.qa_ready === (row.stage === 'qa_ready')
    && (row.processing_complete === undefined || typeof row.processing_complete === 'boolean'
      && (!row.processing_complete || row.qa_ready || row.stage === 'indexing' && row.reason_code === 'index_verifying' && !row.terminal))
    && (row.progress_percent === 100) === row.qa_ready
    && typeof row.reason_code === 'string' && ['none', 'reupload', 'contact_administrator'].includes(row.retry_action)
    && (row.failed_pages === undefined || Array.isArray(row.failed_pages) && row.failed_pages.length <= 1000
      && row.failed_pages.every(page => positive(page) && page <= 1000) && new Set(row.failed_pages).size === row.failed_pages.length)
    && nonnegative(row.chunk_count) && typeof row.updated_at === 'string'
}

export function receptionProgress(received: number, total: number) {
  return total > 0 ? Math.min(30, Math.max(0, Math.floor(received * 30 / total))) : 0
}

export function mergeUploadProgressRow(previous: UploadProgress | undefined, incoming: UploadProgress): UploadProgress {
  if (!previous || previous.upload_id !== incoming.upload_id) return incoming
  if (previous.revision > incoming.revision) return previous
  if (previous.revision === incoming.revision) {
    const prevGen = previous.version_generation || 0
    const nextGen = incoming.version_generation || 0
    if (prevGen > nextGen) return previous
    if (previous.stage === 'model_changed') return previous
    // Within the same revision and generation, ignore stale snapshots with a lower attempt count,
    // while still allowing index_attempt to clear to null when readiness/permissions are revoked.
    if (prevGen === nextGen
      && typeof previous.index_attempt === 'number' && typeof incoming.index_attempt === 'number'
      && previous.index_attempt > incoming.index_attempt) {
      return previous
    }
  }
  return incoming
}

export function orderedIndexNodes(row: UploadProgress): UploadIndexNode[] {
  if (!Array.isArray(row.nodes) || !row.nodes.length) return []
  const byKey = new Map(row.nodes.map(node => [node.key, node]))
  return uploadIndexNodeOrder.map(key => byKey.get(key)).filter((node): node is UploadIndexNode => Boolean(node))
}

export function shouldShowIndexNodes(row: UploadProgress): boolean {
  const nodes = orderedIndexNodes(row)
  if (nodes.length !== uploadIndexNodeOrder.length) return false
  if (['awaiting_review', 'index_pending', 'indexing', 'qa_ready'].includes(row.stage)) return true
  return nodes.some(node => node.status !== 'pending')
}

export function mainStageIndex(row: UploadProgress): number {
  if (row.qa_ready || row.stage === 'qa_ready') return 5
  if (row.stage === 'receiving') return 0
  if (['received', 'classifying', 'awaiting_dispatch', 'queued'].includes(row.stage)) return 1
  if (row.stage === 'parsing') return 2
  if (['awaiting_review', 'index_pending', 'indexing'].includes(row.stage)) return 3
  if (row.stage === 'awaiting_administrator') return 1
  // For failed / cancelled / model_changed, pinpoint the furthest stage reached truthfully.
  if (orderedIndexNodes(row).some(node => node.status !== 'pending') || row.progress_percent >= 70) return 3
  if (row.version_id !== null || row.progress_percent >= 30 && row.received_percent === 100 && row.chunk_count > 0) return 2
  if (row.received_percent === 100) return 1
  return 0
}

export function mainStageState(row: UploadProgress, index: number): 'done' | 'current' | 'failed' | 'paused' | 'todo' {
  const at = mainStageIndex(row)
  if (at >= 5) return 'done'
  if (index < at) return 'done'
  if (index > at) return 'todo'
  if (['failed', 'model_changed'].includes(row.stage) || (row.terminal && row.reason_code.startsWith('publication_'))) return 'failed'
  if (['cancelled', 'awaiting_administrator', 'awaiting_review'].includes(row.stage)
    || row.reason_code === 'publication_retry_pending' || (row.stage === 'index_pending' && row.terminal)) {
    return 'paused'
  }
  return 'current'
}

export function progressTone(row: UploadProgress): ProgressTone {
  if (row.qa_ready || row.stage === 'qa_ready') return 'green'
  if (['failed', 'model_changed'].includes(row.stage) || (row.terminal && row.reason_code.startsWith('publication_'))) return 'red'
  if (row.stage === 'cancelled') return 'muted'
  if (row.stage === 'awaiting_administrator' || row.reason_code === 'publication_retry_pending'
    || (row.stage === 'index_pending' && row.terminal)) return 'amber'
  return 'active'
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function formatNodeDuration(startedAt: string | null, finishedAt: string | null): string {
  if (!startedAt || !finishedAt) return ''
  const start = Date.parse(startedAt)
  const end = Date.parse(finishedAt)
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return ''
  const seconds = Math.round((end - start) / 1000)
  if (seconds < 1) return '< 1 秒'
  if (seconds < 60) return `${seconds} 秒`
  const mins = Math.floor(seconds / 60)
  const rem = seconds % 60
  return rem ? `${mins} 分 ${rem} 秒` : `${mins} 分`
}

export function formatNodeUnits(node: UploadIndexNode): string {
  const hasCompleted = typeof node.completed_units === 'number'
  const hasTotal = typeof node.total_units === 'number'
  if (node.key === 'embedding') {
    if (hasCompleted && hasTotal) return `已备齐向量的切块 ${node.completed_units} / ${node.total_units}`
    if (hasTotal) return `共 ${node.total_units} 个切块`
    return ''
  }
  if (node.key === 'index_write') {
    if (hasCompleted && hasTotal) return `已写入 ${node.completed_units} / ${node.total_units} 条`
    if (hasTotal) return `计划写入 ${node.total_units} 条`
    if (hasCompleted) return `已写入 ${node.completed_units} 条`
    return ''
  }
  if (hasCompleted && hasTotal) return `已核验 ${node.completed_units} / ${node.total_units}`
  return ''
}

export function nodePercent(node: UploadIndexNode): number | null {
  if (node.status !== 'running' || typeof node.completed_units !== 'number'
    || typeof node.total_units !== 'number' || node.total_units <= 0) return null
  return Math.min(100, Math.max(0, Math.floor(node.completed_units * 100 / node.total_units)))
}

export function activeNodeSummary(row: UploadProgress): string {
  const nodes = orderedIndexNodes(row)
  if (!nodes.length) return ''
  const focus = nodes.find(node => node.status === 'failed')
    || nodes.find(node => node.status === 'running')
    || nodes.find(node => node.status === 'queued')
  if (!focus) return ''
  const label = uploadNodeLabels[focus.key]
  const units = formatNodeUnits(focus)
  const state = uploadNodeStatusLabels[focus.status]
  return units ? `${label} · ${units}` : `${label} · ${state}`
}

export function showUploadProcessingRow(row: UploadProgress): boolean {
  return !row.qa_ready && !row.processing_complete && !isRowVerifying(row)
    && row.reason_code !== 'readiness_changed'
}

export function isRowActivelyTracked(row: UploadProgress): boolean {
  return !row.terminal && showUploadProcessingRow(row)
}

export function isRowVerifying(row: UploadProgress): boolean {
  return !row.qa_ready && row.stage === 'indexing' && row.reason_code === 'index_verifying'
}
