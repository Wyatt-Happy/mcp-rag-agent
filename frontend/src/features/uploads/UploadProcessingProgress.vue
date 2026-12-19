<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import FileNameLabel from '../documents/FileNameLabel.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { uploadFailureReason } from './uploadErrors.ts'
import {
  formatBytes,
  formatNodeDuration,
  formatNodeUnits,
  isRowActivelyTracked,
  mainStageState,
  mergeUploadProgressRow,
  nodePercent,
  orderedIndexNodes,
  progressTone,
  showUploadProcessingRow,
  shouldShowIndexNodes,
  uploadMainStages,
  uploadNodeLabels,
  uploadNodeStatusLabels,
  uploadStages as stages,
  validUploadProgress as valid,
  type UploadIndexNode,
  type UploadProgress as Progress,
} from './uploadProgress.ts'

type FilterView = 'active' | 'all'

const props = defineProps<{ ownerId: number; compactHeader?: boolean }>()
const emit = defineEmits<{
  identityExpired: []
  upload: [trigger: HTMLElement | null]
  activeCount: [count: number, hasMore: boolean]
  progressRows: [rows: Progress[]]
  ask: [row: Progress]
}>()

const rows = ref<Progress[]>([])
const error = ref('')
const pending = ref(false)
const loaded = ref(false)
const nextBefore = ref<number | null>(null)
const filterView = ref<FilterView>('active')
const trackedUploadIds = ref<Set<string>>(new Set())
const recentlyReadyCount = ref(0)

const mainStages = uploadMainStages

const processingRows = computed(() => rows.value.filter(showUploadProcessingRow))
const activeRows = computed(() => processingRows.value.filter(isRowActivelyTracked))
const visibleRows = computed(() => filterView.value === 'all' ? processingRows.value : activeRows.value)
const readyCount = computed(() => rows.value.filter(row => row.qa_ready).length)

function stageBadgeTone(row: Progress) {
  const t = progressTone(row)
  if (t === 'green') return 'green'
  if (t === 'red') return 'red'
  if (t === 'amber') return 'amber'
  if (t === 'muted') return ''
  return 'blue'
}

function stageBadgeLabel(row: Progress) {
  if (row.stage === 'index_pending' && row.reason_code === 'publication_retry_pending') return '等待自动重试'
  return stages[row.stage] || row.stage
}

function nodeFailureText(node: UploadIndexNode) {
  if (node.status !== 'failed') return ''
  const known = uploadFailureReason(node.reason_code)
  return known || '节点处理未完成，请等待自动重试或联系管理员。'
}

function rowReasonText(row: Progress) {
  if (!row.reason_code) return ''
  const known = uploadFailureReason(row.reason_code)
  if (known) return known
  return row.stage === 'failed' || row.terminal ? '处理未成功，请联系管理员查看。' : ''
}

function footerReasonText(row: Progress) {
  const reason = rowReasonText(row)
  if (!reason) return ''
  if (shouldShowIndexNodes(row) && orderedIndexNodes(row).some(node => nodeFailureText(node) === reason)) {
    return ''
  }
  return reason
}

function hasRecordFooter(row: Progress) {
  return row.received_percent < 100
    || Boolean(footerReasonText(row))
    || Boolean(row.failed_pages?.length)
    || row.retry_action === 'reupload'
    || row.retry_action === 'contact_administrator'
}

let alive = true, epoch = 0, failures = 0, transport: AbortController | null = null, timer: number | null = null
let viewingOlder = false
let unchangedPolls = 0, lastProjection = ''
function stop() { epoch++; transport?.abort(); transport = null; if (timer !== null) window.clearTimeout(timer); timer = null; pending.value = false }
const positive = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) > 0
function schedule(delay: number) {
  if (timer !== null) window.clearTimeout(timer); timer = null
  if (!viewingOlder) timer = window.setTimeout(() => { timer = null; if (!viewingOlder) void refresh(false, true) }, delay)
}

function resetState() {
  stop()
  viewingOlder = false
  rows.value = []
  trackedUploadIds.value = new Set()
  recentlyReadyCount.value = 0
  filterView.value = 'active'
  emit('activeCount', 0, false)
  emit('progressRows', [])
  nextBefore.value = null
  failures = 0
  unchangedPolls = 0
  lastProjection = ''
  loaded.value = false
  error.value = ''
}

