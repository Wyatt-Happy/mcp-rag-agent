import { validTaskId, type TurnTask } from './turnTasks.ts'

export type ConversationStepId = 'intent' | 'scope_resolution' | 'web_search' | 'retrieval' | 'evidence_validation' | 'answer_generation'
export type IntentResult = 'retrieve' | 'reuse' | 'direct' | 'web' | 'mixed' | 'fallback' | 'failed' | 'ok'
export type ConversationStepEvent = { step_id: ConversationStepId; status: 'started' | 'completed'; elapsed_ms: number; result?: IntentResult; task_id?: number }
export type ConversationStep = {
  step_id: ConversationStepId
  status: 'started' | 'completed' | 'failed' | 'cancelled'
  elapsed_ms: number
  result?: IntentResult
  task_id?: number
  reasoning?: string
  reasoningStatus?: 'streaming' | 'done'
  reasoningElapsedMs?: number
}
export type ConversationReasoningEvent = { step_id: 'answer_generation'; task_id?: number } & (
  { status: 'delta'; text: string } | { status: 'done'; elapsed_ms: number }
)
export type SnapshotStep = Omit<ConversationStep, 'reasoningStatus' | 'reasoningElapsedMs'> & {
  reasoning_status?: 'streaming' | 'done'
  reasoning_elapsed_ms?: number
}
export type AgentRoleId = 'orchestrator' | 'document' | 'web' | 'workbook' | 'mcp' | 'compare' | 'verify'
export type ActivityKind = 'narration' | 'dispatch' | 'agent' | 'tool' | 'mcp' | 'workbook' | 'verify'
export type ActivityStatus = 'started' | 'completed' | 'degraded' | 'failed' | 'cancelled'
export type ConversationActivity = {
  action_id: string
  parent_action_id?: string
  kind: ActivityKind
  role: AgentRoleId
  roles?: AgentRoleId[]
  label: string
  detail?: string
  status: ActivityStatus
  elapsed_ms?: number
  task_id?: number
  tool_name?: string
  input_summary?: string
  output_summary?: string
  reasoning?: string
}
export type BusinessToolEvent = { task_id: number; tool: string; status: string; parent_sequence?: number }
export type BusinessRefreshEvent = { task_id: number; source_task_id: number; tool: string; status: string }
export type ConversationRunArtifactsPayload = {
  steps: SnapshotStep[]
  comparison: ConversationComparison | null
  reasoning_deferred: boolean
  activities?: ConversationActivity[]
}
export type ConversationArtifacts = {
  steps: ConversationStep[]
  comparison: ConversationComparison | null
  reasoningDeferred: boolean
  activities: ConversationActivity[]
}
const utf8 = new TextEncoder()
const reasoningBytes = (text: string) => utf8.encode(text).length
export type ComparisonSource = { evidence_id: string; quote: string; version_id: number; locator: Record<string, unknown> }
export type ComparisonClassification = 'same' | 'different' | 'one_sided' | 'not_comparable' | 'insufficient'
export type ComparisonRow = { item: string; classification: ComparisonClassification; left: ComparisonSource | null; right: ComparisonSource | null; note: string }
export type ConversationComparison = {
  schema_version: 1
  coverage: 'retrieved_excerpt_only'
  status: 'completed' | 'insufficient_evidence' | 'needs_clarification'
  rows: ComparisonRow[]
  message: string
}
export type ConversationClarification = {
  schema_version: 1
  request_id: string
  revision: number
  kind: 'comparison_scope' | 'missing_condition'
  question: string
  options: { id: string; label: string }[]
  selection_min: number
  selection_max: number
  expires_at: string
  task_id?: number
  suggestions?: { choices: [string, string]; recommended: 0 | 1 }
}
export type ClarificationAnswerReceipt = { run_id: number; request_id: string; revision: number; status: 'queued'; task_id?: number }

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}
function exact(value: unknown, keys: string[]): value is Record<string, unknown> {
  return record(value) && Object.keys(value).length === keys.length
    && keys.every(key => Object.prototype.hasOwnProperty.call(value, key))
}
function text(value: unknown, min: 0 | 1, max?: number): value is string {
  return typeof value === 'string' && (min === 0 || !!value.trim())
    && (max === undefined || Array.from(value).length <= max)
}
function positive(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}
function requestId(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value)
}
export function isConversationClarification(value: unknown): value is ConversationClarification {
  const task = record(value) && 'task_id' in value
  const suggested = record(value) && 'suggestions' in value
  if (!exact(value, ['schema_version', 'request_id', 'revision', 'kind', 'question', 'options',
    'selection_min', 'selection_max', 'expires_at', ...(task ? ['task_id'] : []), ...(suggested ? ['suggestions'] : [])])
    || value.schema_version !== 1
    || task && (value.kind !== 'missing_condition' || !validTaskId(value.task_id))
    || !requestId(value.request_id) || !positive(value.revision) || !text(value.question, 1)
    || !Array.isArray(value.options) || value.options.length > 20
    || typeof value.expires_at !== 'string' || !/(?:Z|[+-]\d{2}:\d{2})$/.test(value.expires_at)
    || !Number.isFinite(Date.parse(value.expires_at))) return false
  if (suggested) {
    if (!task || !exact(value.suggestions, ['choices', 'recommended'])) return false
    const { choices, recommended } = value.suggestions
    if (!Array.isArray(choices) || choices.length !== 2 || (recommended !== 0 && recommended !== 1)) return false
    for (const choice of choices) {
      if (!text(choice, 1, 100) || choice !== choice.trim() || /(?! )[\p{C}\p{Z}]/u.test(choice)) return false
    }
    if (choices[0].toLowerCase() === choices[1].toLowerCase()) return false
  }
  const ids = new Set<string>()
  for (const option of value.options) {
    if (!exact(option, ['id', 'label']) || typeof option.id !== 'string'
      || !/^version:[1-9]\d{0,18}$/.test(option.id) || !text(option.label, 1, 200) || ids.has(option.id)) return false
    ids.add(option.id)
  }
  return value.kind === 'comparison_scope'
    ? value.options.length > 2 && value.selection_min === 2 && value.selection_max === 2
    : value.kind === 'missing_condition' && value.options.length === 0
      && value.selection_min === 0 && value.selection_max === 0
}
export function isClarificationAnswerReceipt(value: unknown): value is ClarificationAnswerReceipt {
  const task = record(value) && 'task_id' in value
  return exact(value, ['run_id', 'request_id', 'revision', 'status', ...(task ? ['task_id'] : [])])
    && (!task || validTaskId(value.task_id)) && positive(value.run_id)
    && requestId(value.request_id) && positive(value.revision) && value.status === 'queued'
}
export function isConversationStepEvent(value: unknown): value is ConversationStepEvent {
  // Only a completed intent / web search step names its outcome.
  const decided = !!value && typeof value === 'object' && 'result' in value
  const task = !!value && typeof value === 'object' && 'task_id' in value
  return exact(value, ['step_id', 'status', 'elapsed_ms', ...(decided ? ['result'] : []), ...(task ? ['task_id'] : [])])
    && (!task || validTaskId(value.task_id))
    && typeof value.step_id === 'string'
    && ['intent', 'scope_resolution', 'web_search', 'retrieval', 'evidence_validation', 'answer_generation'].includes(value.step_id)
    && (!decided || value.status === 'completed' && (
      value.step_id === 'intent' && ['retrieve', 'reuse', 'direct', 'web', 'mixed', 'fallback', 'failed'].includes(String(value.result))
      || value.step_id === 'web_search' && ['ok', 'failed'].includes(String(value.result))))
    && (value.status === 'started' || value.status === 'completed')
    && typeof value.elapsed_ms === 'number' && Number.isSafeInteger(value.elapsed_ms) && value.elapsed_ms >= 0
    && (value.status !== 'started' || value.elapsed_ms === 0)
}
export function isConversationReasoningEvent(value: unknown): value is ConversationReasoningEvent {
  if (!record(value) || value.step_id !== 'answer_generation'
      || 'task_id' in value && !validTaskId(value.task_id)) return false
  const fields = ['step_id', 'status', ...('task_id' in value ? ['task_id'] : [])]
  if (value.status === 'delta') {
    return exact(value, [...fields, 'text']) && typeof value.text === 'string'
      && value.text.length > 0 && value.text.length <= 16384 && reasoningBytes(value.text) <= 16384
  }
  return value.status === 'done' && exact(value, [...fields, 'elapsed_ms'])
    && nonnegative(value.elapsed_ms)
}
function nonnegative(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}
function isSnapshotStep(value: unknown): value is SnapshotStep {
  if (!record(value)) return false
  const { reasoning, reasoning_status, reasoning_elapsed_ms, ...step } = value
  if (step.status === 'failed' || step.status === 'cancelled') {
    if (!isConversationStepEvent({ ...step, status: 'started' })) return false
  } else if (!isConversationStepEvent(step)) return false
  if (!('reasoning' in value || 'reasoning_status' in value || 'reasoning_elapsed_ms' in value)) return true
  return step.step_id === 'answer_generation' && typeof reasoning === 'string'
    && reasoning.length > 0
    && (reasoning_status === 'done' || reasoning_status === 'streaming' && step.status === 'started')
    && (!('reasoning_elapsed_ms' in value) || reasoning_status === 'done' && nonnegative(reasoning_elapsed_ms))
}
const AGENT_ROLES = new Set<AgentRoleId>(['orchestrator', 'document', 'web', 'workbook', 'mcp', 'compare', 'verify'])
const ACTIVITY_KINDS = new Set<ActivityKind>(['narration', 'dispatch', 'agent', 'tool', 'mcp', 'workbook', 'verify'])
const ACTIVITY_STATUSES = new Set<ActivityStatus>(['started', 'completed', 'degraded', 'failed', 'cancelled'])
const BUSINESS_STATUSES = new Set(['ok', 'no_record', 'not_found', 'unavailable', 'denied', 'failed', 'error', 'timeout'])
const ACTIVITY_ALLOWED_KEYS = new Set([
  'action_id', 'parent_action_id', 'kind', 'role', 'roles', 'label', 'detail',
  'status', 'elapsed_ms', 'task_id', 'tool_name', 'input_summary', 'output_summary', 'reasoning',
])
const ACTION_ID_RE = /^[A-Za-z0-9:._-]{1,80}$/

