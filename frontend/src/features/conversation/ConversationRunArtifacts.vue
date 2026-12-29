<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { groupInterleavedActivities, hasBusinessOnlyReceipt, partitionTurnArtifacts } from './conversationArtifacts'
import type {
  AgentRoleId,
  ConversationActivity,
  ConversationStep,
  ConversationStepId,
  ConversationComparison,
  ComparisonClassification,
  IntentResult,
  InterleavedActivityBlock,
} from './conversationArtifacts'
import type { TurnTask } from './turnTasks'
import ConversationReasoningText from './ConversationReasoningText.vue'

type EvidenceSource =
  | {
    kind: 'file'
    key: string
    versionId: number
    title: string
    hits: number
    locator: Record<string, unknown>
  }
  | {
    kind: 'web'
    key: string
    url: string
    host: string
    title: string
    hits: number
  }

const props = withDefaults(defineProps<{
  steps: ConversationStep[]
  comparison: ConversationComparison | null
  tasks?: TurnTask[]
  plannedCount?: number
  activities?: ConversationActivity[]
  citations?: Record<string, unknown>[]
  runStatus?: string
  hasAnswer?: boolean
  reduceMotion?: boolean
  initiallyExpanded?: boolean
  historical?: boolean
  reasoningDeferred?: boolean
  processCollapsed?: boolean
}>(), {
  tasks: () => [],
  activities: () => [],
  citations: () => [],
  runStatus: 'completed',
  hasAnswer: false,
  reduceMotion: false,
  initiallyExpanded: false,
  processCollapsed: false,
})
const emit = defineEmits<{ preview: [versionId: number, locator: Record<string, unknown>]; loadReasoning: [] }>()
const stepsId = useId()
const automaticOpen = ref(false)
const manualOpen = ref<boolean | null>(null)
const stepsExpanded = computed(() => manualOpen.value ?? automaticOpen.value)
const taskOverrides = ref<Partial<Record<number, boolean>>>({})
const openActivityIds = ref(new Set<string>())
const openStepReasoning = ref<Record<string, boolean>>({})
const openActionGroups = ref<Record<string, boolean>>({})
const openStepGroups = ref<Record<number, boolean>>({})
const showAllEvidence = ref(false)
const fullReasoning = ref(false)

const phase = computed(() => {
  if (props.runStatus === 'completed' || props.runStatus === 'failed' || props.runStatus === 'cancelled') return props.runStatus
  if (['awaiting_input', 'disconnected', 'unknown'].includes(props.runStatus)) return 'paused'
  return 'running'
})
const hasTrace = computed(() => props.steps.length > 0 || props.activities.length > 0 || props.tasks.length > 1)
const reportCount = computed(() => props.activities.filter(item => item.kind === 'narration').length)
const hasReports = computed(() => reportCount.value > 0)
const reportedTasks = computed(() => new Set(props.activities.filter(item => item.kind === 'narration').map(item => item.task_id)))
const activeStep = computed(() => props.steps.find(step => step.status === 'started'))
const activeActivity = computed(() => props.activities.find(item => item.status === 'started'))
// Each answer section receives its own task. A standalone history entry may
// omit task 1. Never fold a mixed, interrupted or degraded trace into success.
const sectionId = computed(() => props.tasks.length === 1 ? props.tasks[0].task_id : undefined)
const singleCompleted = computed(() => {
  const id = sectionId.value ?? 1
  return phase.value === 'completed' && !props.comparison && props.tasks.length <= 1
    && props.tasks.every(task => task.status === 'completed') && reportedTasks.value.has(id)
    && props.steps.every(step => (!step.task_id || step.task_id === id) && stepState(step) === 'completed')
    && props.activities.every(item => (!item.task_id || item.task_id === id) && item.status === 'completed')
})
const planned = computed(() => (props.plannedCount ?? 0) > 1 && phase.value === 'completed'
  && props.steps.every(step => stepState(step) === 'completed' && !step.task_id)
  && props.activities.every(item => item.status === 'completed' && !item.task_id))
