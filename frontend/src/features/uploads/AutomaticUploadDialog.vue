<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useUploadQueue, type UploadEntry, type UploadGroupTarget } from './useUploadQueue'
import { dialogBackdrop, makeClosingOverlayInert } from '../../dialogBackdrop'
import FileNameLabel from '../documents/FileNameLabel.vue'
import UiIcon from '../../ui/UiIcon.vue'
import {
  activeNodeSummary,
  mergeUploadProgressRow,
  progressTone,
  receptionProgress,
  uploadStages,
  validUploadProgress,
  type ActiveUploadSummary,
  type ProgressTone,
  type UploadProgress,
} from './uploadProgress.ts'
import { uploadFailureReason } from './uploadErrors.ts'

const props = defineProps<{ ownerId: number; getCsrf: () => Promise<Record<string, string>>; navigationBusy?: boolean }>()
const emit = defineEmits<{
  identityExpired: []
  assigned: [versionId: number]
  shared: [groupId: number, versionId: number]
  showProgress: [ownerId: number]
  activity: [items: ActiveUploadSummary[]]
}>()
type Policy = { upload_scope: 'automatic'; can_upload: boolean; max_file_bytes: number; allowed_extensions: string[]; reason_code: string | null }
const { entries, persistenceError, identityExpired, addFiles, pause, resume, reattach, cancel, cancelGroupShare, suspend, openScope, canResume, refresh } = useUploadQueue(props.getCsrf, () => {}, 'automatic')
const visible = ref(false)
const dialog = ref<HTMLDialogElement | null>(null)
const picker = ref<HTMLInputElement | null>(null)
const originalPicker = ref<HTMLInputElement | null>(null)
const pending = ref<{ id: string; file: File }[]>([])
const targetGroup = ref<{ id: number; name: string; is_system: boolean } | null>(null)
const systemConfirmed = ref(false)
const policy = ref<Policy | null>(null)
const policyError = ref('')
const policyLoading = ref(false)
const confirming = ref(false)
const dragDepth = ref(0)
let restoreFocus: HTMLElement | null = null
let reattachId: string | null = null
let generation = 0
let alive = true
let policyController: AbortController | null = null
const notified = new Set<string>()
const sharedNotified = new Set<string>()
const processing = ref<Record<number, UploadProgress>>({})
const processingError = ref('')
let progressController: AbortController | null = null, progressTimer: number | null = null
let unchangedProgress = 0, progressFailures = 0, previousProgress = ''
const progressReads = new Map<number, number>()
const groupShareReads = new Map<number, number>()
let progressReadSequence = 0
function progressFor(entry: UploadEntry) {
  const row = entry.sessionId === null ? undefined : processing.value[entry.sessionId]
  return row && row.upload_id === entry.uploadId && row.total_bytes === entry.size ? row : undefined
}
const queueEntries = computed(() => entries.value.filter(entry => !progressFor(entry)?.qa_ready
  || entry.groupShare?.status === 'pending' || entry.groupShare?.status === 'rejected'))
const completedCount = computed(() => entries.value.length - queueEntries.value.length)
const canShowProgress = computed(() => entries.value.some(entry => entry.ownerId === props.ownerId
  && entry.sessionId !== null && !entry.blocked && ['queued', 'uploading', 'finalizing', 'received', 'assigned'].includes(entry.state)
  && !progressFor(entry)?.terminal))