export function isBusinessToolEvent(value: unknown): value is BusinessToolEvent {
  return (exact(value, ['task_id', 'tool', 'status'])
      || exact(value, ['task_id', 'tool', 'status', 'parent_sequence']) && positive(value.parent_sequence))
    && validTaskId(value.task_id)
    && text(value.tool, 1, 120)
    && typeof value.status === 'string' && BUSINESS_STATUSES.has(value.status)
}

export function isBusinessRefreshEvent(value: unknown): value is BusinessRefreshEvent {
  return exact(value, ['task_id', 'source_task_id', 'tool', 'status'])
    && validTaskId(value.task_id)
    && validTaskId(value.source_task_id) && value.source_task_id < value.task_id
    && text(value.tool, 1, 120)
    && typeof value.status === 'string' && BUSINESS_STATUSES.has(value.status)
}

export function businessToolToActivity(event: BusinessToolEvent, sequence: number): ConversationActivity {
  const status: ActivityStatus = event.status === 'ok' ? 'completed'
    : ['no_record', 'not_found', 'unavailable'].includes(event.status) ? 'degraded' : 'failed'
  const detail = event.status === 'ok' ? '已获取授权回执'
    : event.status === 'no_record' || event.status === 'not_found' ? '未查询到对应记录'
    : event.status === 'unavailable' ? '当前服务不可用或未接入'
    : event.status === 'denied' ? '当前权限不允许访问'
    : '业务查询未完成'
  return {
    action_id: `bt:${event.task_id}:${sequence}`,
    ...(event.parent_sequence && event.parent_sequence < sequence
      ? { parent_action_id: `bt:${event.task_id}:${event.parent_sequence}` } : {}),
    kind: 'mcp',
    role: 'mcp',
    label: `调用业务工具 ${event.tool}`,
    detail,
    status,
    task_id: event.task_id,
    tool_name: event.tool,
  }
}