const inlineInterleaved = computed(() =>
  hasReports.value && !planned.value && !props.comparison
)
const groupSteps = computed(() => hasReports.value)
const interruptedBadge = computed(() => {
  if (phase.value === 'paused') {
    return { state: 'paused', text: props.runStatus === 'awaiting_input' ? '等待补充信息' : '已暂停，等待恢复' }
  }
  if (phase.value === 'cancelled') return { state: 'cancelled', text: '已中止，停在当前步骤' }
  if (phase.value === 'failed') return { state: 'failed', text: '未完成，停在当前步骤' }
  return null
})
const autoMode = computed(() => {
  if (!hasTrace.value) return 'empty'
  if (inlineInterleaved.value) return 'reports'
  if (singleCompleted.value || planned.value) return 'summary'
  if (hasReports.value) return 'reports'
  if (props.historical) return 'summary'
  if (phase.value === 'failed' || phase.value === 'cancelled') return 'interrupted'
  if (phase.value === 'paused'
      || phase.value === 'running' && !props.hasAnswer && activeStep.value?.reasoningStatus !== 'done') return 'live'
  return 'summary'
})
watch([autoMode, () => props.reduceMotion], ([mode, reduced], previous, cleanup) => {
  if (mode === 'empty') {
    automaticOpen.value = false
    manualOpen.value = null
    taskOverrides.value = {}
    openActivityIds.value.clear()
    openStepReasoning.value = {}
    openActionGroups.value = {}
    openStepGroups.value = {}
    showAllEvidence.value = false
    fullReasoning.value = false
  } else if (mode === 'interrupted' || mode === 'live' || mode === 'reports') {
    if (mode === 'interrupted' && previous?.[0] !== mode) manualOpen.value = null
    automaticOpen.value = true
  } else if (props.initiallyExpanded && !previous?.[0]) {
    manualOpen.value = true
  } else if (automaticOpen.value) {
    if (reduced || manualOpen.value !== null) automaticOpen.value = false
    else {
      const timer = setTimeout(() => { automaticOpen.value = false }, 450)
      cleanup(() => clearTimeout(timer))
    }
  }
}, { immediate: true })
function pinOpen() {
  if (stepsExpanded.value) manualOpen.value = true
}
function toggleTimeline() {
  manualOpen.value = !stepsExpanded.value
  loadOnOpen(manualOpen.value)
}
function loadOnOpen(open: boolean) {
  if (open && props.reasoningDeferred) emit('loadReasoning')
}
function isStepReasoningOpen(step: ConversationStep) {
  if (!step.reasoning) return false
  const explicit = openStepReasoning.value[stepKey(step)]
  if (explicit !== undefined) return explicit
  if (hasReports.value) return false
  if (step.reasoningStatus === 'streaming') return true
  if (!props.historical && (phase.value === 'failed' || phase.value === 'cancelled')) return true
  return false
}
function toggleStepReasoning(step: ConversationStep) {
  pinOpen()
  const next = !isStepReasoningOpen(step)
  openStepReasoning.value[stepKey(step)] = next
  if (next) fullReasoning.value = true
}
function expandReasoning(step?: ConversationStep) {
  pinOpen()
  fullReasoning.value = true
  if (step) openStepReasoning.value[stepKey(step)] = true
}
function toggleActivity(actionId: string) {
  pinOpen()
  if (!openActivityIds.value.delete(actionId)) openActivityIds.value.add(actionId)
}
watch(() => props.activities, activities => {
  for (const id of openActivityIds.value) {
    if (!activities.some(item => item.action_id === id)) openActivityIds.value.delete(id)
  }
})
function hasActivityDetails(item: ConversationActivity) {
  return Boolean(item.reasoning || item.input_summary || item.output_summary)
}
type ActionGroupBlock = Extract<InterleavedActivityBlock, { kind: 'action_group' }>
function isActionGroupOpen(block: ActionGroupBlock) {
  const explicit = openActionGroups.value[block.id]
  if (explicit !== undefined) return explicit
  if (block.hasActive || block.hasFailure || phase.value !== 'completed') return true
  return !hasReports.value
}
function toggleActionGroup(block: ActionGroupBlock) {
  pinOpen()
  openActionGroups.value[block.id] = !isActionGroupOpen(block)
  loadOnOpen(openActionGroups.value[block.id])
}
function isStepGroupOpen(task: TurnTask | null, steps: ConversationStep[]) {
  if (!groupSteps.value) return true
  const key = task?.task_id ?? 0
  const explicit = openStepGroups.value[key]
  if (explicit !== undefined) return explicit
  return steps.some(step => stepState(step) !== 'completed' || step.reasoningStatus === 'streaming')
}
function toggleStepGroup(task: TurnTask | null, steps: ConversationStep[]) {
  pinOpen()
  const key = task?.task_id ?? 0
  openStepGroups.value[key] = !isStepGroupOpen(task, steps)
  loadOnOpen(openStepGroups.value[key])
}
function stepGroupSummary(steps: ConversationStep[]) {
  const active = steps.find(step => step.status === 'started')
  if (active) return `正在${stepLabels[active.step_id]}…`
  if (steps.some(step => step.status !== 'completed')) return `已处理 ${steps.length} 个步骤（含未完成项）`
  if (steps.some(step => stepState(step) === 'degraded')) return `已处理 ${steps.length} 个步骤（含提示）`
  return `已完成 ${steps.length} 个处理步骤`
}
function stepGroupStatus(steps: ConversationStep[]) {
  if (steps.some(step => step.status === 'started')) return 'started'
  if (steps.some(step => step.status === 'failed')) return 'failed'
  if (steps.some(step => step.status === 'cancelled' || step.result === 'failed' || step.result === 'fallback')) return 'degraded'
  return 'completed'
}
function activityLabel(item: ConversationActivity) {
  if (item.kind !== 'narration' || !item.task_id || (!props.tasks.length && !singleCompleted.value)) return item.label
  const prefix = `第 ${item.task_id} 项，`
  return item.label.startsWith(prefix) ? item.label.slice(prefix.length) || item.label : item.label
}