function requestProgress() {
  if (alive && visible.value && canShowProgress.value && !props.navigationBusy) emit('showProgress', props.ownerId)
}
function stopProgress() {
  progressController?.abort(); progressController = null
  if (progressTimer !== null) window.clearTimeout(progressTimer)
  progressTimer = null
}
function progressTargets(includeTerminal = false) {
  return entries.value.filter(entry => entry.sessionId !== null && ['received', 'assigned'].includes(entry.state)
    && (includeTerminal || !progressFor(entry)?.terminal || progressFor(entry)?.reason_code === 'index_verifying'
      || progressFor(entry)?.qa_ready && entry.groupShare?.status === 'pending'))
}
async function refreshProgress(automatic = false) {
  if (!alive || !visible.value || document.visibilityState === 'hidden' || progressController || !progressTargets(!automatic).length) return
  const owner = props.ownerId, scope = generation, controller = new AbortController()
  if (!automatic) progressReads.clear()
  progressController = controller
  if (progressTimer !== null) window.clearTimeout(progressTimer)
  progressTimer = null
  const current = () => alive && visible.value && scope === generation && owner === props.ownerId && progressController === controller
  try {
    const accepted = { ...processing.value }
    const targets = progressTargets(!automatic), read = new Set<number>()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12_000)])
    // Locate pages by known own session IDs. Four reads per refresh are enough
    // for a contiguous 100-entry queue; sparse old entries rotate fairly.
    for (let page = 0; page < 4; page++) {
      const target = targets.filter(entry => !read.has(entry.sessionId!)).sort((a, b) =>
        (progressReads.get(a.sessionId!) || 0) - (progressReads.get(b.sessionId!) || 0) || b.sessionId! - a.sessionId!)[0]
      if (!target) break
      const upper = Math.max(...targets.filter(entry => !read.has(entry.sessionId!) && entry.sessionId! >= target.sessionId!
        && entry.sessionId! - target.sessionId! < 50).map(entry => entry.sessionId!))
      const before = upper + 1
      if (!Number.isSafeInteger(before)) throw new Error()
      const response = await fetch(`/api/uploads/progress/?limit=50&before=${before}`, { credentials: 'same-origin', cache: 'no-store', signal })
      if (!current()) return
      if (response.status === 401) { stopProgress(); emit('identityExpired'); return }
      if (!response.ok) throw new Error()
      const data = await response.json()
      if (!current()) return
      if (!data || data.owner_id !== owner || !Array.isArray(data.results) || data.results.length > 50 || !data.results.every(validUploadProgress)
        || data.results.some((row: UploadProgress, index: number, rows: UploadProgress[]) => row.id >= before || index > 0 && row.id >= rows[index - 1]!.id)
        || (data.index_poll_required !== undefined && typeof data.index_poll_required !== 'boolean')
        || typeof data.has_next !== 'boolean' || data.has_next && (data.results.length !== 50 || data.next_before !== data.results.at(-1)?.id)
        || !data.has_next && data.next_before !== null) throw new Error()
      const lowest = data.results.at(-1)?.id ?? before
      for (const entry of targets) if (entry.sessionId === target.sessionId || entry.sessionId! >= lowest && entry.sessionId! < before) {
        read.add(entry.sessionId!); progressReads.set(entry.sessionId!, ++progressReadSequence)
      }
      for (const row of data.results as UploadProgress[]) {
        if (!entries.value.some(entry => entry.sessionId === row.id && entry.uploadId === row.upload_id && entry.size === row.total_bytes)) continue
        accepted[row.id] = mergeUploadProgressRow(accepted[row.id], row)
      }
    }
    processing.value = accepted
    const pendingShares = targets.filter(entry => accepted[entry.sessionId!]?.qa_ready && entry.groupShare?.status === 'pending')
      .sort((a, b) => (groupShareReads.get(a.sessionId!) || 0) - (groupShareReads.get(b.sessionId!) || 0) || b.sessionId! - a.sessionId!).slice(0, 4)
    await Promise.all(pendingShares.map(entry => { groupShareReads.set(entry.sessionId!, ++progressReadSequence); return refresh(entry.id, signal) }))
    if (!current()) return
    processingError.value = ''; progressFailures = 0
    const projection = JSON.stringify(accepted)
    unchangedProgress = automatic && projection === previousProgress ? Math.min(unchangedProgress + 1, 3) : 0
    previousProgress = projection
  } catch {
    if (current()) { processingError.value = '后台处理状态未确认，请刷新；已接收文件保留。'; progressFailures++ }
  } finally {
    if (current()) {
      progressController = null
      if (progressTargets().length && progressFailures < 3) progressTimer = window.setTimeout(() => {
        progressTimer = null; void refreshProgress(true)
      }, Math.min(30_000, 4_000 * 2 ** Math.max(unchangedProgress, progressFailures)))
    }
  }
}
function progressVisibility() { if (document.visibilityState === 'hidden') stopProgress(); else void refreshProgress() }
function progressFocus() { void refreshProgress() }
async function refreshEntry(entry: UploadEntry) {
  await refresh(entry.id)
  progressFailures = 0; unchangedProgress = 0
  await refreshProgress()
}

