<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import { useAutoSearch } from '../../autoSearch'
import FileNameLabel from './FileNameLabel.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { cardTilt as vCardTilt } from '../../ui/motionDirectives'
import UploadProcessingProgress from '../uploads/UploadProcessingProgress.vue'
import ConversationPreviewLayout from '../conversation/ConversationPreviewLayout.vue'
import { isRowVerifying, progressTone, type UploadProgress } from '../uploads/uploadProgress.ts'

type FileVersion = { id: number; version: number; status: string; size: number; sha256: string
  updated_at?: string | null; page_count?: number | null }
type FileOrigin = { kind: 'upload' | 'group' | 'assignment' | 'administrator'; name: string }
type FileSources = { uploaded_by_me: boolean; groups: { id: number; name: string }[]; assigned_to_me: boolean }
type WorkspaceFile = { id: number; name: string; knowledge_base_id: number; versions: FileVersion[]
  excluded: boolean; removed: boolean; personal_revision: number; origin?: FileOrigin; sources?: FileSources
  can_delete_private_original?: boolean; document_revision?: number }
type FileView = 'files' | 'progress' | 'removed'
type PersonalState = { document_id: number; excluded: boolean; removed?: boolean; revision: number }
type WorkspaceTab = 'files' | 'progress'

const props = defineProps<{ ownerId: number; getCsrf: () => Promise<Record<string, string>>; reduceMotion?: boolean; previewOpen?: boolean }>()
const emit = defineEmits<{ preview: [versionId: number, knowledgeBaseId: number]; closePreview: []; identityExpired: []; upload: [trigger: HTMLElement | null]; ask: [row: UploadProgress] }>()
const workspaceTab = ref<WorkspaceTab>('files')
const workspaceTabs = ref<HTMLElement | null>(null)
const uploadProgress = ref<{ refresh: () => Promise<void> | void } | null>(null)
const progressBadge = ref('')
const progressByVersion = ref<Record<number, UploadProgress>>({})
const rows = ref<WorkspaceFile[]>([])
const query = ref('')
const removed = ref(false)
const loading = ref(false)
const loaded = ref(false)
const listError = ref('')
const notice = ref('')
const hasNext = ref(false)
const nextOffset = ref(0)
const selectedVersions = ref<Record<number, number>>({})
const pending = ref(new Set<number>())
const removeTarget = ref<{ id: number; name: string } | null>(null)
const removeDialog = ref<HTMLDialogElement | null>(null)
// Only a never-shared original of the viewer's own upload can be deleted; shared files are only hidden.
const deleteTarget = ref<{ id: number; name: string } | null>(null)
const deleteDialog = ref<HTMLDialogElement | null>(null)
const searchInput = ref<HTMLInputElement | null>(null)
const statusLabels: Record<string, string> = { received: '已接收', processing: '处理中', review: '待发布',
  searchable: '可检索', failed: '失败', withdrawn: '已撤下' }
let appliedQuery = ''
let generation = 0
let listRequest = 0
let alive = true
let listController: AbortController | null = null
const previewDocumentId = ref<number | null>(null)
const detailFile = computed(() => rows.value.find(row => row.id === previewDocumentId.value) || null)
let returnFocus: HTMLElement | null = null
const writes = new Map<number, AbortController>()
const positive = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) > 0
const revision = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) >= 0

function closePreview() { previewDocumentId.value = null; emit('closePreview') }
function closeRemoveDialog() {
  if (!removeTarget.value && !removeDialog.value?.open) return
  const dialog = removeDialog.value
  if (dialog?.open) dialog.close()
  removeTarget.value = null
  const focus = returnFocus; returnFocus = null
  void nextTick(() => {
    if (!alive) return
    const active = document.activeElement
    if (active && active !== document.body && active !== focus && active !== dialog && !dialog?.contains(active)) return
    if (focus?.isConnected) focus.focus?.()
    else searchInput.value?.focus()
  })
}
function closeDeleteDialog() {
  if (deleteDialog.value?.open) deleteDialog.value.close()
  deleteTarget.value = null
}
function invalidate(clearRows = false) {
  generation += 1; listRequest += 1; listController?.abort(); listController = null
  for (const controller of writes.values()) controller.abort()
  writes.clear(); pending.value = new Set(); loading.value = false
  closeRemoveDialog(); closeDeleteDialog(); closePreview()
  if (clearRows) {
    rows.value = []; selectedVersions.value = {}; loaded.value = false
    nextOffset.value = 0; hasNext.value = false
  }
}
function expireIdentity() { invalidate(true); progressBadge.value = ''; progressByVersion.value = {}; notice.value = ''; emit('identityExpired') }