export function businessRefreshToActivity(event: BusinessRefreshEvent, sequence: number): ConversationActivity {
  const status: ActivityStatus = event.status === 'ok' ? 'completed' : 'degraded'
  return {
    action_id: `br:${event.task_id}:${sequence}`,
    parent_action_id: `task:${event.source_task_id}`,
    kind: 'mcp',
    role: 'mcp',
    label: `续查关联业务 ${event.tool}`,
    detail: event.status === 'ok' ? '已复核关联状态' : '关联状态已变更或受限',
    status,
    task_id: event.task_id,
    tool_name: event.tool,
  }
}

// A completed tool receipt is evidence of a business lookup. Planning and
// narration can have the same role, including after a failed or denied call.
export function hasBusinessOnlyReceipt(activities: readonly ConversationActivity[] = [],
  steps: readonly ConversationStep[] = [], taskId?: number) {
  const relevant = (item: { task_id?: number }) =>
    taskId === undefined || item.task_id === undefined || item.task_id === taskId
  return activities.some(item => item.kind === 'mcp' && item.role === 'mcp' && item.status === 'completed'
      && !!item.tool_name && (taskId === undefined || item.task_id === taskId))
    && !activities.some(item => relevant(item) && ['document', 'workbook', 'web'].includes(item.role))
    && !steps.some(step => relevant(step) && ['retrieval', 'evidence_validation', 'web_search'].includes(step.step_id))
}

