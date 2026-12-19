<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { useAutoSearch } from '../../autoSearch'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import FileNameLabel from './FileNameLabel.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { isGroupPage } from './groupWorkspaceTypes'
type Candidate = { version_id: number; document_id: number; name: string }
type CreationCapability = { can_create_group: boolean; revision: number }
type CreationPayload = { name: string; version_ids: number[]; idempotency_key: string; reason: string }
const props = defineProps<{ ownerId: number; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ 'identity-expired': []; submitted: [] }>()
const visible = ref(false), dialog = ref<HTMLDialogElement | null>(null), name = ref(''), reason = ref(''), query = ref(''), candidates = ref<Candidate[]>([]), selected = ref<Candidate[]>([])
const offset = ref(0), more = ref(false), loading = ref(false), pending = ref(false), error = ref(''), receipt = ref(''), uncertain = ref(false)
const capability = ref<CreationCapability | null>(null), capabilityLoading = ref(false), capabilityError = ref('')
let alive = true, generation = 0, request = 0, capabilityRequest = 0, writeRequest = 0, appliedQuery = '', key = '', posting = false
let candidateController: AbortController | null = null, capabilityController: AbortController | null = null, writeController: AbortController | null = null
let attempt: CreationPayload | null = null
const backdrop = dialogBackdrop(close)
function exact(value: unknown, keys: string[]): value is Record<string, unknown> { return !!value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === keys.length && keys.every(key => Object.prototype.hasOwnProperty.call(value, key)) }
function positive(value: unknown): value is number { return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 }
function candidate(value: unknown): value is Candidate { return exact(value, ['version_id', 'document_id', 'name']) && positive(value.version_id) && positive(value.document_id) && typeof value.name === 'string' && !!value.name.trim() && !value.name.includes('\0') }
function guard(requireDialog = true) { const epoch = generation, owner = props.ownerId; return () => alive && (!requireDialog || visible.value) && epoch === generation && owner === props.ownerId }
function clearCandidateRead() {
  request++; candidateController?.abort(); candidateController = null
  candidates.value = []; offset.value = 0; more.value = false; loading.value = false
}
function close() {
  if (pending.value && posting) uncertain.value = true
  generation++; capabilityRequest++; capabilityController?.abort(); capabilityController = null; capabilityLoading.value = false
  clearCandidateRead(); dialog.value?.close(); visible.value = false
}
async function readCapability(scope: () => boolean = guard(false)) {
  if (!scope() || !positive(props.ownerId)) return false
  const serial = ++capabilityRequest, controller = new AbortController()
  capabilityController?.abort(); capabilityController = controller
  const current = () => scope() && serial === capabilityRequest
  const timer = window.setTimeout(() => controller.abort(), 30_000)
  capability.value = null; capabilityLoading.value = true; capabilityError.value = ''; clearCandidateRead()
  try {
    const response = await fetch('/api/groups/creation-capability/', { credentials: 'same-origin', cache: 'no-store', signal: controller.signal })
    if (!current()) return false
    if (response.status === 401) { emit('identity-expired'); return false }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return false
    if (!exact(data, ['can_create_group', 'revision']) || typeof data.can_create_group !== 'boolean' || !positive(data.revision)) throw new Error()
    capability.value = { can_create_group: data.can_create_group, revision: data.revision }
    return data.can_create_group
  } catch { if (current()) capabilityError.value = '创建资格读取失败，请明确刷新后重试'; return false }
  finally { window.clearTimeout(timer); if (current()) { capabilityLoading.value = false; capabilityController = null } }
}
async function refreshCapability() {
  if (pending.value || capabilityLoading.value) return
  const current = guard(false)
  if (await readCapability(current) && current() && visible.value && !uncertain.value && !receipt.value) search()
}
async function open() {
  if (!alive || visible.value || pending.value || capabilityLoading.value || !positive(props.ownerId)) return
  visible.value = true; error.value = ''
  const current = guard()
  await nextTick()
  if (!current()) return
  dialog.value?.showModal()
  if (await readCapability(current) && current() && !receipt.value && !uncertain.value) search()
}
function search() {
  if (pending.value || uncertain.value || receipt.value || !visible.value || !capability.value?.can_create_group) return
  const value = query.value.trim()
  if (value.length > 200 || value.includes('\0')) { error.value = '文件名搜索最多200字，且不能包含空字符'; return }
  clearCandidateRead(); appliedQuery = value; void loadCandidates()
}
async function loadCandidates(append = false) {
  if (!visible.value || !capability.value?.can_create_group || pending.value || uncertain.value || receipt.value || loading.value || append && !more.value) return
  const valid = guard(), serial = ++request, page = append ? offset.value + 30 : 0
  if (!Number.isSafeInteger(page) || page < 0 || page > 1_000_000) { error.value = '文件目录页码无效，请重新搜索'; return }
  const controller = new AbortController(); candidateController?.abort(); candidateController = controller
  const current = () => valid() && serial === request
  const timer = window.setTimeout(() => controller.abort(), 30_000)
  loading.value = true; error.value = ''
  try {
    const parameters = new URLSearchParams({ q: appliedQuery, limit: '30', offset: String(page) })
    const response = await fetch(`/api/groups/creation-candidates/?${parameters}`, { credentials: 'same-origin', cache: 'no-store', signal: controller.signal })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status === 403) { capability.value = null; candidates.value = []; more.value = false; capabilityError.value = '创建资格或资料权限已变化，请刷新创建资格'; throw new Error() }
    if (response.status !== 200) throw new Error()
    const value: unknown = await response.json()
    if (!current()) return
    if (!isGroupPage(value, 30, page, candidate) || value.has_next && page + 30 > 1_000_000) throw new Error()
    const rows = append ? [...candidates.value, ...value.results] : value.results
    if (rows.some((row, index) => index > 0 && row.version_id <= rows[index - 1]!.version_id)) throw new Error()
    candidates.value = rows; offset.value = page; more.value = value.has_next
  } catch { if (current()) error.value = '本人可用于初建的原传文件读取失败，请刷新资格后重新搜索' }
  finally { window.clearTimeout(timer); if (current()) { loading.value = false; candidateController = null } }
}
function toggle(file: Candidate) {
  if (pending.value || uncertain.value || receipt.value) return
  if (selected.value.some(row => row.version_id === file.version_id)) selected.value = selected.value.filter(row => row.version_id !== file.version_id)
  else if (!candidates.value.some(row => row.version_id === file.version_id && row.document_id === file.document_id && row.name === file.name)) return
  else if (selected.value.length < 100) selected.value = [...selected.value, file]
  else error.value = '最多选择100个原传版本'
  key = ''; attempt = null
}
function validReceipt(value: unknown, payload: CreationPayload, owner: number) {
  return exact(value, ['group_id', 'name', 'creator_id', 'sharing_clearance', 'version_ids', 'created_at', 'replayed'])
    && positive(value.group_id) && value.name === payload.name && value.creator_id === owner && value.sharing_clearance === 0
    && Array.isArray(value.version_ids) && value.version_ids.length === payload.version_ids.length
    && value.version_ids.every((id, index) => positive(id) && id === payload.version_ids[index])
    && typeof value.created_at === 'string' && Number.isFinite(Date.parse(value.created_at)) && typeof value.replayed === 'boolean'
}
async function submit() {
  if (pending.value || receipt.value || capabilityLoading.value || !visible.value || !positive(props.ownerId)) return
  const requestedName = name.value.trim(), requestedReason = reason.value.trim(), versions = selected.value.map(row => row.version_id).sort((left, right) => left - right)
  if (!requestedName || requestedName.length > 200 || requestedName.includes('\0') || requestedReason.length > 500 || requestedReason.includes('\0')
    || versions.length > 100 || !versions.every(positive) || new Set(versions).size !== versions.length) { error.value = '请输入有效组名、最多500字说明，最多选择100个本人文件'; return }
  if (uncertain.value && (!attempt || attempt.name !== requestedName || attempt.reason !== requestedReason || attempt.version_ids.length !== versions.length || !attempt.version_ids.every((id, index) => id === versions[index]))) {
    error.value = '上次创建结果待确认，只能明确重试同一份提交信息'; return
  }
  const current = guard(), owner = props.ownerId, serial = ++writeRequest, retrying = uncertain.value
  const ownerCurrent = () => alive && owner === props.ownerId && serial === writeRequest
  pending.value = true; error.value = ''
  let timer: number | undefined
  try {
    if (!await readCapability(current)) { if (current()) error.value = capabilityError.value || '当前没有创建组资格，草稿已保留'; return }
    if (!current()) return
    const headers = await props.getCsrf(current)
    if (!current()) return
    if (!key) { const bytes = new Uint8Array(24); crypto.getRandomValues(bytes); key = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('') }
    const payload: CreationPayload = { name: requestedName, version_ids: versions, idempotency_key: key, reason: requestedReason }
    attempt = payload
    const controller = new AbortController(); writeController = controller
    timer = window.setTimeout(() => controller.abort(), 30_000); posting = true; uncertain.value = true
    const response = await fetch('/api/groups/', { method: 'POST', credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
      headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
    if (!current()) return
    if (response.status === 401) { uncertain.value = retrying; capability.value = null; emit('identity-expired'); return }
    if (response.status === 403) { uncertain.value = retrying; capability.value = null; capabilityError.value = '创建资格或资料权限已变化，请刷新创建资格'; error.value = '创建被拒绝，草稿已保留，请刷新资格和文件后重新确认'; return }
    if (response.status === 400) { uncertain.value = retrying; error.value = '创建信息未被接受，草稿已保留，请检查后重新确认'; return }
    if (response.status === 409) { uncertain.value = retrying; error.value = retrying ? '此前创建结果仍待确认，草稿已保留；请核对组目录后再明确重试同一提交' : '创建状态或提交信息已变化，草稿已保留；请刷新资格和文件后重新确认'; return }
    if (response.status !== 201) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!validReceipt(data, payload, owner)) throw new Error()
    uncertain.value = false; receipt.value = '组已创建，可在组目录查看'; emit('submitted')
  } catch { if (current()) error.value = posting ? '创建结果未确认，草稿已保留。请核对组目录后明确重试同一提交；不会自动重复创建' : '创建提交准备失败，草稿已保留，请检查后明确重试' }
  finally {
    if (timer !== undefined) window.clearTimeout(timer)
    if (ownerCurrent()) { pending.value = false; posting = false; writeController = null }
  }
}
function newDraft() {
  if (pending.value || !receipt.value) return
  name.value = ''; reason.value = ''; query.value = ''; selected.value = []; receipt.value = ''; error.value = ''; uncertain.value = false; key = ''; attempt = null
  void refreshCapability()
}
watch([name, reason], () => { if (!pending.value && !uncertain.value && !receipt.value) { key = ''; attempt = null } }, { flush: 'sync' })
watch(() => props.ownerId, () => {
  close(); writeRequest++; writeController?.abort(); writeController = null; pending.value = false; posting = false
  name.value = ''; reason.value = ''; query.value = ''; selected.value = []; error.value = ''; receipt.value = ''; uncertain.value = false; key = ''; attempt = null
  capability.value = null; capabilityError.value = ''; appliedQuery = ''
  if (positive(props.ownerId)) void readCapability()
}, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; close(); writeRequest++; writeController?.abort(); writeController = null })
defineExpose({ refresh: refreshCapability })
useAutoSearch(query, search)
</script>
<template>
  <div class="group-create-entry">
    <button v-if="capability?.can_create_group" type="button" class="primary entry-create" :disabled="capabilityLoading || pending" @click="open"><UiIcon name="plus" />{{ uncertain ? '查看未确认创建' : receipt ? '查看创建结果' : '创建组' }}</button>
    <button type="button" class="quiet entry-refresh" :disabled="capabilityLoading || pending" @click="refreshCapability">刷新创建资格</button>
    <LoadingPulse v-if="capabilityLoading" compact label="正在读取创建组资格…" /><p v-else-if="capabilityError" class="entry-status entry-alert" role="alert">{{ capabilityError }}</p>
    <p v-else-if="capability && !capability.can_create_group" class="entry-status">当前未获创建组资格，已有组的管理权限不受影响。</p>
    <p v-if="pending && !visible" class="entry-status" role="status">创建请求正在收束，请稍候核对结果。</p>
  </div>
  <dialog v-if="visible" ref="dialog" class="group-create-dialog" aria-labelledby="group-create-heading" @cancel.prevent="close" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
    <header class="create-heading"><div><p class="eyebrow">新的协作空间</p><h2 id="group-create-heading">创建组</h2></div>
      <button v-if="!receipt" type="button" class="quiet create-refresh" :disabled="capabilityLoading || pending" @click="refreshCapability">刷新创建资格</button></header>
    <div class="create-content">
      <LoadingPulse v-if="capabilityLoading" compact label="正在重新确认创建资格…" /><p v-if="capabilityError" class="alert" role="alert">{{ capabilityError }}</p>
      <p v-if="capability && !capability.can_create_group" class="alert">当前没有创建组资格，草稿已保留；已有组管理不受影响。</p>
      <template v-if="!receipt">
        <section class="create-card" aria-label="组信息"><label>组名<input v-model="name" maxlength="200" :disabled="pending || uncertain" /></label><label>创建说明<textarea v-model="reason" maxlength="500" :disabled="pending || uncertain" /></label></section>
        <section class="create-card" aria-label="初始共享文件">
          <h3>初始共享文件</h3>
          <p class="muted">可选。可以先建空组，之后在组里“上传并共享”。</p>
          <form class="ws-search create-search" @submit.prevent="search"><UiIcon name="search" /><input v-model="query" type="search" maxlength="200" aria-label="搜索本人可用于初建的原传" placeholder="查找本人文件" :disabled="pending || uncertain || !capability?.can_create_group" /></form>
          <LoadingPulse v-if="loading" compact label="正在加载本人原传文件…" /><p v-if="!loading && !error && capability?.can_create_group && !uncertain && !candidates.length" class="muted">暂无可选的本人文件</p>
          <ul class="create-candidates"><li v-for="file in candidates" :key="file.version_id"><button type="button" class="create-candidate" :disabled="pending || uncertain" :aria-pressed="selected.some(row => row.version_id === file.version_id)" :title="file.name" @click="toggle(file)"><span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span><span class="create-candidate-name"><FileNameLabel :name="file.name" />（版本 {{ file.version_id }}）</span><span class="create-check" aria-hidden="true"><UiIcon name="check" /></span></button></li></ul>
          <button v-if="more" type="button" class="quiet create-more" :disabled="loading || pending || uncertain || capabilityLoading" @click="loadCandidates(true)">更多文件</button><p class="create-count">已选 {{ selected.length }} 个版本</p>
          <ul class="create-selected"><li v-for="file in selected" :key="file.version_id"><FileNameLabel :name="file.name" /><button type="button" class="quiet" :disabled="pending || uncertain" @click="toggle(file)">移除选择</button></li></ul>
        </section>
        <p v-if="uncertain && !pending" class="notice" role="status">上次创建结果待确认。提交信息已锁定；可先核对组目录，再明确重试同一提交。</p>
        <footer class="create-footer"><button type="button" class="primary" :disabled="pending || capabilityLoading || !capability?.can_create_group || !name.trim()" @click="submit">{{ pending ? '正在确认创建…' : uncertain ? '明确重试同一创建' : '创建组' }}</button></footer>
      </template>
      <section v-if="receipt" class="create-card create-receipt"><p class="notice" role="status">{{ receipt }}</p><button type="button" :disabled="pending || capabilityLoading" @click="newDraft">创建另一个组</button></section>
      <p v-if="error" class="alert" role="alert">{{ error }}</p>
    </div>
  </dialog>