function validFile(row: WorkspaceFile) {
  return row && positive(row.id) && typeof row.name === 'string' && row.name.trim()
    && positive(row.knowledge_base_id) && typeof row.excluded === 'boolean' && typeof row.removed === 'boolean'
    && revision(row.personal_revision) && (row.sources === undefined || validSources(row.sources)) && Array.isArray(row.versions)
    && row.versions.every(version => version && positive(version.id) && positive(version.version)
      && typeof version.status === 'string' && Object.hasOwn(statusLabels, version.status)
      && revision(version.size) && typeof version.sha256 === 'string' && /^[a-f0-9]{64}$/.test(version.sha256))
}
function validSources(value: FileSources) {
  return value && typeof value.uploaded_by_me === 'boolean' && typeof value.assigned_to_me === 'boolean'
    && Array.isArray(value.groups) && value.groups.every(group => group && positive(group.id) && typeof group.name === 'string' && !!group.name.trim())
    && new Set(value.groups.map(group => group.id)).size === value.groups.length
}
function selectedVersion(row: WorkspaceFile) { return row.versions.find(version => version.id === selectedVersions.value[row.id]) }
function selectVersions() {
  const selected: Record<number, number> = {}
  for (const row of rows.value) {
    const previous = selectedVersion(row)
    const latest = previous || row.versions.reduce<FileVersion | undefined>((best, version) => !best
      || version.version > best.version || version.version === best.version && version.id > best.id ? version : best, undefined)
    if (latest) selected[row.id] = latest.id
  }
  selectedVersions.value = selected
}
async function loadFiles(more = false, clearRows = false) {
  if (!alive || workspaceTab.value !== 'files' || !positive(props.ownerId) || more && (loading.value || !hasNext.value)) return
  if (!more) invalidate(clearRows)
  const epoch = generation, owner = props.ownerId, requestId = ++listRequest
  listController?.abort(); const controller = new AbortController(); listController = controller
  const current = () => alive && workspaceTab.value === 'files' && epoch === generation && owner === props.ownerId && requestId === listRequest
  const offset = more ? nextOffset.value : 0
  const params = new URLSearchParams({ view: 'visible', removed: String(removed.value), limit: '50', offset: String(offset) })
  if (appliedQuery) params.set('q', appliedQuery)
  loading.value = true; listError.value = ''
  try {
    const response = await fetch(`/api/documents/?${params}`, { credentials: 'same-origin', cache: 'no-store', signal: controller.signal })
    if (!current()) return
    if (response.status === 401) { expireIdentity(); return }
    if ([403, 404].includes(response.status)) {
      rows.value = []; selectedVersions.value = {}; hasNext.value = false; loaded.value = false
      throw new Error('文件目录当前不可用，请重试')
    }
    if (response.status !== 200) throw new Error('文件目录加载失败，请重试')
    const data = await response.json()
    if (!current()) return
    if (!data || !Array.isArray(data.results) || data.results.length > 50 || data.offset !== offset
        || !revision(data.offset) || data.offset > 1_000_000 || data.limit !== 50 || typeof data.has_next !== 'boolean'
        || data.results.some((row: WorkspaceFile) => !validFile(row) || row.removed !== removed.value)
        || data.has_next && data.offset + data.limit > 1_000_000) throw new Error('文件目录响应无效，请重试')
    const previous = more ? rows.value : []
    const ids = new Set(previous.map(row => row.id))
    rows.value = [...previous, ...data.results.filter((row: WorkspaceFile) => {
      if (ids.has(row.id)) return false
      ids.add(row.id); return true
    })]
    selectVersions(); hasNext.value = data.has_next; nextOffset.value = data.offset + data.limit; loaded.value = true
  } catch (failure) {
    if (current()) listError.value = failure instanceof TypeError ? '文件目录加载失败，网络不可用，请重试'
      : failure instanceof Error ? failure.message : '文件目录加载失败，请重试'
  } finally { if (current()) { loading.value = false; listController = null } }
}
function applySearch() {
  const value = query.value.trim()
  if (value.length > 200) { listError.value = '文件名搜索最多200字，请修改后重试'; return }
  const changed = value !== appliedQuery
  appliedQuery = value; notice.value = ''; void loadFiles(false, changed)
}
useAutoSearch(query, applySearch)
function filterRemoved(value: boolean) {
  if (removed.value === value) return
  removed.value = value; notice.value = ''; void loadFiles(false, true)
}
function previewFile(row: WorkspaceFile) {
  const current = rows.value.find(item => item.id === row.id), version = current && selectedVersion(current)
  if (!current || !version) return
  closePreview(); previewDocumentId.value = current.id; emit('preview', version.id, current.knowledge_base_id)
}
function validState(data: PersonalState, id: number, personal: boolean, expected?: number) {
  return data && data.document_id === id && typeof data.excluded === 'boolean' && revision(data.revision)
    && (!personal || typeof data.removed === 'boolean') && (expected === undefined || data.revision === expected + 1)
}
function applyState(data: PersonalState, personal: boolean) {
  rows.value = rows.value.map(row => row.id === data.document_id
    ? { ...row, excluded: data.excluded, ...(personal ? { removed: data.removed! } : {}), personal_revision: data.revision } : row)
    .filter(row => row.removed === removed.value)
  if (!rows.value.some(row => row.id === data.document_id)) {
    delete selectedVersions.value[data.document_id]
    if (previewDocumentId.value === data.document_id) closePreview()
  }
}
async function updateState(id: number, personal: boolean, value: boolean) {
  const row = rows.value.find(item => item.id === id)
  if (!alive || !row || pending.value.has(id)) return
  const epoch = generation, owner = props.ownerId, expected = row.personal_revision
  const controller = new AbortController(); writes.set(id, controller); pending.value.add(id); notice.value = ''
  const current = () => alive && epoch === generation && owner === props.ownerId && writes.get(id) === controller
  const path = `/api/documents/${id}/${personal ? 'personal-state' : 'conversation-preference'}/`
  const unavailable = () => {
    rows.value = rows.value.filter(item => item.id !== id); delete selectedVersions.value[id]
    if (previewDocumentId.value === id) closePreview()
    notice.value = '文件当前不可用或权限已变化，请重试'
    if (removeTarget.value?.id === id) closeRemoveDialog()
    void loadFiles()
  }
  try {
    const headers = await props.getCsrf()
    if (!current()) return
    const response = await fetch(path, { method: 'PUT', credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
      headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ [personal ? 'removed' : 'excluded']: value, expected_revision: expected }) })
    if (!current()) return
    if (response.status === 401) { expireIdentity(); return }
    if ([403, 404].includes(response.status)) { unavailable(); return }
    if (response.status === 409) {
      if (removeTarget.value?.id === id) closeRemoveDialog()
      const latest = await fetch(path, { credentials: 'same-origin', cache: 'no-store', signal: controller.signal })
      if (!current()) return
      if (latest.status === 401) { expireIdentity(); return }
      if ([403, 404].includes(latest.status)) { unavailable(); return }
      if (latest.status !== 200) throw new Error('读取当前文件状态失败，请刷新后重新确认')
      const data = await latest.json()
      if (!current()) return
      if (!validState(data, id, personal)) throw new Error('当前文件状态响应无效，请刷新后重新确认')
      applyState(data, personal); notice.value = '文件状态已变化，请重新确认后手动重试'; return
    }
    if (response.status !== 200) throw new Error('文件操作失败，请重试')
    const data = await response.json()
    if (!current()) return
    if (!validState(data, id, personal, expected) || data[personal ? 'removed' : 'excluded'] !== value) {
      throw new Error('文件状态响应无效，请刷新后重试')
    }
    applyState(data, personal)
    if (removeTarget.value?.id === id) closeRemoveDialog()
    notice.value = personal ? value ? '已仅从我的文件移除，不影响组内其他成员'
      : data.excluded ? '已恢复到我的文件，仍停用问答' : '已恢复到我的文件'
      : value ? '已停用本人后续问答，仍可手动预览' : '已解除本人问答停用，仍受权限和发布状态限制'
  } catch (failure) {
    if (current()) notice.value = failure instanceof TypeError ? '文件操作失败，网络不可用，请重试'
      : failure instanceof Error ? failure.message : '文件操作失败，请重试'
  } finally { if (current()) { writes.delete(id); pending.value.delete(id) } }
}
function togglePreference(row: WorkspaceFile) {
  const current = rows.value.find(item => item.id === row.id)
  if (current) return updateState(current.id, false, !current.excluded)
}
async function requestRemove(row: WorkspaceFile, event?: Event) {
  if (!rows.value.some(item => item.id === row.id && !item.removed) || pending.value.has(row.id)) return
  const epoch = generation
  returnFocus = (event?.currentTarget || document.activeElement) as HTMLElement | null
  removeTarget.value = { id: row.id, name: row.name }; notice.value = ''
  await nextTick()
  if (alive && epoch === generation && removeTarget.value?.id === row.id && removeDialog.value && !removeDialog.value.open) removeDialog.value.showModal()
}
function cancelRemove() { closeRemoveDialog() }
const removeBackdrop = dialogBackdrop(cancelRemove)
function confirmRemove() { if (removeTarget.value) return updateState(removeTarget.value.id, true, true) }
function deletable(row: WorkspaceFile) { return row.can_delete_private_original === true && !row.removed && revision(row.document_revision) }
async function requestDelete(row: WorkspaceFile) {
  if (!rows.value.some(item => item.id === row.id && deletable(item)) || pending.value.has(row.id)) return
  const epoch = generation
  deleteTarget.value = { id: row.id, name: row.name }; notice.value = ''
  await nextTick()
  if (alive && epoch === generation && deleteTarget.value?.id === row.id && deleteDialog.value && !deleteDialog.value.open) deleteDialog.value.showModal()
}
const deleteBackdrop = dialogBackdrop(closeDeleteDialog)
async function confirmDelete() {
  const target = deleteTarget.value, row = target && rows.value.find(item => item.id === target.id)
  if (!alive || !row || !deletable(row) || pending.value.has(row.id)) return
  const id = row.id, epoch = generation, owner = props.ownerId
  const controller = new AbortController(); writes.set(id, controller); pending.value.add(id); notice.value = ''
  const current = () => alive && epoch === generation && owner === props.ownerId && writes.get(id) === controller
  const drop = (message: string) => {
    rows.value = rows.value.filter(item => item.id !== id); delete selectedVersions.value[id]
    if (previewDocumentId.value === id) closePreview()
    closeDeleteDialog(); notice.value = message
  }
  try {
    const headers = await props.getCsrf()
    if (!current()) return
    const response = await fetch(`/api/documents/${id}/private-deletion/`, { method: 'POST', credentials: 'same-origin',
      cache: 'no-store', signal: controller.signal, headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ expected_revision: row.document_revision, idempotency_key: `delete-${id}-${row.document_revision}` }) })
    if (!current()) return
    if (response.status === 401) { expireIdentity(); return }
    if (response.status === 200) { drop('文件已删除'); return }
    if ([403, 404].includes(response.status)) { drop('文件当前不可用或权限已变化'); void loadFiles(); return }
    if (response.status === 409) {
      const data = await response.json().catch(() => null)
      if (!current()) return
      closeDeleteDialog()
      notice.value = data?.code === 'shared_asset_requires_manager' ? '文件已共享，不能删除；可停用本人问答，移出项目组请联系创建者'
        : '文件状态已变化，请确认后重试'
      void loadFiles(); return
    }
    throw new Error('删除失败，请重试')
  } catch (failure) {
    if (current()) notice.value = failure instanceof TypeError ? '删除失败，网络不可用，请重试'
      : failure instanceof Error ? failure.message : '删除失败，请重试'
  } finally { if (current()) { writes.delete(id); pending.value.delete(id) } }
}
function deleteDetail() { if (detailFile.value) void requestDelete(detailFile.value) }
function selectDetailVersion(value: number) {
  const row = detailFile.value
  if (!row || !row.versions.some(version => version.id === value)) return
  selectedVersions.value[row.id] = value; previewFile(row)
}
function toggleDetailPreference() { if (detailFile.value) void togglePreference(detailFile.value) }
function removeDetail(event: Event) { if (detailFile.value) void requestRemove(detailFile.value, event) }
function restoreDetail() { if (detailFile.value) void updateState(detailFile.value.id, true, false) }
function statusLabel(value: string) { return statusLabels[value] || '状态待确认' }
function selectWorkspaceTab(tab: WorkspaceTab) {
  if (!alive || workspaceTab.value === tab || pending.value.size) return
  notice.value = ''; listError.value = ''
  if (tab !== 'files') {
    invalidate(true); workspaceTab.value = tab
  } else {
    workspaceTab.value = tab; void loadFiles(false, true)
  }
  void uploadProgress.value?.refresh()
}
function updateProgressBadge(count: number, hasMore: boolean) {
  progressBadge.value = count ? `${count}${hasMore ? '+' : ''}` : ''
}
function updateProgressRows(list: UploadProgress[]) {
  const map: Record<number, UploadProgress> = {}
  for (const row of list) {
    if (row.version_id !== null && !map[row.version_id]) map[row.version_id] = row
  }
  progressByVersion.value = map
}
function inlineProgressFor(row: WorkspaceFile): UploadProgress | null {
  if (row.excluded) return null
  const version = selectedVersion(row)
  if (!version || !['received', 'processing', 'review'].includes(version.status)) return null
  const progress = progressByVersion.value[version.id]
  return progress && !progress.qa_ready ? progress : null
}
function inlineProgressLabel(progress: UploadProgress, fallback: string) {
  if (isRowVerifying(progress)) return '复核中'
  if (progress.stage === 'indexing') return '索引中'
  if (progress.stage === 'index_pending') return progress.reason_code === 'publication_retry_pending' ? '待重试' : '待索引'
  if (progress.stage === 'parsing') return '解析中'
  if (progress.stage === 'receiving' || progress.stage === 'received') return '接收中'
  if (progress.stage === 'classifying' || progress.stage === 'queued') return '排队中'
  return fallback
}
function refresh() {
  const progress = uploadProgress.value?.refresh()
  return workspaceTab.value === 'progress' ? progress : loadFiles()
}
function showProcessing() {
  if (!alive || pending.value.size) return false
  if (workspaceTab.value === 'progress') void refresh()
  else selectWorkspaceTab('progress')
  void nextTick(() => { if (alive) workspaceTabs.value?.querySelector<HTMLButtonElement>('#workspace-progress-tab')?.focus() })
  return true
}
defineExpose({ refresh, showProcessing })