const comparisonViews = [{ id: 'results', label: '对比结果' }, { id: 'review', label: '待核对清单' }] as const
const comparisonView = ref<'results' | 'review'>('results')
const reviewRows = computed(() => props.comparison?.rows.filter(row => row.classification !== 'same' || !!row.note.trim()) || [])
function comparisonViewKey(event: KeyboardEvent) {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.isComposing
    || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)
    || (event.target as HTMLElement | null)?.getAttribute('role') !== 'tab') return
  event.preventDefault()
  const index = comparisonViews.findIndex(view => view.id === comparisonView.value)
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? comparisonViews.length - 1
    : (index + (event.key === 'ArrowRight' ? 1 : -1) + comparisonViews.length) % comparisonViews.length
  comparisonView.value = comparisonViews[next]!.id
  const tabs = event.currentTarget as HTMLElement
  tabs.querySelector<HTMLButtonElement>(`[data-comparison-view="${comparisonView.value}"]`)?.focus()
}

const roleBadgeMeta: Record<AgentRoleId, { code: string; label: string }> = {
  orchestrator: { code: '控', label: '总控调度' },
  document: { code: '文', label: '文档取证' },
  web: { code: '网', label: '公开搜索' },
  workbook: { code: '表', label: '工作簿' },
  mcp: { code: 'M', label: '业务 MCP' },
  compare: { code: '对', label: '对照推导' },
  verify: { code: '核', label: '独立核验' },
}
const stepRoleMap: Record<ConversationStepId, AgentRoleId> = {
  scope_resolution: 'orchestrator',
  intent: 'orchestrator',
  web_search: 'web',
  retrieval: 'document',
  evidence_validation: 'verify',
  answer_generation: 'compare',
}
const stepLabels: Record<ConversationStepId, string> = {
  intent: '意图判断', scope_resolution: '确认资料范围', web_search: '公开联网搜索', retrieval: '检索资料', evidence_validation: '核验引用证据', answer_generation: '生成回答',
}
const intentLabels: Record<IntentResult, string> = {
  retrieve: '需要检索资料', reuse: '沿用上一轮依据', direct: '直接回答', web: '需要联网搜索',
  mixed: '按任务选择来源', fallback: '未识别明确路径，按可用信息回答', failed: '判断失败，按检索处理',
  ok: '已取得网页结果',
}
function resultLabel(step: ConversationStep) {
  if (step.step_id === 'web_search' && step.result === 'failed') return '未取得网页结果'
  if (step.step_id === 'intent' && (step.result === 'direct' || step.result === 'retrieve')
    && !props.citations.length && (!grouped.value || step.task_id !== undefined)
    && hasBusinessOnlyReceipt(props.activities, props.steps, step.task_id)) return '查询业务'
  return step.result ? intentLabels[step.result] : statusLabels[step.status]
}
const stepKey = (step: ConversationStep) => `${step.task_id || 0}:${step.step_id}`
const seconds = (ms: number) => `${(ms / 1000).toFixed(1)} 秒`
function stepState(step: ConversationStep) {
  return step.result === 'failed' || step.result === 'fallback' ? 'degraded' : step.status
}
const statusLabels: Record<ConversationStep['status'], string> = {
  started: '进行中', completed: '已完成', failed: '未完成', cancelled: '已中止',
}
const measuredSteps = computed(() => props.steps.filter(step => step.status === 'completed'))
const measuredTime = (steps: ConversationStep[]) => steps.reduce((sum, step) => sum + step.elapsed_ms, 0)
const activityTime = (items: ConversationActivity[]) => items.reduce((sum, item) => sum + (item.elapsed_ms ?? 0), 0)
// SSE steps carry durations, not the run's start time. Measure only this
// connection, never add historical steps or parallel actions to a live clock.
const timingLive = computed(() => !props.historical &&
  ['queued', 'running', 'retrieving', 'answering'].includes(props.runStatus))
const observedSeconds = ref(0)
watch(timingLive, (live, _, cleanup) => {
  if (!live) return
  const start = performance.now()
  observedSeconds.value = 0
  const timer = setInterval(() => {
    observedSeconds.value = Math.floor((performance.now() - start) / 1000)
  }, 1000)
  cleanup(() => clearInterval(timer))
}, { immediate: true })
const durationLabel = computed(() => {
  if (timingLive.value) return `${props.hasAnswer ? '本次用时' : '本次等待'} ${observedSeconds.value} 秒`
  if (measuredSteps.value.length) return `步骤累计 ${seconds(measuredTime(measuredSteps.value))}`
  const activityMs = activityTime(props.activities)
  return activityMs > 0 ? `活动累计 ${seconds(activityMs)}` : ''
})
const totalReasoningMs = computed(() => props.steps.reduce((total, step) => total + (step.reasoningElapsedMs ?? 0), 0))
const grouped = computed(() => props.tasks.length > 1)
const activeTask = computed(() => grouped.value ? props.tasks.find(task => task.status === 'running') : undefined)
const finishedTasks = computed(() => props.tasks.filter(task => task.status === 'completed').length)
const progress = computed(() => grouped.value
  ? activeTask.value ? `任务 ${activeTask.value.task_id}/${props.tasks.length}` : `${finishedTasks.value}/${props.tasks.length} 项` : '')
