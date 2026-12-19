<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { useAutoSearch } from '../../autoSearch'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import UiIcon from '../../ui/UiIcon.vue'
import FileNameLabel from '../documents/FileNameLabel.vue'
import { exact, integer, managementRequest, message, nullableDate, type ManagementProps } from './managementHttp'
type Version = { id: number; version: number; status: string; size: number; download_allowed: boolean; export_allowed: boolean; sha256: string; effective_from: string | null; effective_to: string | null }
type Original = { id: number; name: string; knowledge_base_id: number; standard_number: string; equipment_tag: string; discipline: string; versions: Version[]; globally_blocked: boolean; revision: number; deleted_at: string | null }
type Action = 'block' | 'unblock' | 'delete'
type Impact = { document_id: number; revision: number; version_count: number; active_group_count: number; active_assignment_count: number }
function isImpact(value: unknown): value is Impact {
  return exact(value, ['document_id', 'revision', 'version_count', 'active_group_count', 'active_assignment_count'])
    && integer(value.document_id) && integer(value.revision) && integer(value.version_count, 0)
    && integer(value.active_group_count, 0) && integer(value.active_assignment_count, 0)
}
function isVersion(value: unknown): value is Version {
  return exact(value, ['id', 'version', 'status', 'size', 'download_allowed', 'export_allowed', 'sha256', 'effective_from', 'effective_to'])
    && integer(value.id) && integer(value.version) && ['received', 'processing', 'review', 'searchable', 'failed', 'withdrawn'].includes(String(value.status))
    && integer(value.size, 0) && value.download_allowed === false && value.export_allowed === false
    && typeof value.sha256 === 'string' && /^[a-f0-9]{64}$/.test(value.sha256) && nullableDate(value.effective_from) && nullableDate(value.effective_to)
}
function isOriginal(value: unknown): value is Original {
  return exact(value, ['id', 'name', 'knowledge_base_id', 'standard_number', 'equipment_tag', 'discipline', 'versions', 'globally_blocked', 'revision', 'deleted_at'])
    && integer(value.id) && typeof value.name === 'string' && integer(value.knowledge_base_id) && typeof value.standard_number === 'string'
    && typeof value.equipment_tag === 'string' && typeof value.discipline === 'string' && Array.isArray(value.versions)
    && value.versions.length > 0 && value.versions.every(isVersion) && typeof value.globally_blocked === 'boolean' && integer(value.revision) && nullableDate(value.deleted_at)
}
const props = defineProps<ManagementProps>()
const emit = defineEmits<{ 'identity-expired': []; preview: [versionId: number] }>()
const rows = ref<Original[]>([]), query = ref(''), status = ref(''), pending = ref(false), loaded = ref(false), error = ref(''), notice = ref(''), offset = ref(0), more = ref(false)
const selectedVersions = ref<Record<number, number>>({}), selection = ref<{ row: Original; action: Action } | null>(null), dialog = ref<HTMLDialogElement | null>(null)
const reason = ref(''), writing = ref(false), preparing = ref(false), writeError = ref(''), stale = ref(false)
const impact = ref<Impact | null>(null)
let alive = true, ownerEpoch = 0, epoch = 0, actionEpoch = 0, appliedQuery = '', appliedStatus = '', commandKey = ''
const expired = () => emit('identity-expired'), backdrop = dialogBackdrop(close)
const labels: Record<string, string> = { received: '已接收', processing: '处理中', review: '待审核', searchable: '可检索', failed: '失败', withdrawn: '已撤下' }
function formatDeletedAt(value: string) {
  const moment = new Date(value)
  if (Number.isNaN(moment.getTime())) return value
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${moment.getFullYear()}-${pad(moment.getMonth() + 1)}-${pad(moment.getDate())} ${pad(moment.getHours())}:${pad(moment.getMinutes())}`
}
function close(notify = true) {
  if (writing.value && notify) { stale.value = true; notice.value = '全局操作的提交结果待确认，请等待请求收束后重新读取原件；不会自动重试。' }
  actionEpoch++; selection.value = null; impact.value = null; preparing.value = false; dialog.value?.close()
}
async function load(next = 0) {
  if (writing.value) return
  close()
  const request = ++epoch, owner = props.ownerId, current = () => alive && request === epoch && owner === props.ownerId
  pending.value = true; loaded.value = false; stale.value = true; error.value = ''; rows.value = []; selectedVersions.value = {}
  try {
    const params = new URLSearchParams({ view: 'originals', q: appliedQuery, limit: '30', offset: String(next) })
    if (appliedStatus) params.set('status', appliedStatus)
    const data = await managementRequest(`/api/documents/?${params}`, current, expired)
    if (!exact(data, ['results', 'offset', 'limit', 'has_next']) || data.offset !== next || data.limit !== 30
      || typeof data.has_next !== 'boolean' || !Array.isArray(data.results) || data.results.length > 30 || !data.results.every(isOriginal)
      || data.results.some((row, index, all) => index > 0 && row.id <= all[index - 1]!.id)) throw new Error('原件目录回执无效')
    rows.value = data.results; offset.value = next; more.value = data.has_next; loaded.value = true; stale.value = false
    for (const row of rows.value) selectedVersions.value[row.id] = row.versions[0]!.id
  } catch (failure) { if (current()) error.value = message(failure) }
  finally { if (current()) pending.value = false }
}
function search() { if (writing.value) return; appliedQuery = query.value.trim(); appliedStatus = status.value; void load() }
function preview(row: Original) {
  const id = selectedVersions.value[row.id]
  if (writing.value || pending.value || stale.value || row.deleted_at || row.globally_blocked || !row.versions.some(version => version.id === id)) return
  close(); emit('preview', id!)
}
async function choose(row: Original, action: Action) {
  if (writing.value || pending.value || stale.value || row.deleted_at || action === 'block' && row.globally_blocked || action === 'unblock' && !row.globally_blocked) return
  close(); selection.value = { row: { ...row, versions: [...row.versions] }, action }; reason.value = ''; stale.value = false; writeError.value = ''; commandKey = crypto.randomUUID()
  const request = actionEpoch, owner = props.ownerId, current = () => alive && request === actionEpoch && props.ownerId === owner && selection.value !== null
  preparing.value = true; await nextTick()
  if (!current()) return
  dialog.value?.showModal()
  try { impact.value = await readImpact(row, current) }
  catch (failure) { if (current()) { stale.value = true; writeError.value = `${message(failure)}；请重新读取原件后确认` } }
  finally { if (current()) preparing.value = false }
}
async function readImpact(row: Original, current: () => boolean) {
  const data = await managementRequest(`/api/documents/${row.id}/moderation/`, current, expired)
  if (!isImpact(data) || data.document_id !== row.id || data.revision !== row.revision) throw new Error('原件或影响范围修订已变化')
  return data
}
async function submit() {
  const selected = selection.value, request = actionEpoch, owner = props.ownerId, ownerGeneration = ownerEpoch
  const confirmedImpact = impact.value ? { ...impact.value } : null
  if (!selected || !confirmedImpact || writing.value || preparing.value || stale.value || !reason.value.trim()) return
  const current = () => alive && request === actionEpoch && owner === props.ownerId && selection.value === selected
  const notes = reason.value.trim(); writing.value = true; writeError.value = ''
  try {
    const headers = await props.getCsrf(current); if (!current()) return
    const fresh = await readImpact(selected.row, current)
    if (fresh.version_count !== confirmedImpact.version_count || fresh.active_group_count !== confirmedImpact.active_group_count
      || fresh.active_assignment_count !== confirmedImpact.active_assignment_count) throw new Error('影响范围已变化，请重新读取并确认')
    const data = await managementRequest(`/api/documents/${selected.row.id}/moderation/`, current, expired, {
      method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ action: selected.action, reason: notes, expected_revision: selected.row.revision, idempotency_key: commandKey }),
    })
    if (!exact(data, ['document_id', 'action', 'globally_blocked', 'revision', 'replayed', ...(selected.action === 'delete' ? ['deleted_at'] : [])])
      || data.document_id !== selected.row.id || data.action !== selected.action || data.globally_blocked !== (selected.action !== 'unblock')
      || data.revision !== selected.row.revision + 1 || typeof data.replayed !== 'boolean'
      || selected.action === 'delete' && (typeof data.deleted_at !== 'string' || !nullableDate(data.deleted_at))) throw new Error('全局治理回执未确认')
    notice.value = selected.action === 'delete' ? '原件已逻辑删除，禁止继续使用；不代表物理数据或备份已清理'
      : selected.action === 'block' ? '原件已全局封禁，所有组与分配来源受影响' : '已解除全局封禁；仍受当前共享、个人偏好及其他治理限制'
    writing.value = false; close(); void load(offset.value)
  } catch (failure) { if (current()) { stale.value = true; writeError.value = `${message(failure)}；请重新读取后确认，不会自动重试` } }
  finally { if (alive && ownerGeneration === ownerEpoch && owner === props.ownerId) writing.value = false }
}
watch(() => props.ownerId, () => {
  ownerEpoch++; epoch++; close(false); writing.value = false; pending.value = false; stale.value = false; notice.value = ''; query.value = ''; status.value = ''
  search()
}, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; ownerEpoch++; epoch++; close(false) })
useAutoSearch(() => [query.value, status.value], search)
</script>
<template>
  <section class="managed-originals" aria-label="全部原件管理">
    <p class="managed-lead">管理员管理逻辑原件的全部版本。目录记录不等于内容预览许可。</p>
    <form class="ws-toolbar managed-toolbar" @submit.prevent="search">
      <label class="ws-search"><UiIcon name="search" /><span class="ws-sr-only">文件名称</span><input v-model="query" maxlength="200" :disabled="writing" placeholder="搜索文件名称"></label>
      <label class="managed-status">版本状态<select v-model="status" :disabled="writing"><option value="">全部</option><option v-for="(label, key) in labels" :key="key" :value="key">{{ label }}</option></select></label>
    </form>
    <p v-if="error" class="alert" role="alert">{{ error }}</p><p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <section class="ws-table-panel">
      <div v-if="pending && !rows.length" class="ws-skeleton-table" role="status" aria-label="正在读取原件">
        <div v-for="n in 4" :key="n" class="ws-skeleton-tr"><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span></div>
      </div>
      <div v-if="rows.length" class="ws-table-wrap"><table class="managed-table">
        <thead><tr><th scope="col" class="managed-name-col">文件名称</th><th scope="col" class="ws-nowrap">版本</th><th scope="col" class="ws-nowrap">状态</th><th scope="col" class="ws-col-actions">操作</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.id">
          <td class="managed-name-col"><span class="ws-file-cell"><span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span><span class="ws-file-copy"><strong><FileNameLabel :name="row.name || `文件 ${row.id}`" /></strong><small>原件 ID {{ row.id }}<template v-if="row.deleted_at"> · 删除于 {{ formatDeletedAt(row.deleted_at) }}，不能通过解封恢复</template></small></span></span></td>
          <td class="ws-nowrap"><label class="ws-sr-only" :for="`original-version-${row.id}`">版本</label><select :id="`original-version-${row.id}`" v-model="selectedVersions[row.id]" class="managed-version-select"><option v-for="version in row.versions" :key="version.id" :value="version.id">版本 {{ version.version }} · {{ labels[version.status] }} · {{ (version.size / 1024 / 1024).toFixed(1) }} MB</option></select></td>
          <td class="ws-nowrap"><span class="ws-badge" :class="row.deleted_at ? 'red' : row.globally_blocked ? 'amber' : 'green'">{{ row.deleted_at ? '已逻辑删除' : row.globally_blocked ? '全局封禁' : '正常' }}</span></td>
          <td class="ws-col-actions"><div class="managed-actions">
            <button class="quiet" :disabled="writing || stale || !!row.deleted_at || row.globally_blocked" @click="preview(row)">查看文件</button>
            <template v-if="!row.deleted_at"><button v-if="row.globally_blocked" class="quiet" :disabled="writing || stale" @click="choose(row, 'unblock')">解除全局封禁</button><button v-else class="quiet" :disabled="writing || stale" @click="choose(row, 'block')">全局封禁</button><button class="quiet danger" :disabled="writing || stale" @click="choose(row, 'delete')">逻辑删除原件</button></template>
          </div></td>
        </tr></tbody>
      </table></div>
      <p v-if="loaded && !rows.length" class="muted ws-table-empty">没有符合条件的原件</p>
      <nav class="ws-table-footer" aria-label="原件分页"><span>第 {{ offset / 30 + 1 }} 页</span><span class="managed-pager"><button class="quiet" :disabled="pending || writing || !offset" @click="load(offset - 30)">上一页</button><button class="quiet" :disabled="pending || writing || !more" @click="load(offset + 30)">下一页</button></span></nav>
    </section>
    <dialog ref="dialog" @cancel.prevent="close()" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click"><template v-if="selection"><h3>{{ selection.action === 'delete' ? '确认逻辑删除原件' : selection.action === 'block' ? '确认全局封禁' : '确认解除全局封禁' }}</h3><p><FileNameLabel :name="selection.row.name" /> · 原件 ID {{ selection.row.id }}</p><LoadingPulse v-if="preparing" compact label="正在读取真实影响摘要…" />
      <div v-if="impact"><p>当前快照：全部版本 {{ impact.version_count }} 个；有效组关系涉及 {{ impact.active_group_count }} 个组；有效直接分配 {{ impact.active_assignment_count }} 条。</p><p>组数按启用组中未到期有效关系去重，包含当前隐藏或禁用关系；分配数按未到期有效记录统计，不是实际受众人数。</p></div>
      <p>全局操作覆盖本原件全部版本、所有来源及后续使用，不仅限于当前摘要；其他独立原件不受影响。</p><p v-if="selection.action === 'delete'">删除后禁止继续使用，不能通过解封恢复。组资产关系、审计及必要保留仍存在；这不是物理清理。</p><p v-else-if="selection.action === 'unblock'">解封不会恢复已过期、撤销或被其他治理禁止的来源，也不会改变个人问答屏蔽。</p><label>原因<textarea v-model="reason" maxlength="500" :disabled="writing || preparing"></textarea></label><p v-if="writeError" role="alert">{{ writeError }}</p><div class="managed-dialog-actions"><button type="button" :class="selection.action === 'delete' ? 'danger' : 'primary'" :disabled="writing || preparing || stale || !impact || !reason.trim()" @click="submit">确认全局操作</button></div></template></dialog>
  </section>
</template>
<style scoped>
.managed-lead { margin: 0 0 14px; color: var(--muted); font-size: 12.5px; }
.managed-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-start; gap: 12px 14px; margin-bottom: 16px; }
.managed-status { display: inline-flex; align-items: center; gap: 8px; height: 38px; white-space: nowrap; font-size: 12.5px; color: var(--muted); }
.managed-status select { min-width: 118px; height: 38px; min-height: 38px; border-radius: 10px; }
.managed-table { min-width: 720px; }
.managed-name-col { min-width: 260px; max-width: 440px; }
.managed-name-col .ws-file-copy strong { display: block; min-width: 0; max-width: 100%; overflow: hidden; }
.managed-name-col .ws-file-copy :deep(.file-name-label) { display: block; width: auto; max-width: 100%; }
.managed-name-col .ws-file-copy :deep(.file-name-end) { flex: 0 0 auto; white-space: pre; max-width: 58%; overflow: hidden; text-overflow: ellipsis; }
.managed-version-select { width: auto; min-width: 204px; max-width: 260px; white-space: nowrap; }
.managed-actions { display: inline-flex; flex-wrap: nowrap; align-items: center; justify-content: flex-end; gap: 6px; white-space: nowrap; }
.managed-pager { display: flex; gap: 8px; }
.managed-dialog-actions { display: flex; justify-content: flex-end; margin-top: 16px; }
dialog { border: 1px solid color-mix(in srgb, var(--border) 90%, transparent); border-radius: 22px; padding: 26px; width: min(92vw, 560px); color: var(--mra-text); background: var(--mra-glass-strong, var(--mra-surface)); backdrop-filter: blur(26px) saturate(1.45); -webkit-backdrop-filter: blur(26px) saturate(1.45); box-shadow: var(--mra-shadow-dialog); }
dialog::backdrop { background: var(--workspace-backdrop, rgba(15, 23, 42, 0.28)); backdrop-filter: blur(6px); }
dialog h3 { margin: 0 0 8px; font-size: 18px; font-weight: 600; letter-spacing: -.01em; }
dialog label { display: grid; gap: 6px; margin: 14px 0; }
dialog textarea { width: 100%; }
</style>