function rejection(file: File) {
  if (!policy.value?.can_upload) return '暂时无法上传，请核对上传权限或稍后刷新'
  if (!file.size) return '文件为空，不能上传'
  if (file.size > policy.value.max_file_bytes) return '超过单文件大小上限'
  if (!policy.value.allowed_extensions.includes(`.${file.name.split('.').pop()?.toLowerCase()}`)) return '文件格式不允许'
  return ''
}
const canConfirm = computed(() => !confirming.value && !policyLoading.value && policy.value?.can_upload === true
  && (!targetGroup.value?.is_system || systemConfirmed.value)
  && pending.value.some(item => !rejection(item.file)))

async function loadPolicy() {
  const scope = generation, owner = props.ownerId
  policyController?.abort(); const controller = new AbortController(); policyController = controller
  const current = () => alive && scope === generation && owner === props.ownerId && policyController === controller
  policyLoading.value = true; policyError.value = ''; policy.value = null
  try {
    const response = await fetch('/api/documents/upload-policy/', { credentials: 'same-origin',
      headers: { 'X-Upload-Owner': String(owner) }, signal: AbortSignal.any([controller.signal, AbortSignal.timeout(60_000)]) })
    if (!current()) return
    if (response.status === 401) { emit('identityExpired'); return }
    if (!response.ok) throw new Error()
    const value = await response.json()
    if (!current()) return
    if (!value || value.upload_scope !== 'automatic' || typeof value.can_upload !== 'boolean'
        || !Number.isSafeInteger(value.max_file_bytes) || value.max_file_bytes < 1
        || !Array.isArray(value.allowed_extensions) || !value.allowed_extensions.length
        || value.allowed_extensions.some((item: unknown) => typeof item !== 'string' || !/^\.[a-z0-9]+$/.test(item))
        || value.reason_code !== null && (typeof value.reason_code !== 'string' || !/^[a-z0-9_]{1,64}$/.test(value.reason_code))
        || value.can_upload && value.reason_code !== null) throw new Error()
    policy.value = value
    if (!value.can_upload) policyError.value = '当前暂时无法上传，请核对权限、可用目标或稍后重试'
  } catch {
    if (current()) policyError.value = '无法确认上传能力，请重试'
  } finally { if (current()) { policyLoading.value = false; policyController = null } }
}