const completedActivityCount = computed(() => props.activities.filter(item => item.kind !== 'narration' && item.status !== 'started').length)
const title = computed(() => {
  if (phase.value === 'completed') {
    if (planned.value) return `已拆分为 ${props.plannedCount} 项`
    if (singleCompleted.value) return sectionId.value ? `第 ${sectionId.value} 项 · 已完成` : '已完成 · 1 项'
    if (hasReports.value) return `已完成 · ${reportCount.value} 条阶段汇报`
    if (measuredSteps.value.length) return `已完成 ${measuredSteps.value.length} 个步骤`
    if (completedActivityCount.value) return `已完成 · ${completedActivityCount.value} 次动态动作`
    return '已完成'
  }
  if (phase.value === 'cancelled') return '问答已中止'
  if (phase.value === 'failed') return '问答未完成'
  if (phase.value === 'paused') return props.runStatus === 'awaiting_input' ? '等待补充信息' : '等待恢复问答'
  if (activeStep.value?.reasoningStatus === 'streaming') return '正在深度思考…'
  if (activeActivity.value) return activeActivity.value.label
  if (activeStep.value) return `正在${stepLabels[activeStep.value.step_id]}…`
  return props.hasAnswer ? '正在输出回答…' : '正在处理问题…'
})
const phaseMarks = { running: '', completed: '✓', paused: 'Ⅱ', failed: '!', cancelled: '–' }

const sections = computed(() => {
  const trace = partitionTurnArtifacts(props.tasks, props.steps, props.activities)
  return [
    { task: null, ...trace.global },
    ...trace.sections,
  ].map(section => ({
    ...section,
    blocks: groupInterleavedActivities(section.activities),
    measured: section.steps.filter(step => step.status === 'completed'),
  }))
})

function taskOpen(task: TurnTask | null) {
  return task === null || (taskOverrides.value[task.task_id] ??
    (reportedTasks.value.has(task.task_id) || task.status === 'running'
      || task.status === 'failed' && (phase.value === 'failed' || phase.value === 'cancelled')))
}
function taskState(task: TurnTask) {
  if (phase.value === 'cancelled' && ['running', 'awaiting_input', 'failed'].includes(task.status)) return '已中止'
  const status = { pending: '待处理', running: '进行中', awaiting_input: '待补充', completed: '已完成', failed: '未完成' }[task.status]
  if (task.status !== 'running' && task.status !== 'completed') return status
  if (hasReports.value) {
    const actions = props.activities.filter(item => item.task_id === task.task_id)
    const routes = [
      actions.some(item => item.kind === 'mcp') && '业务查询',
      actions.some(item => item.role === 'document') && '查资料',
      actions.some(item => item.role === 'web') && '联网搜索',
    ].filter(Boolean)
    return [...routes, status].join(' · ')
  }
  const route = { retrieve: '查资料', reuse: '沿用资料', direct: '直接回答', web: '联网搜索' }[task.intent]
  return `${route} · ${status}`
}

function safeWebEvidence(raw: Record<string, unknown>) {
  if (raw.kind !== 'web' || raw.source_available === false || typeof raw.url !== 'string') return null
  try {
    const parsed = new URL(raw.url)
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) return null
    const rawTitle = typeof raw.title === 'string' && raw.title.trim()
      ? raw.title.trim()
      : typeof raw.document_name === 'string' && raw.document_name.trim()
        ? raw.document_name.trim()
        : parsed.hostname
    return { url: parsed.href, host: parsed.hostname, title: rawTitle }
  } catch {
    return null
  }
}

const evidenceSources = computed<EvidenceSource[]>(() => {
  const fileMap = new Map<number, Extract<EvidenceSource, { kind: 'file' }>>()
  const webMap = new Map<string, Extract<EvidenceSource, { kind: 'web' }>>()
  for (const raw of props.citations) {
    if (!raw || typeof raw !== 'object') continue
    if (raw.kind === 'web') {
      const web = safeWebEvidence(raw)
      if (!web) continue
      const existingWeb = webMap.get(web.url)
      if (existingWeb) existingWeb.hits += 1
      else webMap.set(web.url, { kind: 'web', key: `web-${web.url}`, url: web.url, host: web.host, title: web.title, hits: 1 })
      continue
    }
    if (raw.source_available === false || props.historical && raw.source_available !== true) continue
    const versionId = raw.version_id
    if (typeof versionId !== 'number' || !Number.isSafeInteger(versionId) || versionId <= 0) continue
    const rawName = typeof raw.document_name === 'string' && raw.document_name.trim()
      ? raw.document_name.trim()
      : typeof raw.title === 'string' && raw.title.trim()
        ? raw.title.trim()
        : ''
    if (!rawName && !raw.locator) continue
    const title = rawName || `受权文档 · 版本 ${versionId}`
    const locator = raw.locator && typeof raw.locator === 'object' && !Array.isArray(raw.locator)
      ? { ...(raw.locator as Record<string, unknown>), ...(typeof raw.source_chunk_id === 'string' ? { source_chunk_id: raw.source_chunk_id } : {}) }
      : {}
    const existing = fileMap.get(versionId)
    if (existing) existing.hits += 1
    else fileMap.set(versionId, { kind: 'file', key: `ev-${versionId}`, versionId, title, hits: 1, locator })
  }
  return [...fileMap.values(), ...webMap.values()]
})
const visibleEvidence = computed(() => showAllEvidence.value ? evidenceSources.value : evidenceSources.value.slice(0, 2))
const hiddenEvidenceCount = computed(() => Math.max(0, evidenceSources.value.length - visibleEvidence.value.length))