async function refresh(more = false, automatic = false) {
  if (!alive || !positive(props.ownerId) || pending.value || document.visibilityState === 'hidden' || more && !nextBefore.value) return
  viewingOlder = more
  if (timer !== null) window.clearTimeout(timer); timer = null
  const generation = epoch, owner = props.ownerId, controller = new AbortController(); transport = controller; pending.value = true
  const current = () => alive && epoch === generation && props.ownerId === owner && transport === controller
  const before = more ? nextBefore.value : null, timeout = window.setTimeout(() => controller.abort(), 12_000)
  error.value = ''
  try {
    const params = new URLSearchParams({ limit: '50' }); if (before) params.set('before', String(before))
    const response = await fetch(`/api/uploads/progress/?${params}`, { credentials: 'same-origin', cache: 'no-store', signal: controller.signal })
    if (!current()) return
    if (response.status === 401) { resetState(); emit('identityExpired'); return }
    if ([403, 404].includes(response.status)) {
      rows.value = []
      trackedUploadIds.value = new Set()
      emit('activeCount', 0, false)
      emit('progressRows', [])
      loaded.value = false
      failures = 3
      throw new Error()
    }
    if (!response.ok) throw new Error()
    const data = await response.json()
    if (!current()) return
    if (!data || data.owner_id !== owner || !Array.isArray(data.results) || data.results.length > 50
      || !data.results.every(valid) || typeof data.poll_required !== 'boolean'
      || (data.index_poll_required !== undefined && typeof data.index_poll_required !== 'boolean')
      || typeof data.has_next !== 'boolean'
      || data.has_next && !positive(data.next_before) || !data.has_next && data.next_before !== null) throw new Error()

    const previousByUpload = new Map(rows.value.map(row => [row.upload_id, row]))
    const projected: Progress[] = (data.results as Progress[]).map(row => mergeUploadProgressRow(previousByUpload.get(row.upload_id), row))

    const nextTracked = new Set(trackedUploadIds.value)
    let newlyReady = 0
    for (const row of projected) {
      if (isRowActivelyTracked(row)) {
        nextTracked.add(row.upload_id)
      } else if (row.qa_ready) {
        if (nextTracked.has(row.upload_id)) {
          nextTracked.delete(row.upload_id)
          newlyReady += 1
        }
      } else if (row.terminal) {
        nextTracked.delete(row.upload_id)
      }
    }
    trackedUploadIds.value = nextTracked
    if (newlyReady > 0) recentlyReadyCount.value += newlyReady

    rows.value = more ? [...rows.value, ...projected.filter(row => !previousByUpload.has(row.upload_id))] : projected
    nextBefore.value = data.next_before; failures = 0; loaded.value = true
    if (!more) {
      emit('activeCount', projected.filter(isRowActivelyTracked).length, data.has_next)
      emit('progressRows', rows.value)
    }
    const projection = JSON.stringify(projected)
    unchangedPolls = automatic && projection === lastProjection ? Math.min(unchangedPolls + 1, 3) : 0
    lastProjection = projection
    // Loading older records keeps the current page stable until an explicit
    // refresh, rather than dropping them in the next automatic top-page poll.
    const shouldPoll = Boolean(data.poll_required || data.index_poll_required === true)
    if (!more && shouldPoll) schedule(Math.min(30_000, 4_000 * 2 ** unchangedPolls))
  } catch {
    if (current()) {
      error.value = '处理状态未确认，请刷新；上传记录和文件不会因此删除。'; failures++
      if (failures < 3) schedule(4_000 * 2 ** failures)
    }
  } finally { window.clearTimeout(timeout); if (current()) { pending.value = false; transport = null } }
}

function visibility() { if (document.visibilityState === 'hidden') stop(); else focus() }
function focus() { if (!viewingOlder) void refresh() }
watch(() => props.ownerId, () => { resetState(); void refresh() }, { immediate: true, flush: 'sync' })
onMounted(() => { document.addEventListener('visibilitychange', visibility); window.addEventListener('focus', focus) })
onBeforeUnmount(() => { alive = false; stop(); viewingOlder = false; rows.value = []; document.removeEventListener('visibilitychange', visibility); window.removeEventListener('focus', focus) })
defineExpose({ refresh, setFilterView: (view: FilterView) => { filterView.value = view } })
</script>