export const ACTIVITY_GROUP_LIMIT = 40
const REPORT_ROLES = new Set(['orchestrator', 'verify', 'document', 'web', 'mcp'])
const REPORT_KEYS = new Set(['action_id', 'kind', 'role', 'label', 'status', 'task_id'])

export function isConversationActivityEvent(value: unknown, sequence?: number): value is ConversationActivity {
  if (!record(value)) return false
  const keys = Object.keys(value)
  if (!keys.length || keys.some(key => !ACTIVITY_ALLOWED_KEYS.has(key))) return false
  if (typeof value.action_id !== 'string' || !ACTION_ID_RE.test(value.action_id)) return false
  if ('parent_action_id' in value && (typeof value.parent_action_id !== 'string' || !ACTION_ID_RE.test(value.parent_action_id))) return false
  if (typeof value.kind !== 'string' || !ACTIVITY_KINDS.has(value.kind as ActivityKind)) return false
  if (typeof value.role !== 'string' || !AGENT_ROLES.has(value.role as AgentRoleId)) return false
  if (value.kind === 'narration') {
    // Public milestones are immutable. Do not accept a model trace or tool input as a report.
    const id = Number(value.action_id.slice('report:'.length))
    if (!positive(id) || value.action_id !== `report:${id}` || sequence !== undefined && id !== sequence
        || !REPORT_ROLES.has(value.role) || keys.some(key => !REPORT_KEYS.has(key))
        || value.status !== 'completed' && value.status !== 'degraded') return false
  } else if (value.action_id.startsWith('report:')) return false
  if ('roles' in value) {
    if (!Array.isArray(value.roles) || value.roles.length < 1 || value.roles.length > 4
        || value.roles.some(role => typeof role !== 'string' || !AGENT_ROLES.has(role as AgentRoleId))) return false
  }
  if (!text(value.label, 1, 200)) return false
  for (const field of ['detail', 'input_summary', 'output_summary'] as const) {
    if (field in value && !text(value[field], 0, 400)) return false
  }
  if ('tool_name' in value && !text(value.tool_name, 1, 120)) return false
  if ('elapsed_ms' in value && !nonnegative(value.elapsed_ms)) return false
  if ('task_id' in value && !validTaskId(value.task_id)) return false
  if ('reasoning' in value && (typeof value.reasoning !== 'string' || !value.reasoning)) return false
  return typeof value.status === 'string' && ACTIVITY_STATUSES.has(value.status as ActivityStatus)
}

// Legacy runs can lack a task list. Once a plan is present its task ids are contiguous.
export function belongsToTurn(taskId: number | undefined, taskCount: number) {
  return taskId === undefined || validTaskId(taskId) && (!taskCount || taskId <= taskCount)
}