async function open(selected: File[] = [], trigger: HTMLElement | null = null) {
  if (!alive || props.ownerId < 1) return
  if (targetGroup.value) pending.value = []
  targetGroup.value = null; systemConfirmed.value = false
  await show(selected, trigger)
}
async function openForGroup(group: { id: number; name: string; is_system: boolean }, trigger: HTMLElement | null = null) {
  if (!alive || props.ownerId < 1 || !Number.isSafeInteger(group.id) || group.id < 1
      || typeof group.name !== 'string' || typeof group.is_system !== 'boolean') return
  pending.value = []; targetGroup.value = { ...group }; systemConfirmed.value = false
  await show([], trigger)
}
async function show(selected: File[], trigger: HTMLElement | null = null) {
  if (!visible.value) restoreFocus = trigger || document.activeElement as HTMLElement | null
  for (const file of selected) {
    if (pending.value.length + entries.value.length >= 100) break
    pending.value.push({ id: crypto.randomUUID(), file })
  }
  visible.value = true
  await nextTick()
  if (alive && visible.value && dialog.value && !dialog.value.open) dialog.value.showModal()
}
function close() {
  if (!visible.value && !dialog.value?.open) return
  visible.value = false; dragDepth.value = 0; stopProgress()
  if (targetGroup.value) pending.value = []
  targetGroup.value = null; systemConfirmed.value = false
  const element = dialog.value
  if (element?.open) element.close()
  const trigger = restoreFocus; restoreFocus = null
  const active = document.activeElement
  if ((!active || active === document.body || active === element || element?.contains(active)) && trigger?.isConnected) trigger.focus()
}
const uploadBackdrop = dialogBackdrop(close)
function selectFiles(event: Event) {
  const input = event.target as HTMLInputElement
  const selected = Array.from(input.files || []); input.value = ''
  return show(selected)
}
async function confirm() {
  if (!canConfirm.value) return
  const selected = pending.value.filter(item => !rejection(item.file)), scope = generation
  const groupTarget: UploadGroupTarget | undefined = targetGroup.value ? {
    ...targetGroup.value, systemConfirmed: targetGroup.value.is_system && systemConfirmed.value,
  } : undefined
  pending.value = pending.value.filter(item => !selected.includes(item))
  confirming.value = true
  try { await addFiles(selected.map(item => item.file), null, policy.value!, 'native', groupTarget) }
  finally { if (alive && scope === generation) confirming.value = false }
}
function pickOriginal(id: string) { reattachId = id; originalPicker.value?.click() }
async function selectOriginal(event: Event) {
  const input = event.target as HTMLInputElement, file = input.files?.[0], id = reattachId
  input.value = ''; reattachId = null
  if (file && id) await reattach(id, file)
}
function sizeLabel(size: number) { return size < 1024 ? `${size} B` : size < 1024 * 1024 ? `${(size / 1024).toFixed(1)} KB` : `${(size / (1024 * 1024)).toFixed(1)} MB` }
function statusLabel(entry: UploadEntry) {
  const row = progressFor(entry)
  if (row) return row.qa_ready && entry.groupShare?.status === 'pending' ? '可问答，项目组共享状态待确认'
    : row.qa_ready && entry.groupShare?.status === 'rejected' ? '可问答，项目组共享未获准' : uploadStages[row.stage]
  if (entry.state === 'received') return '已接收，等待后台处理'
  const labels: Record<string, string> = { hashing: '正在校验文件内容', queued: '等待上传', awaiting_file: '等待重新选择原文件续传',
    uploading: '正在上传', paused: '上传已暂停', finalizing: '正在确认接收', failed: '上传失败或未确认，请重试',
    cancelling: '正在确认取消', cancel_failed: '取消未确认，请重试取消', cancelled: '已取消', rejected: '已拒绝',
    assigned: '已接收，后台处理状态待确认' }
  return labels[entry.state] || '状态未确认'
}
function percent(entry: UploadEntry) {
  const value = progressFor(entry)?.progress_percent ?? receptionProgress(entry.received, entry.size)
  return entry.groupTarget && entry.groupShare?.status !== 'shared' && entry.groupShare?.status !== 'cancelled' ? Math.min(value, 99) : value
}
function entryTone(entry: UploadEntry): ProgressTone {
  const row = progressFor(entry)
  if (row) return progressTone(row)
  if (['failed', 'cancel_failed', 'rejected'].includes(entry.state)) return 'red'
  if (['paused', 'awaiting_file'].includes(entry.state)) return 'amber'
  if (['cancelled', 'cancelling'].includes(entry.state)) return 'muted'
  return 'active'
}
function entryNodeNote(entry: UploadEntry) {
  const row = progressFor(entry)
  return row ? activeNodeSummary(row) : ''
}
function entryNodeFailed(entry: UploadEntry) {
  const row = progressFor(entry)
  return Boolean(row?.nodes?.some(node => node.status === 'failed'))
}
const activeUploadSummaries = computed<ActiveUploadSummary[]>(() => queueEntries.value
  .filter(entry => !entry.blocked && !['cancelled', 'rejected'].includes(entry.state) && !progressFor(entry)?.terminal)
  .map(entry => ({
    id: entry.id,
    name: entry.name,
    percent: percent(entry),
    stageLabel: statusLabel(entry),
    tone: entryTone(entry),
    indeterminate: entry.state === 'hashing',
    groupId: entry.groupTarget?.id ?? null,
    groupName: entry.groupTarget?.name ?? '',
    shareStatus: entry.groupShare?.status,
  })))