<template>
  <section aria-label="本人上传处理进度" class="upload-processing-progress">
    <div class="ws-toolbar progress-heading">
      <div class="progress-heading-left">
        <p class="muted">进度包含接收、解析与索引；可问答时才完成。</p>
        <div v-if="loaded && processingRows.length" class="progress-filter" role="group" aria-label="记录筛选">
          <button type="button" :aria-pressed="filterView === 'active'" @click="filterView = 'active'">
            进行中<span v-if="activeRows.length" class="progress-filter-num">{{ activeRows.length }}</span>
          </button>
          <button type="button" :aria-pressed="filterView === 'all'" @click="filterView = 'all'">
            全部待处理记录<span class="progress-filter-num">{{ processingRows.length }}</span>
          </button>
        </div>
      </div>
      <div v-if="!compactHeader" class="ws-toolbar-actions">
        <button type="button" class="ws-icon-button" aria-label="刷新处理状态" title="刷新处理状态" :disabled="pending" @click="refresh()"><UiIcon name="refresh" /></button>
        <button type="button" class="primary" @click="emit('upload', $event.currentTarget as HTMLElement)"><UiIcon name="upload" />上传文件</button>
      </div>
    </div>

    <div v-if="filterView === 'active' && recentlyReadyCount > 0 && readyCount > 0" class="progress-ready-banner" role="status">
      <span>已有 {{ recentlyReadyCount }} 份上传完成索引并可问答。</span>
      <div class="progress-ready-actions">
        <button type="button" class="primary" @click="emit('ask', rows.find(r => r.qa_ready)!)">去问答</button>
      </div>
    </div>

    <LoadingPulse v-if="pending && !loaded" label="正在确认处理状态…" />
    <p v-if="error" class="alert progress-message" role="alert">{{ error }}</p>
    <p v-if="loaded && !visibleRows.length" class="muted progress-empty">
      暂无待处理上传，已完成的文件可在“我的文件”查看。
    </p>

    <ol class="processing-records">
      <li v-for="row in visibleRows" :key="row.upload_id" class="processing-record">
        <div class="record-head">
          <span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span>
          <div class="ws-file-copy record-copy">
            <h3><FileNameLabel :name="row.name" /></h3>
            <small>{{ row.received_percent === 100 ? '已接收' : `接收中 ${row.received_percent}%` }} · {{ formatBytes(row.total_bytes) }}<template v-if="row.chunk_count"> · 已记录 {{ row.chunk_count }} 个内容块</template></small>
          </div>
          <div class="record-head-right">
            <span class="ws-badge record-stage" :class="stageBadgeTone(row)">{{ stageBadgeLabel(row) }}</span>
            <strong class="record-percent">处理 {{ row.progress_percent }}%</strong>
          </div>
        </div>

        <div class="record-track-wrap">
          <progress class="up-sr-progress" :value="row.progress_percent" :max="100" :aria-label="`${row.name} 全流程处理进度`"></progress>
          <span class="up-track" aria-hidden="true">
            <i class="up-fill" :class="`is-${progressTone(row)}`" :style="{ width: `${row.progress_percent}%` }"></i>
          </span>
          <ol class="up-stages" aria-label="处理阶段">
            <li v-for="(step, index) in mainStages" :key="step" :class="mainStageState(row, index)">
              <i class="up-stage-dot" aria-hidden="true"></i>
              <span>{{ step }}</span>
            </li>
          </ol>
        </div>

        <section v-if="shouldShowIndexNodes(row)" class="up-index-panel" aria-label="发布与索引明细">
          <div class="up-index-head">
            <span>发布与索引明细</span>
            <span v-if="typeof row.index_attempt === 'number' && row.index_attempt > 0" class="up-index-attempt">第 {{ row.index_attempt }} 次尝试</span>
          </div>
          <ol class="up-nodes">
            <li v-for="node in orderedIndexNodes(row)" :key="node.key" class="up-node" :class="`is-${node.status}`">
              <div class="up-node-top">
                <span class="up-node-title"><i class="up-node-dot" aria-hidden="true"></i>{{ uploadNodeLabels[node.key] }}</span>
                <span class="up-node-state">{{ uploadNodeStatusLabels[node.status] }}</span>
              </div>
              <div v-if="formatNodeUnits(node) || formatNodeDuration(node.started_at, node.finished_at)" class="up-node-meta">
                <span v-if="formatNodeUnits(node)">{{ formatNodeUnits(node) }}</span>
                <span v-if="formatNodeDuration(node.started_at, node.finished_at)">耗时 {{ formatNodeDuration(node.started_at, node.finished_at) }}</span>
              </div>
              <p v-if="nodeFailureText(node)" class="up-node-reason">{{ nodeFailureText(node) }}</p>
              <span v-if="nodePercent(node) !== null" class="up-node-accent" aria-hidden="true">
                <i :style="{ width: `${nodePercent(node)}%` }"></i>
              </span>
            </li>
          </ol>
        </section>

        <div v-if="hasRecordFooter(row)" class="record-footer">
          <div class="record-detail">
            <p v-if="row.received_percent < 100" class="muted">已接收 {{ formatBytes(row.received_bytes) }} / {{ formatBytes(row.total_bytes) }}</p>
            <p v-if="footerReasonText(row)" :class="progressTone(row) === 'red' ? 'record-reason' : 'record-hint'">{{ footerReasonText(row) }}</p>
            <p v-if="row.failed_pages?.length" class="record-reason">未完成物理页：{{ row.failed_pages.slice(0, 20).join('、') }}<span v-if="row.failed_pages.length > 20">等，共 {{ row.failed_pages.length }} 页</span>。</p>
          </div>
          <div class="record-actions">
            <button v-if="row.retry_action === 'reupload'" type="button" class="secondary record-retry" @click="emit('upload', $event.currentTarget as HTMLElement)">选择文件重新上传</button>
            <p v-else-if="row.retry_action === 'contact_administrator'" class="muted record-admin-note">需要管理员处理；处理后可刷新查看。</p>
          </div>
        </div>
      </li>
    </ol>

    <button v-if="nextBefore" type="button" class="quiet progress-more" :disabled="pending" @click="refresh(true)">查看更早记录</button>
  </section>