// Prototype table: 我的文件 / 处理进度 / 已移除 share one tab row.
const views: Array<{ id: FileView; label: string }> = [
  { id: 'files', label: '我的文件' }, { id: 'progress', label: '处理进度' }, { id: 'removed', label: '已移除' }]
const activeView = computed<FileView>(() => workspaceTab.value === 'progress' ? 'progress' : removed.value ? 'removed' : 'files')
const activeViewIndex = computed(() => views.findIndex(view => view.id === activeView.value))
const layoutMode = ref<'list' | 'grid'>('list')
const quickFilter = ref<'all' | 'ready' | 'processing' | 'excluded'>('all')
const fileStats = computed(() => {
  let ready = 0, processing = 0, excluded = 0
  for (const row of rows.value) {
    if (row.excluded) excluded += 1
    const st = selectedVersion(row)?.status
    if (!row.excluded && st === 'searchable') ready += 1
    if (inlineProgressFor(row) || st === 'processing' || st === 'received') processing += 1
  }
  return { total: rows.value.length, ready, processing, excluded }
})
const displayedRows = computed(() => {
  if (quickFilter.value === 'ready') return rows.value.filter(row => !row.excluded && selectedVersion(row)?.status === 'searchable')
  if (quickFilter.value === 'processing') return rows.value.filter(row => Boolean(inlineProgressFor(row)) || ['processing', 'received'].includes(selectedVersion(row)?.status || ''))
  if (quickFilter.value === 'excluded') return rows.value.filter(row => row.excluded)
  return rows.value
})
function selectView(view: FileView) {
  if (!alive || pending.value.size || view === activeView.value) return
  if (view === 'progress') { selectWorkspaceTab('progress'); return }
  if (workspaceTab.value === 'progress') { removed.value = view === 'removed'; selectWorkspaceTab('files'); return }
  filterRemoved(view === 'removed')
}
function viewKeydown(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  if (pending.value.size) return
  const index = activeViewIndex.value
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? views.length - 1
    : (index + (event.key === 'ArrowRight' ? 1 : -1) + views.length) % views.length
  selectView(views[next]!.id)
  void nextTick(() => { if (alive) workspaceTabs.value?.querySelector<HTMLButtonElement>('[aria-selected="true"]')?.focus() })
}
const qaLabels: Record<string, [string, string]> = {
  searchable: ['可问答', 'green'], processing: ['解析中', 'blue'], received: ['已接收', 'blue'],
  review: ['审核中', 'amber'], failed: ['处理失败', 'red'], withdrawn: ['已撤下', ''] }