export function isConversationRunArtifacts(value: unknown, taskCount = 0): value is ConversationRunArtifactsPayload {
  const hasActivities = record(value) && 'activities' in value
  const expectedKeys = ['steps', 'comparison', 'reasoning_deferred', ...(hasActivities ? ['activities'] : [])]
  if (!exact(value, expectedKeys) || typeof value.reasoning_deferred !== 'boolean'
      || !Array.isArray(value.steps)
      || value.comparison !== null && !isConversationComparison(value.comparison)) return false
  const seen = new Set<string>()
  for (const step of value.steps) {
    // The fixed step vocabulary plus uniqueness bounds each task independently.
    if (!isSnapshotStep(step) || !belongsToTurn(step.task_id, taskCount)) return false
    const key = `${step.task_id ?? 0}:${step.step_id}`
    if (seen.has(key)) return false
    seen.add(key)
    if (value.reasoning_deferred && step.reasoning !== undefined) return false
  }
  if (hasActivities) {
    if (!Array.isArray(value.activities)) return false
    const seenActions = new Set<string>()
    const counts = new Map<string, number>()
    let lastReport = 0
    for (const item of value.activities) {
      if (!isConversationActivityEvent(item) || seenActions.has(item.action_id)
          || !belongsToTurn(item.task_id, taskCount)) return false
      const group = `${item.task_id ?? 0}:${item.kind === 'narration' ? 'reports' : 'tools'}`
      const count = (counts.get(group) ?? 0) + 1
      if (count > ACTIVITY_GROUP_LIMIT) return false
      counts.set(group, count)
      if (item.kind === 'narration') {
        const id = Number(item.action_id.slice('report:'.length))
        if (id <= lastReport) return false
        lastReport = id
      }
      seenActions.add(item.action_id)
      if (value.reasoning_deferred && item.reasoning !== undefined) return false
    }
  }
  return true
}
export function partitionTurnArtifacts<T extends TurnTask>(tasks: T[] = [], steps: ConversationStep[] = [],
  activities: ConversationActivity[] = []) {
  // Single answers keep the original reactive arrays, including the unscoped plan.
  const sections = tasks.length > 1
    ? tasks.map(task => ({ task, steps: [] as ConversationStep[], activities: [] as ConversationActivity[] }))
    : []
  if (!sections.length) return { global: { steps, activities }, sections }
  const global = { steps: [] as ConversationStep[], activities: [] as ConversationActivity[] }
  // Keep source order inside each stream. A missing owner must never become a global event.
  const owner = (id?: number) => id === undefined ? global : sections[id - 1]
  for (const step of steps) owner(step.task_id)?.steps.push(step)
  for (const item of activities) owner(item.task_id)?.activities.push(item)
  return { global, sections }
}
export function normalizeRunArtifacts(payload?: ConversationRunArtifactsPayload): ConversationArtifacts {
  return {
    steps: payload?.steps.map(({ reasoning_status, reasoning_elapsed_ms, ...step }) => ({
      ...step, ...(reasoning_status ? { reasoningStatus: reasoning_status } : {}),
      ...(reasoning_elapsed_ms !== undefined ? { reasoningElapsedMs: reasoning_elapsed_ms } : {}),
    })) ?? [],
    comparison: payload?.comparison ?? null,
    reasoningDeferred: payload?.reasoning_deferred ?? false,
    activities: payload?.activities?.map(item => ({ ...item, ...(item.roles ? { roles: [...item.roles] } : {}) })) ?? [],
  }
}
function isComparisonSource(value: unknown): value is ComparisonSource | null {
  return value === null || exact(value, ['evidence_id', 'quote', 'version_id', 'locator'])
    && typeof value.evidence_id === 'string' && /^evidence:[1-9]\d*$/.test(value.evidence_id)
    && text(value.quote, 1) && typeof value.version_id === 'number'
    && Number.isSafeInteger(value.version_id) && value.version_id > 0 && record(value.locator)
}
function isComparisonRow(value: unknown): value is ComparisonRow {
  if (!exact(value, ['item', 'classification', 'left', 'right', 'note'])
    || !text(value.item, 1) || !text(value.note, 0)
    || typeof value.classification !== 'string'
    || !['same', 'different', 'one_sided', 'not_comparable', 'insufficient'].includes(value.classification)
    || !isComparisonSource(value.left) || !isComparisonSource(value.right)) return false
  const count = Number(value.left !== null) + Number(value.right !== null)
  return (!(value.classification === 'same' || value.classification === 'different') || count === 2)
    && (value.classification !== 'one_sided' || count === 1)
    && !(value.left && value.right && value.left.version_id === value.right.version_id)
}
export function isConversationComparison(value: unknown): value is ConversationComparison {
  if (!(exact(value, ['schema_version', 'coverage', 'status', 'rows', 'message'])
    && value.schema_version === 1 && value.coverage === 'retrieved_excerpt_only'
    && (value.status === 'completed' || value.status === 'insufficient_evidence' || value.status === 'needs_clarification')
    && typeof value.message === 'string' && Array.isArray(value.rows)
    && (value.status === 'completed' ? value.rows.length >= 1 : value.rows.length === 0)
    && value.rows.every(isComparisonRow))) return false
  const rows = value.rows as ComparisonRow[]
  const leftVersions = new Set(rows.flatMap(row => row.left ? [row.left.version_id] : []))
  const rightVersions = new Set(rows.flatMap(row => row.right ? [row.right.version_id] : []))
  return leftVersions.size <= 1 && rightVersions.size <= 1
    && ![...leftVersions].some(id => rightVersions.has(id))
}