const classificationLabels: Record<ComparisonClassification, string> = {
  same: '一致', different: '要求不同', one_sided: '仅一侧有依据', not_comparable: '不可直接比较', insufficient: '证据不足',
}
</script>

<template>
  <section v-if="hasTrace || comparison || evidenceSources.length" class="run-artifacts" :data-process-collapsed="Boolean(props.processCollapsed)" aria-label="任务轨迹与资料比较">
    <div v-if="hasTrace || evidenceSources.length" class="run-artifacts-process-shell"
      :data-collapsed="Boolean(props.processCollapsed)" :aria-hidden="Boolean(props.processCollapsed)"
      :inert="Boolean(props.processCollapsed) || undefined">
      <div class="run-artifacts-process-clip">
    <div v-if="hasTrace" class="execution-timeline" :data-state="phase" :data-interleaved="hasReports" :data-inline-stream="inlineInterleaved" :data-reduce-motion="reduceMotion">
      <button v-if="!inlineInterleaved" type="button" class="timeline-header" :aria-expanded="stepsExpanded" :aria-controls="stepsId"
        @click="toggleTimeline">
        <span class="timeline-badge" aria-hidden="true">
          <svg v-if="phase === 'completed'" class="timeline-badge-check" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <path d="M2.5 6.3 4.9 8.7 9.5 3.6" />
          </svg>
          <template v-else>{{ phaseMarks[phase] }}</template>
        </span>
        <span :key="title" class="timeline-title">{{ activeTask ? `${activeTask.title} · ` : '' }}{{ title }}</span>
        <span v-if="progress" class="timeline-progress">{{ progress }}</span>
        <span v-if="durationLabel" class="timeline-duration"
          :title="timingLive ? '从本次接入开始计时，重新连接后重新计时' : durationLabel">{{ durationLabel }}</span>
        <span class="timeline-chevron" aria-hidden="true"></span>
      </button>
      <span class="ws-sr-only" aria-live="polite">{{ title }}</span>
      <div :id="stepsId" :class="inlineInterleaved ? 'timeline-inline-shell' : 'timeline-panel'"
        :data-expanded="inlineInterleaved ? true : stepsExpanded"
        :aria-hidden="inlineInterleaved ? undefined : !stepsExpanded"
        :inert="(!inlineInterleaved && !stepsExpanded) || undefined" @focusin="pinOpen">
        <div :class="inlineInterleaved ? 'timeline-groups timeline-inline-stream' : 'timeline-clip timeline-groups'">
          <div v-for="section in sections" :key="section.task?.task_id ?? 0" :class="{ 'timeline-group': section.task }">
            <button v-if="section.task && (section.steps.length || section.activities.length)" type="button" class="timeline-task-toggle"
              :aria-controls="`${stepsId}-task-${section.task.task_id}`" :aria-expanded="taskOpen(section.task)"
              @click="taskOverrides[section.task.task_id] = !taskOpen(section.task)">
              <span class="timeline-task-index" aria-hidden="true">{{ section.task.task_id }}</span>
              <span class="timeline-task-title">{{ section.task.title }}</span>
              <span class="timeline-task-state">{{ taskState(section.task) }}</span>
              <span v-if="section.measured.length" class="timeline-step-time">{{ seconds(measuredTime(section.measured)) }}</span>
              <span class="timeline-task-chevron" aria-hidden="true"></span>
            </button>
            <div v-else-if="section.task" class="timeline-task-toggle">
              <span class="timeline-task-index" aria-hidden="true">{{ section.task.task_id }}</span>
              <span class="timeline-task-title">{{ section.task.title }}</span>
              <span class="timeline-task-state">{{ taskState(section.task) }}</span>
            </div>
            <div v-if="section.steps.length || section.activities.length" :id="section.task ? `${stepsId}-task-${section.task.task_id}` : undefined"
              :class="section.task ? 'timeline-panel' : undefined" :data-expanded="taskOpen(section.task)"
              :aria-hidden="!taskOpen(section.task)" :inert="!taskOpen(section.task) || undefined">
              <div :class="section.task ? 'timeline-clip' : undefined">
                <!-- 动态协作活动流（步骤叙述正文与可折叠工具/代理调用组交替呈现） -->
                <div v-if="section.activities.length" class="stream-activities" :data-reports="hasReports" aria-label="动态执行轨迹"
                  :aria-live="hasReports && !historical ? 'polite' : 'off'" aria-relevant="additions">
                  <template v-for="block in section.blocks" :key="block.id">
                    <p v-if="block.kind === 'narrative'" class="stream-narrator" :data-state="block.item.status">{{ activityLabel(block.item) }}</p>
                    <div v-else class="stream-action-group" :data-state="block.status" :data-open="isActionGroupOpen(block)">
                      <button type="button" class="stream-action-group-toggle" :aria-expanded="isActionGroupOpen(block)"
                        :aria-controls="`${stepsId}-${block.id}`" @click="toggleActionGroup(block)">
                        <span class="stream-group-icon" :data-state="block.status" aria-hidden="true">
                          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round">
                            <rect x="2" y="3" width="12" height="10" rx="2.2" />
                            <path d="m5.2 6.6 2 1.6-2 1.6M8.6 9.8h2.4" />
                          </svg>
                        </span>
                        <span class="stream-action-group-summary">{{ block.summary }}</span>
                        <span v-if="block.hasFailure" class="stream-group-status-tag" :data-state="block.status">{{ block.status === 'failed' ? '含失败' : block.status === 'cancelled' ? '含中止' : '含提示' }}</span>
                        <span v-if="block.elapsedMs > 0" class="stream-action-group-time">{{ block.items.length > 1 ? '累计 ' : '' }}{{ seconds(block.elapsedMs) }}</span>
                        <span class="stream-action-group-chevron" aria-hidden="true"></span>
                      </button>
                      <div :id="`${stepsId}-${block.id}`" class="stream-action-group-grid" :data-open="isActionGroupOpen(block)"
                        :aria-hidden="!isActionGroupOpen(block)" :inert="!isActionGroupOpen(block) || undefined">
                        <div class="stream-action-group-clip">
                          <div class="stream-action-group-list">
                            <div v-for="item in block.items" :key="item.action_id" class="stream-activity"
                              :class="{ 'is-hop': Boolean(item.parent_action_id), 'is-open': openActivityIds.has(item.action_id) }"
                              :data-state="item.status">
                              <button v-if="hasActivityDetails(item)" type="button" class="stream-activity-row" :aria-expanded="openActivityIds.has(item.action_id)"
                                @click="toggleActivity(item.action_id)">
                                <span class="stream-activity-left">
                                  <span v-if="item.roles?.length" class="stream-avatar-stack" aria-hidden="true">
                                    <span v-for="role in item.roles" :key="role" class="stream-role-chip" :data-role="role">{{ roleBadgeMeta[role].code }}</span>
                                  </span>
                                  <span v-else class="stream-role-chip" :data-role="item.role" :title="roleBadgeMeta[item.role].label" aria-hidden="true">{{ roleBadgeMeta[item.role].code }}</span>
                                  <span class="stream-activity-label">{{ activityLabel(item) }}</span>
                                  <span v-if="item.detail" class="stream-activity-pill" :data-state="item.status">{{ item.detail }}</span>
                                </span>
                                <span class="stream-activity-right">
                                  <span v-if="item.elapsed_ms !== undefined" class="timeline-step-time">{{ seconds(item.elapsed_ms) }}</span>
                                  <span class="stream-activity-chevron" aria-hidden="true">›</span>
                                </span>
                              </button>
                              <div v-else class="stream-activity-row static">
                                <span class="stream-activity-left">
                                  <span v-if="item.roles?.length" class="stream-avatar-stack" aria-hidden="true">
                                    <span v-for="role in item.roles" :key="role" class="stream-role-chip" :data-role="role">{{ roleBadgeMeta[role].code }}</span>
                                  </span>
                                  <span v-else class="stream-role-chip" :data-role="item.role" :title="roleBadgeMeta[item.role].label" aria-hidden="true">{{ roleBadgeMeta[item.role].code }}</span>
                                  <span class="stream-activity-label">{{ activityLabel(item) }}</span>
                                  <span v-if="item.detail" class="stream-activity-pill" :data-state="item.status">{{ item.detail }}</span>
                                </span>
                                <span class="stream-activity-right">
                                  <span v-if="item.elapsed_ms !== undefined" class="timeline-step-time">{{ seconds(item.elapsed_ms) }}</span>
                                </span>
                              </div>
                              <div v-if="hasActivityDetails(item)" class="stream-inspector-grid" :data-open="openActivityIds.has(item.action_id)"
                                :aria-hidden="!openActivityIds.has(item.action_id)" :inert="!openActivityIds.has(item.action_id) || undefined">
                                <div class="stream-inspector-clip">
                                  <div class="stream-inspector-card">
                                    <div v-if="item.reasoning" class="stream-inspector-section">
                                      <span class="stream-inspector-kicker">局部思考链路</span>
                                      <p class="stream-inspector-reasoning">{{ item.reasoning }}</p>
                                    </div>
                                    <div v-if="item.input_summary" class="stream-inspector-section">
                                      <span class="stream-inspector-kicker">脱敏入参</span>
                                      <code class="stream-inspector-code">{{ item.input_summary }}</code>
                                    </div>
                                    <div v-if="item.output_summary" class="stream-inspector-section">
                                      <span class="stream-inspector-kicker">结构化回执</span>
                                      <code class="stream-inspector-code">{{ item.output_summary }}</code>
                                    </div>
                                  </div>
                                </div>
                              </div>
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </template>
                </div>

                <!-- 旧对话若没有阶段汇报，继续按原顺序平铺步骤。 -->
                <div v-if="section.steps.length" :class="{ 'stream-step-group': groupSteps }" :data-state="stepGroupStatus(section.steps)"
                  :data-open="isStepGroupOpen(section.task, section.steps)">
                  <button v-if="groupSteps" type="button" class="stream-action-group-toggle" :aria-expanded="isStepGroupOpen(section.task, section.steps)"
                    :aria-controls="`${stepsId}-steps-${section.task?.task_id ?? 0}`" @click="toggleStepGroup(section.task, section.steps)">
                    <span class="stream-group-icon" :data-state="stepGroupStatus(section.steps)" aria-hidden="true">
                      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round">
                        <path d="M3 4.5h10M3 8h7M3 11.5h5" />
                      </svg>
                    </span>
                    <span class="stream-action-group-summary">{{ stepGroupSummary(section.steps) }}</span>
                    <span v-if="inlineInterleaved && !section.task && durationLabel" class="stream-action-group-time">{{ durationLabel }}</span>
                    <span class="stream-action-group-chevron" aria-hidden="true"></span>
                  </button>
                  <div :id="`${stepsId}-steps-${section.task?.task_id ?? 0}`" :class="{ 'stream-action-group-grid': groupSteps }"
                    :data-open="isStepGroupOpen(section.task, section.steps)" :aria-hidden="!isStepGroupOpen(section.task, section.steps)"
                    :inert="!isStepGroupOpen(section.task, section.steps) || undefined">
                    <div :class="{ 'stream-action-group-clip': groupSteps }">
                      <ol class="timeline-steps" :class="{ 'stream-step-group-list': groupSteps }" :aria-label="section.task ? `${section.task.title}的执行步骤` : '实际执行步骤'">
                        <li v-for="step in section.steps" :key="stepKey(step)" class="timeline-step"
                          :class="{ 'is-open': isStepReasoningOpen(step) }" :data-state="stepState(step)">
                          <button v-if="step.reasoning" type="button" class="timeline-step-row is-expandable"
                            :aria-expanded="isStepReasoningOpen(step)" @click="toggleStepReasoning(step)">
                            <span class="timeline-step-left">
                              <span class="stream-role-chip" :data-role="stepRoleMap[step.step_id]"
                                :title="roleBadgeMeta[stepRoleMap[step.step_id]].label" aria-hidden="true">
                                {{ roleBadgeMeta[stepRoleMap[step.step_id]].code }}
                              </span>
                              <span class="timeline-step-name">{{ stepLabels[step.step_id] }}</span>
                              <span class="timeline-step-pill" :data-state="stepState(step)">{{ resultLabel(step) }}</span>
                            </span>
                            <span class="timeline-step-right">
                              <span class="timeline-step-thinking">
                                {{ step.reasoningStatus === 'streaming' ? '思考中' : step.reasoningElapsedMs !== undefined ? `思考 ${seconds(step.reasoningElapsedMs)}` : '查看思考' }}
                              </span>
                              <span class="stream-activity-chevron" aria-hidden="true">›</span>
                            </span>
                          </button>
                          <div v-else class="timeline-step-row">
                            <span class="timeline-step-left">
                              <span class="stream-role-chip" :data-role="stepRoleMap[step.step_id]"
                                :title="roleBadgeMeta[stepRoleMap[step.step_id]].label" aria-hidden="true">
                                {{ roleBadgeMeta[stepRoleMap[step.step_id]].code }}
                              </span>
                              <span class="timeline-step-name">{{ stepLabels[step.step_id] }}</span>
                              <span class="timeline-step-pill" :data-state="stepState(step)">{{ resultLabel(step) }}</span>
                            </span>
                            <span class="timeline-step-right">
                              <span v-if="step.status === 'completed'" class="timeline-step-time">{{ seconds(step.elapsed_ms) }}</span>
                            </span>
                          </div>
                          <div v-if="step.reasoning" class="stream-inspector-grid timeline-step-reasoning-grid"
                            :data-open="isStepReasoningOpen(step)" :aria-hidden="!isStepReasoningOpen(step)"
                            :inert="!isStepReasoningOpen(step) || undefined">
                            <div class="stream-inspector-clip">
                              <ConversationReasoningText :text="step.reasoning"
                                :streaming="step.reasoningStatus === 'streaming'"
                                :compact="automaticOpen && !fullReasoning && phase !== 'failed' && phase !== 'cancelled'"
                                @expand="expandReasoning(step)" />
                            </div>
                          </div>
                        </li>
                      </ol>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
          <p v-if="totalReasoningMs > 0 && !singleCompleted" class="timeline-reasoning-duration">思考用时 {{ seconds(totalReasoningMs) }}</p>
          <p v-if="inlineInterleaved && interruptedBadge" class="stream-interrupted-badge" :data-state="interruptedBadge.state" role="status">
            <span class="stream-interrupted-dot" aria-hidden="true"></span>
            <span>{{ interruptedBadge.text }}</span>
          </p>
        </div>
      </div>
    </div>

    <!-- L4 折叠受权来源胶囊（内部文档点击唤起 Quick Look，网页来源安全外跳） -->
    <div v-if="evidenceSources.length && (phase === 'completed' || props.historical)" class="stream-evidence-card" aria-label="本轮已核验来源">
      <template v-for="source in visibleEvidence" :key="source.key">
        <button v-if="source.kind === 'file'" type="button" class="stream-evidence-row"
          @click="emit('preview', source.versionId, source.locator)">
          <span class="stream-evidence-title">{{ source.title }}</span>
          <span class="stream-evidence-meta">+{{ source.hits }} 片段 ↗</span>
        </button>
        <a v-else class="stream-evidence-row stream-evidence-web" :href="source.url" target="_blank" rel="noopener noreferrer nofollow">
          <span class="stream-evidence-title">{{ source.title }}</span>
          <span class="stream-evidence-meta web">{{ source.host }} ↗</span>
        </a>
      </template>
      <button v-if="hiddenEvidenceCount > 0" type="button" class="stream-evidence-more" @click="showAllEvidence = true">
        再显示 {{ hiddenEvidenceCount }} 份已核验来源 ⌄
      </button>
    </div>
      </div>
    </div>

    <section v-if="comparison" class="comparison-result" aria-label="资料比较结果">
      <h3>资料比较</h3>
      <p class="comparison-notice">仅覆盖本次检索片段；分类为模型建议，待人工核对。</p>
      <p>{{ comparison.message }}</p>
      <div class="comparison-tabs" role="tablist" aria-label="比较成果视图" @keydown="comparisonViewKey">
        <button v-for="view in comparisonViews" :id="`${stepsId}-${view.id}-tab`" :key="view.id" type="button" role="tab"
          :data-comparison-view="view.id" :aria-controls="`${stepsId}-${view.id}-panel`" :aria-selected="comparisonView === view.id"
          :tabindex="comparisonView === view.id ? 0 : -1" :class="comparisonView === view.id ? 'secondary' : 'quiet'"
          @click="comparisonView = view.id">{{ view.label }}</button>
      </div>
      <div v-for="view in comparisonViews" :id="`${stepsId}-${view.id}-panel`" :key="view.id" v-show="comparisonView === view.id"
        role="tabpanel" :aria-labelledby="`${stepsId}-${view.id}-tab`" tabindex="0">
      <p v-if="view.id === 'review' && comparison.status === 'completed' && !reviewRows.length" role="status">本次返回的比较行暂无待核对项；覆盖范围仍限于本次检索片段。</p>
      <article v-for="(row, index) in (view.id === 'review' ? reviewRows : comparison.rows)" :key="index" class="comparison-row">
        <h4>{{ row.item }}</h4>
        <p class="comparison-classification">模型建议：{{ classificationLabels[row.classification] }}</p>
        <div class="comparison-sides">
          <section v-for="side in (['left', 'right'] as const)" :key="side" class="comparison-source">
            <h5>{{ side === 'left' ? '左侧资料' : '右侧资料' }}</h5>
            <template v-if="row[side]">
              <blockquote>{{ row[side]!.quote }}</blockquote>
              <button type="button" @click="emit('preview', row[side]!.version_id, row[side]!.locator)">查看引用 · 版本 {{ row[side]!.version_id }}</button>
            </template>
            <p v-else>无对应证据</p>
          </section>
        </div>
        <p v-if="row.note" class="comparison-note">待核对：{{ row.note }}</p>
      </article>
      </div>
    </section>
  </section>