function qaState(row: WorkspaceFile): [string, string] {
  if (row.excluded) return ['已停用问答', '']
  return qaLabels[selectedVersion(row)?.status || ''] || ['状态待确认', '']
}
function originLabel(row: WorkspaceFile) {
  if (row.sources) {
    const labels = [row.sources.uploaded_by_me ? '本人上传' : '', row.sources.groups.length ? `项目组：${row.sources.groups.map(group => group.name).join('、')}` : '', row.sources.assigned_to_me ? '管理员分配' : ''].filter(Boolean)
    return labels.join(' · ') || '管理员可见'
  }
  const origin = row.origin
  if (!origin) return '—'
  if (origin.kind === 'upload') return '本人上传'
  if (origin.kind === 'group') return origin.name.endsWith('组') ? origin.name : `${origin.name}组`
  return origin.kind === 'assignment' ? '管理员分配' : '管理员可见'
}
function fileFormat(name: string) {
  const dot = name.lastIndexOf('.')
  return dot > 0 && dot < name.length - 1 ? name.slice(dot + 1).toUpperCase().slice(0, 6) : '文件'
}
function fileTone(name: string) {
  const ext = fileFormat(name).toLowerCase()
  if (ext === 'pdf') return 'is-pdf'
  if (ext === 'doc' || ext === 'docx') return 'is-word'
  if (ext === 'xls' || ext === 'xlsx' || ext === 'csv') return 'is-sheet'
  if (ext === 'ppt' || ext === 'pptx') return 'is-slide'
  return 'is-text'
}
function sizeLabel(size: number) {
  if (size >= 1024 * 1024) return `${(size / 1024 / 1024).toFixed(1)} MB`
  return `${Math.max(1, Math.round(size / 1024))} KB`
}
function fileMeta(row: WorkspaceFile) {
  const version = selectedVersion(row)
  const parts = [fileFormat(row.name)]
  if (version) parts.push(sizeLabel(version.size))
  if (version?.page_count) parts.push(`${version.page_count} 页`)
  return parts.join(' · ')
}
function updatedLabel(row: WorkspaceFile) {
  const value = selectedVersion(row)?.updated_at
  const moment = value ? new Date(value) : null
  if (!moment || Number.isNaN(moment.getTime())) return '—'
  const time = moment.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
  const today = new Date(); today.setHours(0, 0, 0, 0)
  const day = new Date(moment); day.setHours(0, 0, 0, 0)
  const days = Math.round((today.getTime() - day.getTime()) / 86_400_000)
  if (days === 0) return `今天 ${time}`
  if (days === 1) return `昨天 ${time}`
  return moment.getFullYear() === today.getFullYear() ? `${moment.getMonth() + 1} 月 ${moment.getDate()} 日`
    : `${moment.getFullYear()} 年 ${moment.getMonth() + 1} 月 ${moment.getDate()} 日`
}

watch([notice, removeTarget, deleteTarget], ([message, removing, deleting], _previous, cleanup) => {
  if (!message || removing || deleting) return
  const timer = setTimeout(() => { notice.value = '' }, 2400)
  cleanup(() => clearTimeout(timer))
})
onBeforeUnmount(() => { alive = false; invalidate(true) })
watch(() => props.ownerId, () => {
  invalidate(true); query.value = ''; appliedQuery = ''; removed.value = false; notice.value = ''; listError.value = ''; progressBadge.value = ''; progressByVersion.value = {}
  if (positive(props.ownerId)) void loadFiles()
}, { immediate: true })
</script>