watch(activeUploadSummaries, list => { emit('activity', list) }, { immediate: true, flush: 'sync' })
function shareLabel(entry: UploadEntry) {
  const labels = { pending: '等待正式版本合格后共享', shared: '已共享到目标组', rejected: '共享未获准，请核对权限与文件状态', cancelled: '共享意图已取消' }
  return entry.groupShare ? labels[entry.groupShare.status] : '共享状态尚未由服务器确认'
}
function isFiles(event: DragEvent) { return Array.from(event.dataTransfer?.types || []).includes('Files') }
function dragEnter(event: DragEvent) { if (isFiles(event)) { event.preventDefault(); dragDepth.value++ } }
function dragOver(event: DragEvent) { if (isFiles(event)) event.preventDefault() }
function dragLeave(event: DragEvent) { if (isFiles(event)) { event.preventDefault(); dragDepth.value = Math.max(0, dragDepth.value - 1) } }
function drop(event: DragEvent) {
  if (!isFiles(event)) return
  event.preventDefault(); dragDepth.value = 0
  void open(Array.from(event.dataTransfer?.files || []))
}
function escape(event: KeyboardEvent) { if (event.key === 'Escape') dragDepth.value = 0 }
function leaveWindow() { dragDepth.value = 0 }
function listeners(add: boolean) {
  const method = add ? 'addEventListener' : 'removeEventListener'
  document[method]('dragenter', dragEnter); document[method]('dragover', dragOver)
  document[method]('dragleave', dragLeave); document[method]('drop', drop); document[method]('keydown', escape)
  window[method]('blur', leaveWindow)
}
watch(identityExpired, value => { if (value) emit('identityExpired') })
watch(() => entries.value.map(entry => [entry.id, entry.state, entry.versionId] as const), () => {
  for (const entry of entries.value) if (entry.state === 'assigned' && entry.versionId && !notified.has(entry.id)) {
    notified.add(entry.id); emit('assigned', entry.versionId)
  }
})
watch(() => entries.value.map(entry => [entry.id, entry.groupShare?.status, entry.versionId] as const), () => {
  for (const entry of entries.value) if (entry.groupShare?.status === 'shared' && entry.versionId && !sharedNotified.has(entry.id)) {
    sharedNotified.add(entry.id); emit('shared', entry.groupShare.group_id, entry.versionId)
  }
})
watch(() => props.ownerId, async owner => {
  const scope = ++generation
  listeners(false); policyController?.abort(); close(); pending.value = []; notified.clear(); sharedNotified.clear(); confirming.value = false
  reattachId = null; policy.value = null; policyError.value = ''
  stopProgress(); processing.value = {}; processingError.value = ''; unchangedProgress = 0; progressFailures = 0; previousProgress = ''
  progressReads.clear(); progressReadSequence = 0
  groupShareReads.clear()
  if (!Number.isSafeInteger(owner) || owner < 1) { await suspend(); return }
  listeners(true)
  await openScope(owner, null)
  if (alive && scope === generation) await loadPolicy()
}, { immediate: true })
watch(() => [visible.value, entries.value.map(entry => `${entry.id}:${entry.sessionId}:${entry.state}`).join('|')], () => {
  stopProgress(); unchangedProgress = 0; progressFailures = 0; void refreshProgress()
})
onMounted(() => { document.addEventListener('visibilitychange', progressVisibility); window.addEventListener('focus', progressFocus) })
onBeforeUnmount(() => { alive = false; generation++; stopProgress(); listeners(false); policyController?.abort(); void suspend(); close(); pending.value = []
  document.removeEventListener('visibilitychange', progressVisibility); window.removeEventListener('focus', progressFocus) })
defineExpose({ open, openForGroup, close })
</script>