export type InterleavedActivityBlock =
  | { kind: 'narrative'; id: string; item: ConversationActivity }
  | {
    kind: 'action_group'
    id: string
    items: ConversationActivity[]
    summary: string
    status: ActivityStatus
    elapsedMs: number
    hasActive: boolean
    hasFailure: boolean
    roles: AgentRoleId[]
  }

const ACTION_STATUS_PRIORITY: Record<ActivityStatus, number> = {
  started: 5,
  failed: 4,
  degraded: 3,
  cancelled: 2,
  completed: 1,
}

export function summarizeActionGroup(items: readonly ConversationActivity[]): string {
  const activeItems = items.filter(item => item.status === 'started')
  if (activeItems.length === 1) {
    const label = activeItems[0]!.label.trim()
    return label.startsWith('正在') ? label : `正在执行 ${label}`
  }
  if (activeItems.length > 1) return `正在执行 ${activeItems.length} 项工具与代理…`

  let agentCount = 0
  let mcpCount = 0
  let docCount = 0
  let workbookCount = 0
  let webCount = 0
  let verifyCount = 0
  let otherCount = 0
  for (const item of items) {
    if (item.kind === 'dispatch' || item.kind === 'agent') agentCount += 1
    else if (item.kind === 'mcp') mcpCount += 1
    else if (item.kind === 'verify' || item.role === 'verify') verifyCount += 1
    else if (item.kind === 'tool' && item.role === 'document') docCount += 1
    else if (item.kind === 'workbook' || item.role === 'workbook') workbookCount += 1
    else if (item.kind === 'tool' && item.role === 'web') webCount += 1
    else otherCount += 1
  }

  const parts: string[] = []
  if (agentCount > 0) parts.push(`调度 ${agentCount} 个代理`)
  if (mcpCount > 0) parts.push(`调用 ${mcpCount} 次业务工具`)
  if (docCount > 0) parts.push(`检索 ${docCount} 次资料`)
  if (workbookCount > 0) parts.push(`处理 ${workbookCount} 次表格`)
  if (webCount > 0) parts.push(`执行 ${webCount} 次公开搜索`)
  if (verifyCount > 0) parts.push(`核验 ${verifyCount} 项结果`)
  if (parts.length && otherCount > 0) parts.push(`运行 ${otherCount} 项操作`)
  if (parts.length) return `已${parts.join('，')}`
  return `已调用 ${items.length} 项工具与代理`
}