<template>
  <section class="file-workspace" aria-label="我的文件">
    <ConversationPreviewLayout :open="Boolean(previewOpen)" :context-key="ownerId" :reduce-motion="reduceMotion" dismiss-on-outside @dismiss="closePreview">
    <div class="file-directory">
    <header class="ws-page-heading file-heading"><div><h1>文件</h1><p>属于你的资料，清晰有序。</p></div></header>
    <div class="file-unified-bar">
      <div ref="workspaceTabs" class="file-view-selector" :class="{ 'is-still': reduceMotion }" role="tablist" aria-label="文件视图" @keydown="viewKeydown">
        <span class="file-view-thumb" :style="{ transform: `translateX(${activeViewIndex * 100}%)` }" aria-hidden="true"></span>
        <button v-for="view in views" :id="`workspace-${view.id}-tab`" :key="view.id" type="button" role="tab" class="file-view-option"
          :aria-controls="view.id === 'progress' ? 'workspace-progress-panel' : 'workspace-files-panel'" :aria-selected="activeView === view.id"
          :aria-label="view.id === 'progress' && progressBadge ? `${view.label}，${progressBadge} 项处理中` : undefined"
          :tabindex="activeView === view.id ? 0 : -1" :disabled="pending.size > 0" @click="selectView(view.id)">
          {{ view.label }}<span v-if="view.id === 'progress' && progressBadge" class="file-view-count" aria-hidden="true">{{ progressBadge }}</span>
        </button>
      </div>
      <div class="ws-toolbar-actions file-unified-actions">
        <template v-if="workspaceTab === 'files'">
          <form class="ws-search file-inline-search" @submit.prevent="applySearch">
            <UiIcon name="search" /><label for="workspace-file-query" class="ws-sr-only">搜索文件名</label>
            <input id="workspace-file-query" ref="searchInput" v-model="query" type="search" maxlength="200" aria-label="搜索文件名" placeholder="搜索文件名">
          </form>
          <div class="file-layout-switch" role="group" aria-label="展示方式">
            <button type="button" class="ws-icon-button" :aria-pressed="layoutMode === 'list'" aria-label="列表视图" title="列表视图" @click="layoutMode = 'list'"><UiIcon name="list" /></button>
            <button type="button" class="ws-icon-button" :aria-pressed="layoutMode === 'grid'" aria-label="卡片视图" title="卡片视图" @click="layoutMode = 'grid'"><UiIcon name="grid" /></button>
          </div>
        </template>
        <button v-else type="button" class="ws-icon-button file-progress-refresh" aria-label="刷新处理状态" title="刷新处理状态" @click="uploadProgress?.refresh()"><UiIcon name="refresh" /></button>
        <button type="button" class="primary file-upload-btn" aria-label="上传文件" @click="emit('upload', $event.currentTarget as HTMLElement)"><UiIcon name="upload" />上传文件</button>
      </div>
    </div>
    <div v-if="workspaceTab === 'files'" id="workspace-files-panel" role="tabpanel" :aria-labelledby="`workspace-${activeView}-tab`">
    <div v-if="rows.length && !removed" class="file-stat-bar" role="group" aria-label="文件状态筛选">
      <button v-card-tilt="{ maxTilt: 5, shift: 2 }" type="button" class="file-stat-chip" :aria-pressed="quickFilter === 'all'" @click="quickFilter = 'all'">
        <span>全部资料</span><strong>{{ fileStats.total }}</strong>
      </button>
      <button v-card-tilt="{ maxTilt: 5, shift: 2 }" type="button" class="file-stat-chip is-green" :aria-pressed="quickFilter === 'ready'" @click="quickFilter = 'ready'">
        <span><i aria-hidden="true"></i>可问答</span><strong>{{ fileStats.ready }}</strong>
      </button>
      <button v-card-tilt="{ maxTilt: 5, shift: 2 }" type="button" class="file-stat-chip is-blue" :aria-pressed="quickFilter === 'processing'" @click="quickFilter = 'processing'">
        <span><i aria-hidden="true"></i>处理中</span><strong>{{ fileStats.processing }}</strong>
      </button>
      <button v-card-tilt="{ maxTilt: 5, shift: 2 }" type="button" class="file-stat-chip is-amber" :aria-pressed="quickFilter === 'excluded'" @click="quickFilter = 'excluded'">
        <span><i aria-hidden="true"></i>已停用</span><strong>{{ fileStats.excluded }}</strong>
      </button>
    </div>
    <p v-if="listError" class="file-error" role="alert">{{ listError }}</p>
    <section class="ws-table-panel" :class="{ 'is-split-preview': Boolean(previewOpen) }" aria-label="文件列表">
      <div v-if="loading && !rows.length" class="ws-skeleton-table" role="status" aria-label="正在读取文件">
        <div v-for="n in 5" :key="n" class="ws-skeleton-tr"><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span></div>
      </div>
      <p v-else-if="loaded && !listError && !displayedRows.length" class="muted ws-table-empty">{{ removed ? '暂无仍可访问的已移除文件' : quickFilter !== 'all' ? '当前筛选下暂无文件' : '暂无可见文件' }}</p>
      <div v-if="displayedRows.length && layoutMode === 'grid'" class="file-card-grid ws-stagger">
        <article v-for="row in displayedRows" :key="row.id" v-card-tilt="{ maxTilt: 5.5, shift: 3.5 }" class="file-grid-card" :class="{ 'is-current': previewDocumentId === row.id }">
          <button type="button" class="file-grid-open" :aria-label="`查看文件：${row.name}`" :disabled="!selectedVersion(row)" @click="previewFile(row)">
            <div class="file-grid-cover" :class="fileTone(row.name)">
              <UiIcon name="file" />
              <span>{{ fileFormat(row.name) }}</span>
            </div>
            <strong class="file-grid-name"><FileNameLabel :name="row.name" /></strong>
            <small class="file-grid-meta">{{ fileMeta(row) }} · {{ updatedLabel(row) }}</small>
          </button>
          <div class="file-grid-foot">
            <span class="ws-badge" :class="qaState(row)[1]">{{ qaState(row)[0] }}</span>
            <div class="file-grid-ops">
              <button v-if="!row.removed" type="button" class="file-qa-action" :class="{ 'is-excluded': row.excluded }"
                :aria-label="`${row.excluded ? '启用问答' : '停用问答'}：${row.name}`" :disabled="pending.has(row.id)" @click="togglePreference(row)">
                {{ row.excluded ? '启用' : '停用' }}
              </button>
              <button v-if="deletable(row)" type="button" class="ws-icon-button" :aria-label="`删除：${row.name}`" title="删除" :disabled="pending.has(row.id)" @click="requestDelete(row)"><UiIcon name="trash" /></button>
            </div>
          </div>
        </article>
      </div>
      <div v-else-if="displayedRows.length" class="ws-table-wrap"><table class="file-table">
        <thead><tr><th scope="col">文件名称</th><th scope="col" class="ws-nowrap">来源</th><th scope="col" class="ws-nowrap">问答状态</th><th scope="col" class="ws-nowrap">更新于</th><th scope="col"><span class="ws-sr-only">操作</span></th></tr></thead>
        <tbody>
          <tr v-for="row in displayedRows" :key="row.id" class="file-row" :class="{ 'is-current': previewDocumentId === row.id }">
            <td><button type="button" class="ws-file-cell" :aria-label="`查看文件：${row.name}`" :disabled="!selectedVersion(row)" @click="previewFile(row)">
              <span class="ws-file-icon" :class="fileTone(row.name)" aria-hidden="true"><UiIcon name="file" /></span>
              <span class="ws-file-copy"><strong><FileNameLabel :name="row.name" /></strong><small>{{ fileMeta(row) }}</small></span>
            </button></td>
            <td class="file-origin-cell" :title="originLabel(row)">{{ originLabel(row) }}</td>
            <td class="ws-nowrap">
              <button v-if="inlineProgressFor(row)" type="button" class="file-inline-progress" :aria-label="`查看 ${row.name} 处理进度（${inlineProgressFor(row)!.progress_percent}%）`" @click="selectView('progress')">
                <span class="file-inline-progress-head"><span>{{ inlineProgressLabel(inlineProgressFor(row)!, qaState(row)[0]) }}</span><span>{{ inlineProgressFor(row)!.progress_percent }}%</span></span>
                <span class="up-track is-mini" aria-hidden="true"><i class="up-fill" :class="`is-${progressTone(inlineProgressFor(row)!)}`" :style="{ width: `${inlineProgressFor(row)!.progress_percent}%` }"></i></span>
              </button>
              <span v-else class="ws-badge" :class="qaState(row)[1]">{{ qaState(row)[0] }}</span>
            </td>
            <td class="ws-nowrap">{{ updatedLabel(row) }}</td>
            <td class="ws-row-actions"><button v-if="!row.removed" type="button" class="file-qa-action" :class="{ 'is-excluded': row.excluded }"
                :aria-label="`${row.excluded ? '启用问答' : '停用问答'}：${row.name}`" :disabled="pending.has(row.id)" @click="togglePreference(row)">
                {{ row.excluded ? '启用问答' : '停用问答' }}
              </button>
              <button v-if="deletable(row)" type="button" class="ws-icon-button" :aria-label="`删除：${row.name}`" title="删除" :disabled="pending.has(row.id)" @click="requestDelete(row)"><UiIcon name="trash" /></button></td>
          </tr>
        </tbody>
      </table></div>
      <footer v-if="rows.length" class="ws-table-footer"><span>{{ rows.length }} 份文件{{ hasNext ? '，还有更多' : '' }}</span>
        <button v-if="hasNext" type="button" class="quiet" :disabled="loading" @click="loadFiles(true)">加载更多文件</button></footer>
    </section>
    <dialog v-if="removeTarget" ref="removeDialog" class="file-remove-dialog" aria-labelledby="file-remove-heading" @cancel.prevent="cancelRemove()"
      @pointerdown="removeBackdrop.pointerdown" @pointercancel="removeBackdrop.pointercancel" @click="removeBackdrop.click">
      <h2 id="file-remove-heading">从我的文件移除</h2><p class="file-dialog-name"><FileNameLabel :name="removeTarget.name" /></p>
      <p>仅从我的文件移除，不影响组内其他成员</p><p class="muted">原件和其他共享关系保留，之后可在“已移除”中恢复。</p>
      <p v-if="notice" class="file-error" role="alert">{{ notice }}</p>
      <div class="file-actions">
        <button type="button" class="secondary danger" :disabled="pending.has(removeTarget.id)" @click="confirmRemove">{{ pending.has(removeTarget.id) ? '正在确认…' : '确认移除' }}</button></div>
    </dialog>
    <dialog v-if="deleteTarget" ref="deleteDialog" class="file-remove-dialog" aria-labelledby="file-delete-heading" @cancel.prevent="closeDeleteDialog()"
      @pointerdown="deleteBackdrop.pointerdown" @pointercancel="deleteBackdrop.pointercancel" @click="deleteBackdrop.click">
      <h2 id="file-delete-heading">删除文件</h2><p class="file-dialog-name"><FileNameLabel :name="deleteTarget.name" /></p>
      <p>删除后文件从你的文件列表消失，不再用于问答，且不能恢复。</p><p class="muted">只有未共享过的本人上传文件可以删除。</p>
      <p v-if="notice" class="file-error" role="alert">{{ notice }}</p>
      <div class="file-actions">
        <button type="button" class="secondary danger" :disabled="pending.has(deleteTarget.id)" @click="confirmDelete">{{ pending.has(deleteTarget.id) ? '正在删除…' : '确认删除' }}</button></div>
    </dialog>
    </div>
    <div v-show="workspaceTab === 'progress'" id="workspace-progress-panel" role="tabpanel" aria-labelledby="workspace-progress-tab">
      <UploadProcessingProgress v-if="positive(ownerId)" ref="uploadProgress" :key="ownerId" :owner-id="ownerId" compact-header @active-count="updateProgressBadge" @progress-rows="updateProgressRows" @identity-expired="expireIdentity" @upload="trigger => emit('upload', trigger)" @ask="row => emit('ask', row)" />
    </div>
    </div>
    <template #preview><slot name="preview" :file="detailFile" :version-id="detailFile ? selectedVersions[detailFile.id] : null"
      :source-label="detailFile ? originLabel(detailFile) : ''"
      :busy="detailFile ? pending.has(detailFile.id) : false" :select-version="selectDetailVersion" :toggle-preference="toggleDetailPreference"
      :remove="removeDetail" :restore="restoreDetail" :status-label="statusLabel"
      :deletable="detailFile ? deletable(detailFile) : false" :delete="deleteDetail" /></template>
    </ConversationPreviewLayout>
    <Teleport to="body">
      <div class="file-notice-host" :class="{ 'is-still': reduceMotion }" role="status" aria-live="polite" aria-atomic="true">
        <Transition name="file-notice">
          <p v-if="notice && !removeTarget && !deleteTarget" class="file-notice-pill">{{ notice }}</p>
        </Transition>
      </div>
    </Teleport>
  </section>