</template>
<style scoped>
.group-create-entry { display: flex; flex-wrap: nowrap; align-items: center; gap: 10px; min-width: 0; }
.entry-create { order: 3; }
.entry-refresh { order: 2; min-height: 30px; padding: 4px 8px; font-size: 11px; }
.entry-status { order: 1; max-width: 240px; margin: 0; color: var(--muted); font-size: 11px; line-height: 1.5; }
.entry-alert { color: var(--red); }
.group-create-dialog { margin: 0 0 0 auto; width: min(600px, 96vw); max-width: 96vw; height: 100dvh; max-height: 100dvh; box-sizing: border-box; padding: 0; overflow: auto;
  border: 0; border-radius: 0; color: var(--text); background: var(--bg); box-shadow: -15px 0 70px rgb(24 52 38 / 6%); }
.group-create-dialog[open] { animation: create-drawer-in .48s var(--ease); }
.group-create-dialog::backdrop { background: rgb(23 32 42 / 16%); }
.create-heading { position: sticky; top: 0; z-index: 1; display: flex; align-items: center; justify-content: space-between; gap: 20px; padding: 25px 30px; border-bottom: 1px solid var(--border); background: var(--bg); }
.create-heading .eyebrow { margin: 0; font-size: 9px; }
.create-heading h2 { margin: 5px 0 0; font-size: 23px; font-weight: 500; }
.create-refresh { min-height: 30px; padding: 4px 10px; font-size: 11px; }
.create-content { display: grid; gap: 18px; padding: 28px; }
.create-content > p { margin: 0; }
.create-card { display: grid; gap: 14px; min-width: 0; padding: 22px 24px; border-radius: 11px; background: var(--surface); }
.create-card h3 { margin: 0; font-size: 14px; }
.create-card p { margin: 0; line-height: 1.6; overflow-wrap: anywhere; }
.create-card label { display: grid; gap: 8px; color: var(--text); }
.create-card input, .create-card textarea { box-sizing: border-box; width: 100%; }
.create-card textarea { min-height: 96px; resize: vertical; }
.create-search { min-width: 0; background: var(--surface2); }
.create-candidates, .create-selected { display: grid; gap: 4px; margin: 0; padding: 0; list-style: none; }
.create-candidate { display: flex; align-items: center; justify-content: flex-start; gap: 12px; width: 100%; min-height: 0; padding: 8px 10px; border: 0; border-radius: 8px; background: transparent; text-align: left; white-space: normal; }
.create-candidate[aria-pressed="true"] { background: var(--primary-soft); color: var(--primary); }
.create-candidate-name { flex: 1; min-width: 0; overflow-wrap: anywhere; font-size: 12px; }
.create-check { display: inline-grid; place-content: center; width: 18px; height: 18px; flex: none; border: 1px solid var(--border); border-radius: 5px; color: transparent; transition: background-color .32s var(--ease), color .32s var(--ease); }
.create-check :deep(.ws-icon) { width: 12px; height: 12px; }
.create-candidate[aria-pressed="true"] .create-check { border-color: var(--primary); background: var(--primary); color: var(--primary-text); }
.create-more { justify-self: start; }
.create-count { color: var(--muted); font-size: 11px; }
.create-selected li { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 6px 10px; border-radius: 7px; background: var(--surface2); overflow-wrap: anywhere; font-size: 12px; }
.create-selected button { min-height: 26px; padding: 2px 8px; font-size: 11px; }
.create-footer { display: flex; justify-content: flex-end; }
.create-receipt { justify-items: start; }
@keyframes create-drawer-in { from { opacity: 0; translate: 20px 0; } to { opacity: 1; translate: 0 0; } }
@media (max-width: 720px) { .group-create-entry { flex-wrap: wrap; } .create-content { padding: 18px; } }
</style>