</template>

<style scoped>
.upload-processing-progress { min-width: 0; }
.progress-heading { align-items: center; gap: 12px; }
.progress-heading-left { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 16px; min-width: 0; }
.progress-heading p { margin: 0; font-size: 13px; }
.progress-filter { display: inline-flex; padding: 2px; border-radius: 8px; background: var(--surface2); gap: 2px; }
.progress-filter button { display: inline-flex; align-items: center; gap: 5px; min-height: 26px; padding: 2px 10px; border: 0; border-radius: 6px; background: transparent; color: var(--muted); font-size: 12px; font-weight: 500; cursor: pointer; transition: background-color .2s var(--ease), color .2s var(--ease); }
.progress-filter button[aria-pressed="true"] { background: var(--surface); color: var(--text); box-shadow: 0 1px 2px rgb(23 32 42 / 10%); }
.progress-filter-num { font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; }
.progress-ready-banner { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin: 0 0 16px; padding: 11px 16px; border-radius: 10px; background: color-mix(in srgb, var(--green) 10%, var(--surface)); border: 1px solid color-mix(in srgb, var(--green) 24%, var(--border)); font-size: 13px; color: var(--text); }
.progress-ready-actions { display: flex; align-items: center; gap: 8px; }
.progress-ready-actions button { min-height: 30px; padding: 4px 12px; font-size: 12px; }
.progress-message { margin: 0 0 16px; }
.progress-empty { padding: 34px 16px; border-radius: 11px; background: var(--surface); text-align: center; }
.processing-records { display: grid; gap: 14px; margin: 0; padding: 0; list-style: none; }
.processing-record { display: grid; gap: 14px; padding: 20px 22px; border-radius: 12px; background: var(--surface); border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); }
.record-head { display: flex; align-items: center; gap: 12px; min-width: 0; }
.record-copy { flex: 1; min-width: 0; }
.record-copy h3 { margin: 0; overflow-wrap: anywhere; font-size: 14px; font-weight: 600; }
.record-head-right { display: flex; align-items: center; gap: 10px; flex: none; }
.record-stage { flex: none; margin: 0; }
.record-percent { font-size: 13px; font-weight: 600; color: var(--text); font-variant-numeric: tabular-nums; white-space: nowrap; }
.record-track-wrap { position: relative; min-width: 0; }
.record-footer { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 12px 16px; padding-top: 2px; }
.record-detail { display: grid; gap: 5px; justify-items: start; min-width: 0; flex: 1; }
.record-detail p { margin: 0; line-height: 1.55; overflow-wrap: anywhere; font-size: 12px; }
.record-reason { color: var(--red); }
.record-hint { color: var(--muted); }
.record-actions { display: flex; align-items: center; gap: 8px; flex: none; }
.record-retry { min-height: 32px; padding: 5px 14px; font-size: 12px; }
.record-admin-note { margin: 0; font-size: 12px; }
.progress-more { margin-top: 14px; }
@media (max-width: 720px) {
  .processing-record { padding: 18px; }
  .record-head { flex-wrap: wrap; }
  .record-head-right { margin-left: auto; }
}
</style>