</template>

<style scoped>
.run-artifacts { align-self: stretch; min-width: 0; max-width: 100%; color: inherit; }
.run-artifacts-process-shell {
  display: grid;
  grid-template-rows: 1fr;
  opacity: 1;
  width: 100%;
  min-width: 0;
  transition: grid-template-rows 260ms cubic-bezier(0.25, 0.1, 0.25, 1), opacity 200ms ease-out;
}
.run-artifacts-process-shell[data-collapsed="true"] {
  grid-template-rows: 0fr;
  opacity: 0;
  margin: 0 !important;
  padding: 0 !important;
  pointer-events: none;
}
.run-artifacts-process-clip { min-height: 0; overflow: hidden; }
.run-artifacts[data-process-collapsed="true"] > .run-artifacts-process-shell + .comparison-result { margin-top: 0; }
.comparison-result { margin-top: 1rem; }
.comparison-result h3, .comparison-row h4, .comparison-source h5 { margin: 0 0 .5rem; }
.comparison-notice, .comparison-classification { color: var(--mra-muted); font-size: .9rem; }
.comparison-tabs { display: flex; flex-wrap: wrap; gap: .5rem; margin: .8rem 0; }
.comparison-tabs button { min-height: 2.25rem; }
.comparison-tabs button:focus-visible, .comparison-result [role="tabpanel"]:focus-visible { outline: 2px solid var(--mra-text); outline-offset: 3px; }
.comparison-row { margin-top: .8rem; padding: 1rem; border: 0; border-radius: 1.5rem; background: var(--mra-surface); overflow-wrap: anywhere; }
.comparison-sides { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1rem; }
.comparison-source { min-width: 0; padding: .8rem; background: var(--mra-surface-raised); border-radius: .5rem; }
.comparison-source blockquote { margin: .5rem 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.comparison-source button { padding: .4rem .6rem; border: 0; border-radius: .4rem; background: var(--mra-surface); color: var(--mra-text); cursor: pointer; }
.comparison-note { white-space: pre-wrap; }
@media (max-width: 640px) { .comparison-sides { grid-template-columns: 1fr; } }
@media (prefers-reduced-motion: reduce) {
  .run-artifacts-process-shell { transition: none !important; }
}
:root[data-mra-reduced-motion="true"] .run-artifacts-process-shell { transition: none !important; }
</style>
<style scoped src="./conversationTimeline.css"></style>