export function groupInterleavedActivities(activities: readonly ConversationActivity[]): InterleavedActivityBlock[] {
  const blocks: InterleavedActivityBlock[] = []
  let buffer: ConversationActivity[] = []

  const flush = () => {
    if (!buffer.length) return
    const items = buffer
    buffer = []
    let status: ActivityStatus = 'completed'
    let elapsedMs = 0
    const roleList: AgentRoleId[] = []
    const roleSet = new Set<AgentRoleId>()
    for (const item of items) {
      if (ACTION_STATUS_PRIORITY[item.status] > ACTION_STATUS_PRIORITY[status]) status = item.status
      elapsedMs += item.elapsed_ms ?? 0
      const candidates = item.roles?.length ? item.roles : [item.role]
      for (const role of candidates) {
        if (!roleSet.has(role) && roleList.length < 4) {
          roleSet.add(role)
          roleList.push(role)
        }
      }
    }
    blocks.push({
      kind: 'action_group',
      id: `group:${items[0]!.action_id}`,
      items,
      summary: summarizeActionGroup(items),
      status,
      elapsedMs,
      hasActive: items.some(item => item.status === 'started'),
      hasFailure: items.some(item => item.status === 'failed' || item.status === 'degraded' || item.status === 'cancelled'),
      roles: roleList,
    })
  }

  for (const item of activities) {
    if (item.kind === 'narration') {
      flush()
      blocks.push({ kind: 'narrative', id: `narration:${item.action_id}`, item })
    } else {
      // An older history entry can have task IDs without a separate task list.
      if (buffer.length && buffer[0]!.task_id !== item.task_id) flush()
      buffer.push(item)
    }
  }
  flush()
  return blocks
}

export type TurnCollapseMode = 'live_steps' | 'interrupted_steps' | 'completed_summary' | 'absorbed_interrupted'

export type TurnCollapseInput = {
  key: string
  status: string
  runId?: number | null
  anchorRunId?: number | null
  hasFinalAnswer?: boolean
  answerVisible?: boolean
}

export type TurnCollapsePlanEntry = {
  key: string
  mode: TurnCollapseMode
  absorbedByKey: string | null
  absorbedKeys: string[]
}

const INTERRUPTED_TURN_STATUSES = new Set(['cancelled', 'failed', 'awaiting_input', 'disconnected', 'unknown'])

export function computeConversationCollapsePlan(
  turns: readonly TurnCollapseInput[],
): Record<string, TurnCollapsePlanEntry> {
  const plan: Record<string, TurnCollapsePlanEntry> = {}
  // The server can name either the original question or an interrupted
  // continuation. Never infer continuation from adjacent messages.
  const roots = new Map<number, number>()
  const pending = new Map<number, string[]>()

  for (const entry of turns) {
    const { key, status, runId, anchorRunId } = entry
    // Legacy or redacted task lists have no replacement for the individual answers.
    const mode = INTERRUPTED_TURN_STATUSES.has(status) ? 'interrupted_steps'
      : status === 'completed' && entry.answerVisible !== false && entry.hasFinalAnswer === true
        ? 'completed_summary' : 'live_steps'
    plan[key] = { key, mode, absorbedByKey: null, absorbedKeys: [] }
    if (entry.answerVisible === false || !positive(runId)) continue

    const parent = positive(anchorRunId) && anchorRunId < runId ? roots.get(anchorRunId) : undefined
    const root = parent ?? runId
    if (mode === 'interrupted_steps') {
      roots.set(runId, root)
      const chain = pending.get(root) ?? []
      chain.push(key)
      pending.set(root, chain)
    } else if (mode === 'completed_summary') {
      roots.set(runId, runId)
      if (parent === undefined) continue
      const chain = pending.get(parent) ?? []
      plan[key].absorbedKeys = chain
      for (const previous of chain) {
        plan[previous].mode = 'absorbed_interrupted'
        plan[previous].absorbedByKey = key
      }
      pending.delete(parent)
    }
  }

  return plan
}

export function resolveSummarySectionTaskId(
  sections: readonly { task: TurnTask }[],
): number | null {
  if (sections.length <= 1) return null
  const { task } = sections[sections.length - 1]!
  // A previous non-empty step is not a replacement for a redacted summary.
  return task.final_summary === true && task.status === 'completed' && task.answer?.trim()
    ? task.task_id : null
}