<template>
  <div v-if="dragDepth > 0" class="upload-drop-overlay" aria-label="文件拖放遮罩" role="status">松开文件，加入待上传列表</div>
  <Transition :key="ownerId" name="workspace-drawer" @before-leave="makeClosingOverlayInert"><dialog
    v-if="visible" ref="dialog" class="automatic-upload-dialog workspace-drawer" aria-labelledby="automatic-upload-heading" @cancel.prevent="close"
    @pointerdown="uploadBackdrop.pointerdown" @pointercancel="uploadBackdrop.pointercancel" @click="uploadBackdrop.click">
    <header class="upload-heading"><div><p class="eyebrow">{{ targetGroup ? '上传并共享' : '文件' }}</p><h2 id="automatic-upload-heading">上传文件</h2></div>
      <button v-if="canShowProgress" type="button" class="upload-progress-link" :disabled="navigationBusy" @click="requestProgress">前往处理进度 <UiIcon name="right" /></button>
    </header>
    <div class="upload-content">
      <div class="upload-card">
        <p class="muted upload-intro">{{ targetGroup ? '确认后上传到本人文件，并共享到下方项目组。' : '选择或拖入文件，确认后上传到我的文件。' }}</p>
        <div v-if="targetGroup" class="upload-target">
          <p>目标组：<strong>{{ targetGroup.name }}</strong>。原件保留在本人文件中，正式版本合格后才共享。</p>
          <label v-if="targetGroup?.is_system" class="upload-check"><input v-model="systemConfirmed" type="checkbox">我确认共享后全部有效用户可见</label>
        </div>
        <LoadingPulse v-if="policyLoading" compact label="正在读取上传能力…" />
        <div v-if="policyError" class="alert upload-policy-error">
          <p role="alert">{{ policyError }}</p><button type="button" class="quiet" @click="loadPolicy">重试</button>
        </div>
        <p v-if="persistenceError" class="alert upload-error" role="alert">{{ persistenceError }}</p>
        <div class="dropzone" :class="{ 'is-dragover': dragDepth > 0 }">
          <UiIcon name="upload" />
          <strong>把文件拖到这里，或选择文件</strong>
          <p v-if="policy" class="muted">单文件上限 {{ sizeLabel(policy.max_file_bytes) }} · 支持 {{ policy.allowed_extensions.join('、') }}</p>
          <div class="upload-actions upload-pick"><button type="button" class="secondary" @click="picker?.click()">选择文件</button></div>
        </div>
        <input ref="picker" type="file" multiple aria-label="选择上传文件" hidden @change="selectFiles">
        <input ref="originalPicker" type="file" aria-label="重新选择原文件续传" hidden @change="selectOriginal">
        <ul class="upload-list" aria-label="待上传文件"><li v-for="item in pending" :key="item.id" class="upload-row">
          <span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span>
          <div class="upload-row-copy"><strong><FileNameLabel :name="item.file.name" /></strong><span class="muted">{{ sizeLabel(item.file.size) }}</span>
            <p v-if="rejection(item.file)" class="upload-error">{{ rejection(item.file) }}</p></div>
          <button type="button" class="ws-icon-button" aria-label="移除待选" title="移除待选" @click="pending = pending.filter(row => row.id !== item.id)"><UiIcon name="close" /></button>
        </li></ul>
      </div>
      <div v-if="entries.length" class="upload-card">
        <h3 class="upload-section-title">上传队列</h3>
        <p v-if="completedCount" role="status" class="muted">{{ completedCount }} 份文件处理完成（100%），可在“我的文件”查看。</p>
        <p v-if="processingError" role="alert" class="upload-error">{{ processingError }}</p>
        <ul class="upload-list" aria-label="上传队列"><li v-for="entry in queueEntries" :key="entry.id" class="upload-row upload-entry">
          <span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span>
          <div class="upload-row-copy">
            <div class="upload-entry-head">
              <strong><FileNameLabel :name="entry.name" /></strong>
              <span class="upload-entry-pct" v-if="entry.state !== 'hashing'">处理 {{ percent(entry) }}%</span>
            </div>
            <span class="muted">{{ sizeLabel(entry.size) }}</span>
            <p role="status" class="upload-state">{{ statusLabel(entry) }}</p>
            <p v-if="entry.groupTarget" role="status" class="muted">目标组：{{ entry.groupTarget.name }} · {{ shareLabel(entry) }}</p>
            <p v-if="entry.groupShareError" class="upload-error" role="alert">{{ entry.groupShareError }}</p>
            <span class="up-track is-compact upload-entry-track" aria-hidden="true">
              <i v-if="entry.state === 'hashing'" class="up-fill is-indeterminate"></i>
              <i v-else class="up-fill" :class="`is-${entryTone(entry)}`" :style="{ width: `${percent(entry)}%` }"></i>
            </span>
            <p v-if="entryNodeNote(entry)" class="up-subsummary" :class="{ 'is-red': entryNodeFailed(entry) }">
              <i class="up-subsummary-dot" aria-hidden="true"></i>{{ entryNodeNote(entry) }}
            </p>
            <p v-if="entry.state !== 'hashing' && entry.received < entry.size" class="muted upload-bytes">已接收 {{ sizeLabel(entry.received) }} / {{ sizeLabel(entry.size) }}</p>
            <p v-if="progressFor(entry)?.reason_code" class="upload-error">{{ uploadFailureReason(progressFor(entry)?.reason_code) }}</p>
            <p v-if="entry.error" class="upload-error" role="alert">{{ entry.error }}</p>
            <p v-if="entry.cleanupPending || entry.cleanupError" class="muted">后台清理尚未完成，容量释放待确认。</p>
            <div class="upload-actions">
              <button v-if="['hashing', 'queued', 'uploading'].includes(entry.state)" type="button" class="quiet" @click="pause(entry.id)">暂停上传</button>
              <button v-if="canResume(entry.id)" type="button" class="secondary" @click="resume(entry.id)">继续上传 / 重试</button>
              <button v-if="!entry.blocked && ['awaiting_file', 'failed', 'paused'].includes(entry.state)" type="button" class="quiet" @click="pickOriginal(entry.id)">重新选择原文件续传</button>
              <button v-if="entry.sessionId && !entry.blocked" type="button" class="quiet" @click="refreshEntry(entry)">刷新上传状态</button>
              <button v-if="entry.sessionId && entry.groupShare?.status === 'pending'" type="button" class="quiet"
                :disabled="entry.groupShareCancelling" @click="cancelGroupShare(entry.id)">{{ entry.groupShareCancelling ? '正在取消共享…' : '取消待处理共享' }}</button>
              <button v-if="!entry.blocked && !['received', 'assigned', 'rejected', 'cancelled', 'cancelling'].includes(entry.state)" type="button" class="quiet" @click="cancel(entry.id)">{{ entry.state === 'cancel_failed' ? '重试取消' : '取消上传' }}</button>
            </div>
          </div>
        </li></ul>
      </div>
    </div>
    <Transition name="upload-confirmation">
      <footer v-if="pending.length || confirming" class="upload-footer" aria-label="上传确认">
        <button type="button" class="primary" :disabled="!canConfirm" @click="confirm">{{ confirming ? '正在上传…' : '确认上传' }}</button>
      </footer>
    </Transition>
  </dialog></Transition>