</template>

<style scoped>
.file-workspace { min-width: 0; min-height: 0; height: 100%; display: flex; font-family: var(--mra-font); }
.file-directory { flex: 1; min-height: 0; min-width: 0; overflow: auto; padding: 0 2px 24px; }
.ws-table-panel table { table-layout: auto; min-width: 680px; }
.file-heading { margin-bottom: 16px; }
.file-unified-bar { display: flex; flex-wrap: nowrap; align-items: center; justify-content: space-between; gap: 12px 16px; margin-bottom: 18px; }
.file-unified-actions { flex: 0 1 auto; display: flex; align-items: center; gap: 10px; margin-left: auto; min-width: 0; }
.file-inline-search { flex: 0 1 clamp(190px, 23vw, 276px); min-width: 170px; }
.file-layout-switch { display: inline-flex; flex: none; align-items: center; gap: 2px; height: 38px; box-sizing: border-box; padding: 3px; border-radius: 10px; border: 1px solid var(--border); background: var(--surface2); }
.file-layout-switch .ws-icon-button { width: 30px; height: 30px; min-height: 30px; border-radius: 7px; }
.file-layout-switch .ws-icon-button[aria-pressed="true"] { background: var(--surface); color: var(--primary); box-shadow: 0 1px 4px rgba(15, 23, 42, 0.08); }
.file-progress-refresh { flex: none; width: 38px; height: 38px; min-height: 38px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); }
.file-upload-btn { flex: none; height: 38px; min-height: 38px; padding: 0 16px; border-radius: 10px; white-space: nowrap; }
@media (max-width: 960px) {
  .file-unified-bar { flex-wrap: wrap; }
  .file-unified-actions { width: 100%; margin-left: 0; justify-content: flex-end; flex-wrap: wrap; }
  .file-inline-search { flex: 1 1 200px; min-width: 0; }
}
.file-stat-bar { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 18px; }
.conversation-shell .file-stat-chip {
  display: flex; align-items: center; justify-content: space-between; gap: 10px; min-height: 54px; padding: 12px 16px;
  border: 1px solid var(--border); border-radius: 15px; background: var(--surface-elevated);
  backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px); box-shadow: var(--mra-shadow-card);
  color: var(--muted); font-size: 12.5px; text-align: left;
}
.file-stat-chip span { display: inline-flex; align-items: center; gap: 7px; white-space: nowrap; }
.file-stat-chip i { width: 7px; height: 7px; border-radius: 50%; background: var(--muted); }
.file-stat-chip.is-green i { background: var(--green); }
.file-stat-chip.is-blue i { background: var(--blue); }
.file-stat-chip.is-amber i { background: var(--amber); }
.file-stat-chip strong { font-size: 19px; font-weight: 650; color: var(--text); font-variant-numeric: tabular-nums; }
.conversation-shell .file-stat-chip[aria-pressed="true"] { border-color: var(--mra-brand); background: color-mix(in srgb, var(--mra-brand-soft) 60%, var(--surface)); color: var(--text); }
.file-card-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(238px, 1fr)); gap: 14px; }
.file-grid-card {
  display: flex; flex-direction: column; gap: 12px; padding: 14px; border-radius: 18px;
  border: 1px solid var(--border); background: var(--surface); box-shadow: var(--mra-shadow-card);
  transition: border-color .2s var(--ease), box-shadow .22s var(--ease);
}
.file-grid-card.is-current { border-color: var(--mra-brand); }
.conversation-shell .file-grid-open {
  display: grid; gap: 8px; padding: 0; border: 0; background: transparent; color: var(--text);
  text-align: left; white-space: normal; word-break: normal; width: 100%;
}
.conversation-shell .file-grid-open:hover:not(:disabled) { background: transparent; }
.file-grid-cover {
  display: flex; align-items: center; justify-content: space-between; width: 100%; height: 68px; padding: 0 16px;
  box-sizing: border-box; border-radius: 13px; background: var(--surface2); color: var(--blue);
}
.file-grid-cover :deep(.ws-icon) { width: 28px; height: 28px; }
.file-grid-cover span { font-size: 13px; font-weight: 700; letter-spacing: .06em; opacity: .82; }
.file-grid-cover.is-pdf { background: rgba(201, 51, 43, 0.09); color: #c9332b; }
.file-grid-cover.is-word { background: rgba(23, 59, 94, 0.1); color: #173b5e; }
.file-grid-cover.is-sheet { background: rgba(20, 125, 84, 0.1); color: #147d54; }
.file-grid-cover.is-slide { background: rgba(180, 83, 9, 0.11); color: #b45309; }
.file-grid-cover.is-text { background: rgba(88, 86, 214, 0.1); color: #5856d6; }
:root[data-mra-appearance="dark"] .file-grid-cover.is-pdf { color: #f87171; }
:root[data-mra-appearance="dark"] .file-grid-cover.is-word { color: #6cb4ff; }
:root[data-mra-appearance="dark"] .file-grid-cover.is-sheet { color: #34d399; }
:root[data-mra-appearance="dark"] .file-grid-cover.is-slide { color: #fbbf24; }
:root[data-mra-appearance="dark"] .file-grid-cover.is-text { color: #a5b4fc; }
.file-grid-name { display: block; width: 100%; font-size: 13px; font-weight: 600; overflow: hidden; }
.file-grid-meta { color: var(--muted); font-size: 11.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.file-grid-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding-top: 10px; border-top: 1px solid color-mix(in srgb, var(--border) 70%, transparent); }
.file-grid-ops { display: inline-flex; align-items: center; gap: 4px; }
@media (max-width: 780px) { .file-stat-bar { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.ws-table-panel td:first-child { min-width: 210px; max-width: 480px; }
.ws-table-panel.is-split-preview { padding: 14px 16px 12px; }
.ws-table-panel.is-split-preview :is(th, td) { padding: 12px 10px; }
.ws-table-panel.is-split-preview td:first-child { min-width: 170px; max-width: 260px; }
.file-origin-cell { white-space: nowrap; max-width: 11em; overflow: hidden; text-overflow: ellipsis; color: var(--muted); font-size: 12.5px; }
.ws-file-copy strong { display: block; min-width: 0; max-width: 100%; overflow: hidden; }
.ws-file-copy :deep(.file-name-label) { display: block; width: auto; max-width: 100%; }
.ws-file-copy :deep(.file-name-end) { flex: 0 0 auto; white-space: pre; max-width: 58%; overflow: hidden; text-overflow: ellipsis; }
.file-actions button { border: 0; }
.file-format { height: 112px; display: grid; place-content: center; text-align: center; gap: 8px; background: var(--mra-surface-raised); color: var(--mra-accent); }
.file-format span { font-size: 24px; font-weight: 600; letter-spacing: .06em; }
.file-format small { color: var(--mra-muted); }
.file-card-content { display: grid; gap: 10px; padding: 18px; }
.file-card h2 { overflow-wrap: anywhere; line-height: 1.5; font-size: 16px; }
.file-card p { margin: 0; line-height: 1.6; }
.file-card label { font-size: 12px; color: var(--mra-muted); }
.file-card select { width: 100%; min-width: 0; border: 0; background: var(--mra-surface-raised); }
.file-version-state { color: var(--mra-muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.file-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.file-excluded { color: var(--mra-accent); font-size: 13px; }
.file-view-selector { position: relative; isolation: isolate; flex: none; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); width: min(100%, 312px); height: 38px; box-sizing: border-box; margin: 0; padding: 3px; border: 1px solid var(--border); border-radius: 11px; background: var(--surface2); }
.file-view-thumb { position: absolute; inset: 3px auto 3px 3px; width: calc((100% - 6px) / 3); border-radius: 8px; background: var(--surface); box-shadow: 0 1px 3px rgb(23 32 42 / 12%); transition: transform 240ms var(--ease); pointer-events: none; }
.file-view-option { position: relative; display: inline-flex; align-items: center; justify-content: center; gap: 5px; height: 30px; min-height: 30px; padding: 0 6px; border: 0; border-radius: 8px; background: transparent; color: var(--muted); font-size: 13px; white-space: nowrap; }
.file-view-option:hover:not(:disabled), .file-view-option[aria-selected="true"] { color: var(--text); background: transparent; }
.file-view-option[aria-selected="true"] { font-weight: 600; }
.file-view-count { min-width: 16px; padding: 0 4px; border-radius: 999px; background: var(--primary-soft); color: var(--primary); font-size: 11px; font-variant-numeric: tabular-nums; }
.file-qa-action { min-height: 34px; padding: 4px 10px; border: 1px solid transparent; border-radius: 999px; background: var(--surface2); color: var(--muted); font-size: 12px; white-space: nowrap; }
.file-qa-action:hover:not(:disabled), .file-qa-action.is-excluded { background: var(--primary-soft); color: var(--primary); }
.file-qa-action + .ws-icon-button { margin-left: 4px; }
@media (hover: hover) and (pointer: fine) {
  .file-row:not(:hover):not(:focus-within) .file-qa-action:not(.is-excluded) { opacity: 0; }
}
.file-notice-host { position: fixed; z-index: 60; bottom: max(24px, env(safe-area-inset-bottom)); left: 50%; width: max-content; max-width: calc(100% - 32px); transform: translateX(-50%); pointer-events: none; }
.file-notice-pill { margin: 0; padding: 9px 16px; border: 1px solid var(--border); border-radius: 999px; background: var(--surface); color: var(--text); text-align: center; font: 13px/1.6 var(--mra-font); box-shadow: var(--mra-shadow-popover); }
.file-notice-enter-active { transition: opacity 180ms ease, transform 320ms cubic-bezier(.34, 1.56, .64, 1); }
.file-notice-leave-active { transition: opacity 160ms ease, transform 160ms cubic-bezier(.4, 0, 1, 1); }
.file-notice-enter-from, .file-notice-leave-to { opacity: 0; transform: translateY(6px) scale(.96); }
.is-still .file-view-thumb, .is-still .file-notice-pill { transition: none; }
.file-notice-host.is-still .file-notice-enter-from, .file-notice-host.is-still .file-notice-leave-to { opacity: 1; transform: none; }
@media (prefers-reduced-motion: reduce) {
  .file-view-thumb, .file-notice-pill { transition: none; }
  .file-notice-enter-from, .file-notice-leave-to { opacity: 1; transform: none; }
}
@media (forced-colors: active) {
  .file-view-option[aria-selected="true"], .file-qa-action.is-excluded { outline: 1px solid Highlight; outline-offset: -1px; }
  .file-view-option:focus-visible, .file-qa-action:focus-visible { outline: 2px solid Highlight; outline-offset: 2px; }
}
.file-error { margin: 0 0 16px; line-height: 1.6; padding: 12px 14px; background: var(--mra-surface); border-radius: 8px; font-size: 12px; }
.file-row.is-current { background: var(--primary-soft); }
.file-error { color: var(--mra-danger); }
.file-remove-dialog { max-width: min(92vw, 420px); border: 1px solid color-mix(in srgb, var(--border) 90%, transparent); border-radius: 22px; padding: 26px 24px 20px; color: var(--mra-text); background: var(--mra-glass-strong, var(--mra-surface)); backdrop-filter: blur(26px) saturate(1.45); -webkit-backdrop-filter: blur(26px) saturate(1.45); box-shadow: var(--mra-shadow-dialog); text-align: center; }
.file-remove-dialog::backdrop { background: var(--workspace-backdrop, rgba(15, 23, 42, 0.28)); backdrop-filter: blur(6px); }
.file-remove-dialog h2 { margin: 0 0 8px; font-size: 17px; font-weight: 600; }
.file-remove-dialog p { margin-block: 10px; line-height: 1.55; font-size: 13px; }
.file-dialog-name { display: inline-block; max-width: 100%; padding: 6px 12px; border-radius: 10px; background: var(--surface2); font-size: 12.5px; font-weight: 500; overflow-wrap: anywhere; }
.file-actions { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: 8px; margin-top: 16px; }
.file-actions button { min-width: 140px; min-height: 40px; border-radius: 999px; }
.ws-file-icon.is-pdf { background: rgba(217, 45, 32, 0.1); color: #d92d20; }
.ws-file-icon.is-word { background: rgba(0, 102, 204, 0.1); color: #0066cc; }
.ws-file-icon.is-sheet { background: rgba(31, 138, 76, 0.1); color: #1f8a4c; }
.ws-file-icon.is-slide { background: rgba(217, 119, 6, 0.12); color: #b45309; }
.ws-file-icon.is-text { background: rgba(94, 92, 230, 0.1); color: #5e5ce6; }
:root[data-mra-appearance="dark"] .ws-file-icon.is-pdf { color: #f87171; }
:root[data-mra-appearance="dark"] .ws-file-icon.is-word { color: #60a5fa; }
:root[data-mra-appearance="dark"] .ws-file-icon.is-sheet { color: #34d399; }
:root[data-mra-appearance="dark"] .ws-file-icon.is-slide { color: #fbbf24; }
:root[data-mra-appearance="dark"] .ws-file-icon.is-text { color: #a5b4fc; }
</style>