</template>

<style scoped>
.automatic-upload-dialog { margin: 0 0 0 auto; width: min(560px, 96vw); max-width: 96vw; height: 100dvh; max-height: 100dvh; box-sizing: border-box; padding: 0; overflow: hidden;
  border: 0; border-left: 1px solid var(--border); border-radius: 0; color: var(--text); background: var(--bg); font-family: var(--mra-font); box-shadow: -18px 0 60px rgba(15, 23, 42, 0.14); }
.automatic-upload-dialog[open] { display: grid; grid-template-rows: auto minmax(0, 1fr) auto; }
.upload-heading { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 22px 28px; border-bottom: 1px solid var(--border); background: var(--mra-glass); backdrop-filter: blur(18px) saturate(1.4); -webkit-backdrop-filter: blur(18px) saturate(1.4); }
.upload-heading .eyebrow { margin: 0; font-size: 11px; }
.upload-heading h2 { margin: 4px 0 0; font-size: 21px; font-weight: 600; letter-spacing: -.015em; }
.upload-progress-link { min-height: 32px; padding: 5px 12px; border-color: transparent; border-radius: 999px; background: var(--primary-soft); color: var(--primary); }
.upload-progress-link :deep(.ws-icon) { width: 14px; height: 14px; }
.upload-content { display: grid; align-content: start; min-height: 0; gap: 16px; padding: 24px 28px; overflow: auto; }
.upload-card { display: grid; gap: 14px; min-width: 0; padding: 22px 24px; border: 1px solid var(--border); border-radius: 16px; background: var(--surface); box-shadow: var(--mra-shadow-card); }
.upload-card p { margin: 0; line-height: 1.6; overflow-wrap: anywhere; }
.upload-intro { font-size: 12px; }
.upload-target { display: grid; gap: 10px; padding: 12px 14px; border-radius: 12px; background: var(--primary-soft); color: var(--text); font-size: 12px; }
.upload-check { display: inline-flex; align-items: center; gap: 8px; color: var(--text); }
.dropzone { display: flex; flex-direction: column; align-items: center; gap: 12px; padding: 42px 24px; border: 1.5px dashed color-mix(in srgb, var(--primary) 28%, var(--border)); border-radius: 16px; background: color-mix(in srgb, var(--primary-soft) 35%, var(--surface2)); text-align: center;
  transition: background-color .22s var(--ease), border-color .22s var(--ease), transform .22s var(--ease); }
.dropzone.is-dragover { background: var(--primary-soft); border-color: var(--primary); transform: scale(1.01); }
.dropzone > :deep(.ws-icon) { width: 32px; height: 32px; margin-bottom: 6px; color: var(--primary); }
.dropzone strong { font-size: 15px; font-weight: 500; }
.dropzone .muted { font-size: 11px; }
.upload-pick { justify-content: center; margin-top: 8px; }
.upload-list { display: grid; gap: 0; margin: 0; padding: 0; list-style: none; }
.upload-list:empty { display: none; }
.upload-row { display: flex; align-items: flex-start; gap: 14px; min-width: 0; padding: 14px 0; }
.upload-row + .upload-row { border-top: 1px solid var(--border); }
.upload-row-copy { display: grid; flex: 1; gap: 4px; min-width: 0; overflow-wrap: anywhere; }
.upload-row-copy strong { font-size: 13px; font-weight: 500; }
.upload-entry-head { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; min-width: 0; }
.upload-entry-head strong { min-width: 0; }
.upload-entry-pct { flex: none; font-size: 12px; font-weight: 600; color: var(--text); font-variant-numeric: tabular-nums; white-space: nowrap; }
.upload-row-copy > .muted { font-size: 11px; }
.upload-row .ws-icon-button { flex: none; }
.upload-state { font-size: 12px; color: var(--text); }
.upload-entry-track { margin: 6px 0 3px; }
.upload-bytes { font-size: 10px; }
.upload-section-title { margin: 0; font-size: 14px; font-weight: 600; }
.upload-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.upload-entry .upload-actions { margin-top: 6px; }
.upload-entry .upload-actions button { min-height: 30px; padding: 4px 10px; font-size: 11px; }
.upload-footer { display: flex; justify-content: flex-end; padding: 12px 28px max(16px, env(safe-area-inset-bottom)); border-top: 1px solid var(--border); background: var(--surface); }
.upload-confirmation-enter-active, .upload-confirmation-leave-active { transition: opacity 180ms var(--ease), transform 180ms var(--ease); }
.upload-confirmation-enter-from, .upload-confirmation-leave-to { opacity: 0; transform: translateY(6px); }
.upload-policy-error { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.upload-policy-error button { flex: none; color: var(--red); }
.upload-error { color: var(--red); font-size: 12px; }
.upload-drop-overlay { position: fixed; inset: 12px; z-index: 10000; display: grid; place-content: center; border: 1px dashed var(--green); border-radius: 14px;
  background: color-mix(in srgb, var(--primary-soft) 92%, transparent); color: var(--primary); pointer-events: none; font-size: 18px; font-family: var(--mra-font); }
@media (max-width: 560px) {
  .upload-content, .upload-footer { padding-inline: 18px; }
  .upload-content { padding-block: 18px; }
  .upload-heading { padding: 20px 18px; }
  .dropzone { padding: 35px 15px; }
  .dropzone strong { font-size: 13px; }
}
@media (prefers-reduced-motion: reduce) {
  .upload-confirmation-enter-active, .upload-confirmation-leave-active { transition: none; }
}
</style>
