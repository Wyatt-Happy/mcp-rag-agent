<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { useAutoSearch } from '../../autoSearch'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import FileNameLabel from '../documents/FileNameLabel.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { isGroupPage } from '../documents/groupWorkspaceTypes'
import { exact, integer, isManagedGroup, isManagedUser, managementRequest, message, nullableDate, type ManagedGroup, type ManagedUser, type ManagementProps } from './managementHttp'
type Candidate = { version_id: number; document_id: number; name: string }
type Assignment = { id: number; version_id: number; user_id: number; user_name: string; active: boolean; clearance: number; expires_at: string | null; revision: number }
function isCandidate(value: unknown): value is Candidate { return exact(value, ['version_id', 'document_id', 'name']) && integer(value.version_id) && integer(value.document_id) && typeof value.name === 'string' }
function isAssignment(value: unknown): value is Assignment {
  return exact(value, ['id', 'version_id', 'user_id', 'user_name', 'active', 'clearance', 'expires_at', 'revision']) && integer(value.id) && integer(value.version_id)
    && integer(value.user_id) && typeof value.user_name === 'string' && typeof value.active === 'boolean' && integer(value.clearance, 0) && value.clearance <= 3 && nullableDate(value.expires_at) && integer(value.revision)
}
type Confirmation = { file: Candidate; target: 'user' | 'group' | 'revoke'; targetId: number; targetName: string; revision: number; reason: string; clearance: number; expiresAt: string | null; assignment: Assignment | null }
const props = defineProps<ManagementProps>()
const emit = defineEmits<{ 'identity-expired': []; preview: [versionId: number] }>()
const candidates = ref<Candidate[]>([]), query = ref(''), candidatePending = ref(false), candidateError = ref(''), candidateOffset = ref(0), candidateMore = ref(false), candidateLoaded = ref(false)
const file = ref<Candidate | null>(null), assignments = ref<Assignment[]>([]), assignmentPending = ref(false), assignmentError = ref(''), assignmentOffset = ref(0), assignmentMore = ref(false)
const targetType = ref<'user' | 'group'>('user'), targetQuery = ref(''), users = ref<ManagedUser[]>([]), groups = ref<ManagedGroup[]>([]), targetPending = ref(false), targetError = ref(''), targetOffset = ref(0), targetMore = ref(false)
const selectedUser = ref<{ id: number; name: string } | null>(null), selectedGroup = ref<ManagedGroup | null>(null), editing = ref<Assignment | null>(null)
const clearance = ref(''), expiry = ref(''), reason = ref(''), notice = ref(''), formError = ref('')
const confirmation = ref<Confirmation | null>(null), dialog = ref<HTMLDialogElement | null>(null), writing = ref(false), writeError = ref(''), stale = ref(false)
let alive = true, ownerEpoch = 0, candidateEpoch = 0, assignmentEpoch = 0, targetEpoch = 0, actionEpoch = 0, appliedQuery = '', appliedTargetQuery = ''
const expired = () => emit('identity-expired'), backdrop = dialogBackdrop(close)
function close(notify = true) {
  if (writing.value && notify) { stale.value = true; notice.value = '分配操作的提交结果待确认，请等待请求收束后重新选择文件并读取关系；不会自动重试。' }
  actionEpoch++; confirmation.value = null; dialog.value?.close()
}
async function loadCandidates(next = 0) {
  if (writing.value) return
  close()
  const epoch = ++candidateEpoch, current = () => alive && epoch === candidateEpoch
  candidatePending.value = true; candidateError.value = ''; candidateLoaded.value = false; candidates.value = []
  try {
    const parameters = new URLSearchParams({ q: appliedQuery, limit: '30', offset: String(next) })
    const data = await managementRequest(`/api/management/file-candidates/?${parameters}`, current, expired)
    if (!isGroupPage(data, 30, next, isCandidate)) throw new Error('文件候选回执无效')
    candidates.value = data.results; candidateOffset.value = next; candidateMore.value = data.has_next; candidateLoaded.value = true
  } catch (failure) { if (current()) candidateError.value = message(failure) }
  finally { if (current()) candidatePending.value = false }
}
function searchFiles() { if (writing.value) return; close(); file.value = null; assignmentEpoch++; assignments.value = []; assignmentPending.value = false; resetTarget(); appliedQuery = query.value.trim(); void loadCandidates() }
function selectFile(row: Candidate) { if (writing.value || candidatePending.value) return; close(); stale.value = false; file.value = { ...row }; resetTarget(); assignments.value = []; void loadAssignments(); void loadTargets() }
function resetTarget() { targetEpoch++; selectedUser.value = null; selectedGroup.value = null; editing.value = null; clearance.value = ''; expiry.value = ''; reason.value = ''; formError.value = ''; users.value = []; groups.value = []; targetPending.value = false }
async function loadAssignments(next = 0) {
  if (!file.value || writing.value) return
  close()
  const version = file.value.version_id, epoch = ++assignmentEpoch, current = () => alive && epoch === assignmentEpoch && file.value?.version_id === version
  assignmentPending.value = true; assignmentError.value = ''; assignments.value = []
  try {
    const data = await managementRequest(`/api/management/file-assignments/?version_id=${version}&limit=30&offset=${next}`, current, expired)
    if (!isGroupPage(data, 30, next, isAssignment) || data.results.some(row => row.version_id !== version)) throw new Error('分配关系回执无效')
    assignments.value = data.results; assignmentOffset.value = next; assignmentMore.value = data.has_next
  } catch (failure) { if (current()) assignmentError.value = message(failure) }
  finally { if (current()) assignmentPending.value = false }
}
async function loadTargets(next = 0) {
  if (writing.value) return
  close()
  const epoch = ++targetEpoch, type = targetType.value, current = () => alive && epoch === targetEpoch && type === targetType.value
  targetPending.value = true; targetError.value = ''; users.value = []; groups.value = []
  try {
    const parameters = new URLSearchParams({ q: appliedTargetQuery, limit: '30', offset: String(next) })
    const data = await managementRequest(`/api/management/${type === 'user' ? 'users' : 'groups'}/?${parameters}`, current, expired)
    if (type === 'user') {
      if (!isGroupPage(data, 30, next, isManagedUser)) throw new Error('用户候选回执无效')
      users.value = data.results; targetMore.value = data.has_next
    } else {
      if (!isGroupPage(data, 30, next, isManagedGroup)) throw new Error('组候选回执无效')
      groups.value = data.results; targetMore.value = data.has_next
    }
    targetOffset.value = next
  } catch (failure) { if (current()) targetError.value = message(failure) }
  finally { if (current()) targetPending.value = false }
}
function searchTargets() { if (writing.value) return; close(); resetTarget(); appliedTargetQuery = targetQuery.value.trim(); void loadTargets() }
function switchTarget() { if (writing.value) return; targetQuery.value = ''; appliedTargetQuery = ''; searchTargets() }
function chooseUser(user: ManagedUser) {
  if (writing.value || stale.value || targetPending.value || !user.active || user.deleted) return
  selectedUser.value = { id: user.id, name: user.display_name || user.username }; selectedGroup.value = null; editing.value = null; clearance.value = ''; expiry.value = ''
}
function chooseGroup(group: ManagedGroup) { if (!writing.value && !stale.value && !targetPending.value && group.active) { selectedGroup.value = { ...group }; selectedUser.value = null; editing.value = null } }
function edit(row: Assignment) {
  if (writing.value || stale.value || assignmentPending.value) return
  close(); targetType.value = 'user'; selectedUser.value = { id: row.user_id, name: row.user_name }; selectedGroup.value = null; editing.value = { ...row }
  clearance.value = String(row.clearance)
  expiry.value = row.expires_at ? new Date(Date.parse(row.expires_at) - new Date(row.expires_at).getTimezoneOffset() * 60_000).toISOString().slice(0, 23) : ''
  reason.value = ''; formError.value = ''
}
async function prepare(revoke: Assignment | null = null) {
  if (!file.value || writing.value || stale.value || assignmentPending.value || targetPending.value) return
  formError.value = ''
  if (!reason.value.trim()) { formError.value = '请填写操作原因'; return }
  let expiresAt: string | null = null
  if (!revoke && targetType.value === 'user' && expiry.value) {
    const value = Date.parse(expiry.value)
    if (!Number.isFinite(value) || value <= Date.now()) { formError.value = '期限必须为未来时间'; return }
    expiresAt = new Date(value).toISOString()
  }
  if (!revoke && (targetType.value === 'user' ? !selectedUser.value || !/^[0-3]$/.test(clearance.value) : !selectedGroup.value)) {
    formError.value = '请选择目标；个人分配还需明确选择资料级别'; return
  }
  close(); stale.value = false; writeError.value = ''
  confirmation.value = { file: { ...file.value }, target: revoke ? 'revoke' : targetType.value,
    targetId: revoke?.user_id ?? (targetType.value === 'user' ? selectedUser.value!.id : selectedGroup.value!.id),
    targetName: revoke ? revoke.user_name : targetType.value === 'user' ? selectedUser.value!.name : selectedGroup.value!.name,
    revision: revoke?.revision ?? (targetType.value === 'user' ? editing.value?.revision ?? 0 : selectedGroup.value!.revision),
    reason: reason.value.trim(), clearance: revoke?.clearance ?? Number(clearance.value), expiresAt: revoke?.expires_at ?? expiresAt,
    assignment: revoke ? { ...revoke } : editing.value ? { ...editing.value } : null }
  const epoch = actionEpoch; await nextTick(); if (alive && epoch === actionEpoch && confirmation.value) dialog.value?.showModal()
}
async function submit() {
  const operation = confirmation.value, epoch = actionEpoch, ownerGeneration = ownerEpoch
  if (!operation || writing.value || stale.value) return
  const current = () => alive && epoch === actionEpoch && confirmation.value === operation && file.value?.version_id === operation.file.version_id
  writing.value = true; writeError.value = ''
  try {
    const headers = await props.getCsrf(current); if (!current()) return
    const isGroup = operation.target === 'group', revoke = operation.target === 'revoke'
    const url = isGroup ? `/api/management/groups/${operation.targetId}/files/` : revoke ? `/api/management/file-assignments/${operation.assignment!.id}/` : '/api/management/file-assignments/'
    const body = isGroup ? { version_id: operation.file.version_id, expected_revision: operation.revision, reason: operation.reason }
      : revoke ? { expected_revision: operation.revision, reason: operation.reason }
      : { version_id: operation.file.version_id, user_id: operation.targetId, clearance: operation.clearance, expires_at: operation.expiresAt, expected_revision: operation.revision, reason: operation.reason }
    const data = await managementRequest(url, current, expired, { method: revoke ? 'DELETE' : 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body) }, [isGroup || !revoke && operation.revision === 0 ? 201 : 200])
    if (isGroup) {
      if (!exact(data, ['group_id', 'group_revision', 'file']) || data.group_id !== operation.targetId || data.group_revision !== operation.revision + 1
        || !exact(data.file, ['id', 'document_id', 'version_id', 'name', 'revision']) || !integer(data.file.id) || data.file.document_id !== operation.file.document_id
        || data.file.version_id !== operation.file.version_id || data.file.name !== operation.file.name || !integer(data.file.revision)) throw new Error('组分配回执未确认')
    } else if (!isAssignment(data) || data.version_id !== operation.file.version_id || data.user_id !== operation.targetId
      || data.active !== !revoke || data.revision !== operation.revision + 1 || data.clearance !== operation.clearance
      || (operation.assignment !== null && data.id !== operation.assignment.id)
      || (data.expires_at === null || operation.expiresAt === null ? data.expires_at !== operation.expiresAt : Date.parse(data.expires_at) !== Date.parse(operation.expiresAt))) throw new Error('个人分配回执未确认')
    notice.value = revoke ? '个人文件分配已撤销，原件和其他来源保留' : isGroup ? '已分配到该组；不代表索引处理完成' : '个人文件分配已保存'
    writing.value = false; close(); resetTarget(); void loadAssignments(); void loadTargets()
  } catch (failure) { if (current()) { stale.value = true; writeError.value = `${message(failure)}；重新读取并确认后才能重试` } }
  finally { if (alive && ownerGeneration === ownerEpoch) writing.value = false }
}
watch(() => props.ownerId, () => {
  ownerEpoch++; candidateEpoch++; assignmentEpoch++; targetEpoch++; close(false); writing.value = false; stale.value = false; notice.value = ''
  query.value = ''; targetQuery.value = ''; targetType.value = 'user'; appliedTargetQuery = ''; searchFiles()
}, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; ownerEpoch++; candidateEpoch++; assignmentEpoch++; targetEpoch++; close(false) })
useAutoSearch(query, searchFiles)
useAutoSearch(targetQuery, searchTargets)
</script>
<template>
  <section class="management-page assign-page" aria-label="文件分配">
    <p v-if="candidateError" class="alert" role="alert">{{ candidateError }}</p><p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <div class="assign-split">
      <div class="assign-main">
        <section class="ws-table-panel assign-panel" aria-labelledby="assign-candidates-heading">
          <h2 id="assign-candidates-heading" class="assign-panel-title">待分配材料</h2>
          <form class="ws-toolbar assign-toolbar" @submit.prevent="searchFiles"><label class="ws-search"><UiIcon name="search" /><span class="ws-sr-only">文件名称</span><input v-model="query" maxlength="200" :disabled="writing" placeholder="搜索文件名称"></label></form>
          <div v-if="candidatePending && !candidates.length" class="ws-skeleton-table" role="status" aria-label="正在读取文件">
            <div v-for="n in 4" :key="n" class="ws-skeleton-tr"><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span></div>
          </div>
          <ul class="assign-files">
            <li v-for="row in candidates" :key="row.version_id"><button class="assign-file" :disabled="writing" :aria-pressed="file?.version_id === row.version_id" @click="selectFile(row)">
              <span class="assign-radio" aria-hidden="true" /><span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span>
              <span class="ws-file-copy"><strong><FileNameLabel :name="row.name || `文件 ${row.document_id}`" /></strong><small>版本 {{ row.version_id }} · 文件 ID {{ row.document_id }}</small></span>
              <span v-if="file?.version_id === row.version_id" class="ws-badge blue">已选择</span>
            </button></li>
          </ul>
          <p v-if="candidateLoaded && !candidates.length" class="muted ws-table-empty">没有可分配文件</p>
          <nav class="ws-table-footer" aria-label="文件候选分页"><span>每次分配一个文件版本 · 第 {{ candidateOffset / 30 + 1 }} 页</span><span class="assign-pager">
            <button class="quiet" :disabled="candidatePending || writing || !candidateOffset" @click="loadCandidates(candidateOffset - 30)">上一页文件</button>
            <button class="quiet" :disabled="candidatePending || writing || !candidateMore" @click="loadCandidates(candidateOffset + 30)">下一页文件</button></span></nav>
        </section>
        <section v-if="file" class="ws-table-panel assign-panel" aria-labelledby="assign-relations-heading">
          <div class="assign-panel-head"><h3 class="assign-file-title"><FileNameLabel :name="file.name" /> · 版本 {{ file.version_id }}</h3><button class="quiet" @click="emit('preview', file.version_id)">查看文件</button></div>
          <h4 id="assign-relations-heading" class="assign-subtitle">个人分配关系</h4>
          <LoadingPulse v-if="assignmentPending" label="正在读取关系…" /><p v-if="assignmentError" class="alert" role="alert">{{ assignmentError }}</p>
          <div v-if="assignments.length" class="ws-table-wrap"><table class="assign-table">
            <thead><tr><th scope="col" class="ws-nowrap">用户</th><th scope="col" class="ws-nowrap">状态</th><th scope="col" class="ws-nowrap">资料级别</th><th scope="col" class="ws-nowrap">期限</th><th scope="col" class="ws-col-actions">操作</th></tr></thead>
            <tbody><tr v-for="row in assignments" :key="row.id">
              <td><span class="assign-person"><span class="conversation-avatar" aria-hidden="true"><UiIcon name="user" /></span>{{ row.user_name }}</span></td>
              <td><span class="ws-badge" :class="row.active ? 'green' : 'amber'">{{ row.active ? '启用' : '已撤销' }}</span></td>
              <td>资料级别 {{ row.clearance }}</td>
              <td class="ws-nowrap">{{ row.expires_at || '无期限' }}</td>
              <td class="ws-row-actions"><span class="assign-actions"><button class="quiet" @click="edit(row)">修改 / 恢复此关系</button><button v-if="row.active" class="quiet danger" @click="prepare(row)">撤销此关系</button></span></td>
            </tr></tbody>
          </table></div>
          <p v-if="!assignmentPending && !assignmentError && !assignments.length" class="muted ws-table-empty">本页没有个人分配关系</p>
          <nav class="ws-table-footer" aria-label="个人分配关系分页"><span>第 {{ assignmentOffset / 30 + 1 }} 页</span><span class="assign-pager">
            <button class="quiet" :disabled="assignmentPending || !assignmentOffset" @click="loadAssignments(assignmentOffset - 30)">上一页关系</button>
            <button class="quiet" :disabled="assignmentPending || !assignmentMore" @click="loadAssignments(assignmentOffset + 30)">下一页关系</button></span></nav>
        </section>
        <p class="assign-note"><UiIcon name="shield" /><span>选择真实文件版本，再分配给用户或组。不会复制原件，也不授予转分享权。</span></p>
      </div>
      <aside class="assign-side" aria-label="分配设置">
        <template v-if="file">
          <h4 class="assign-panel-title">{{ editing ? '修改已有个人分配' : '新建分配' }}</h4>
          <p v-if="stale" class="alert" role="status">请重新选择文件并读取当前关系及目标，再确认操作。</p>
          <label class="assign-field">目标类型<select v-model="targetType" :disabled="writing" @change="switchTarget"><option value="user">用户</option><option value="group">组</option></select></label>
          <form class="assign-target-search" @submit.prevent="searchTargets"><label class="assign-field">搜索目标<span class="ws-search assign-search"><UiIcon name="search" /><input v-model="targetQuery" maxlength="200" :placeholder="targetType === 'user' ? '搜索账号或姓名' : '搜索组名称'"></span></label></form>
          <LoadingPulse v-if="targetPending" label="正在读取目标…" /><p v-if="targetError" class="alert" role="alert">{{ targetError }}</p>
          <ul v-if="targetType === 'user'" class="assign-targets"><li v-for="user in users" :key="user.id"><button class="assign-target" :disabled="!user.active || user.deleted" :aria-pressed="selectedUser?.id === user.id" @click="chooseUser(user)"><span class="conversation-avatar" aria-hidden="true">{{ (user.display_name || user.username).slice(0, 1).toUpperCase() }}</span><span class="assign-target-copy">{{ user.display_name || user.username }} · ID {{ user.id }} {{ !user.active || user.deleted ? '（不可用）' : '' }}</span></button></li></ul>
          <ul v-else class="assign-targets"><li v-for="group in groups" :key="group.id"><button class="assign-target" :disabled="!group.active" :aria-pressed="selectedGroup?.id === group.id" @click="chooseGroup(group)"><span class="conversation-avatar" aria-hidden="true"><UiIcon name="groups" /></span><span class="assign-target-copy">{{ group.name }} · ID {{ group.id }} {{ group.active ? '' : '（停用）' }}</span></button></li></ul>
          <nav class="assign-pager assign-target-pager" aria-label="目标分页"><button class="quiet" :disabled="targetPending || !targetOffset" @click="loadTargets(targetOffset - 30)">上一页目标</button><button class="quiet" :disabled="targetPending || !targetMore" @click="loadTargets(targetOffset + 30)">下一页目标</button></nav>
          <p v-if="selectedUser" class="assign-selected">目标用户：{{ selectedUser.name }} · ID {{ selectedUser.id }} {{ editing ? '（修改已有关系）' : '（新分配；若关系已存在，请从上方关系列表选择修改）' }}</p><p v-if="selectedGroup" class="assign-selected">目标组：{{ selectedGroup.name }}，影响该组全部当前获准成员。</p>
          <template v-if="targetType === 'user'"><label class="assign-field">资料级别<select v-model="clearance"><option value="" disabled>请选择</option><option v-for="level in [0,1,2,3]" :key="level" :value="String(level)">{{ level }}</option></select></label><label class="assign-field">到期时间（留空为无期限）<input v-model="expiry" type="datetime-local" step="0.001"></label><p v-if="editing?.expires_at" class="muted">原期限 {{ editing.expires_at }}；清空将改为无期限，请明确确认。</p></template>
          <label class="assign-field">操作原因<input v-model="reason" maxlength="500"></label>
          <div class="assign-summary"><span>选中材料</span><strong><FileNameLabel :name="file.name" /> · 版本 {{ file.version_id }}</strong></div>
          <p v-if="formError" class="alert" role="alert">{{ formError }}</p><button class="primary" @click="prepare()">核对并确认分配</button>
        </template>
        <template v-else><h4 class="assign-panel-title">分配设置</h4><p class="muted">先在左侧选择一个文件版本，再设置用户或组的分配范围。</p></template>
      </aside>
    </div>
    <dialog ref="dialog" class="ws-drawer" aria-labelledby="assign-confirm-heading" @cancel.prevent="close()" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click"><template v-if="confirmation">
      <header class="drawer-heading"><span class="eyebrow">文件分配</span><h3 id="assign-confirm-heading">{{ confirmation.target === 'revoke' ? '确认撤销个人分配' : '确认文件分配' }}</h3></header>
      <div class="drawer-content"><section class="drawer-card">
        <p class="drawer-file"><span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span><span><FileNameLabel :name="confirmation.file.name" /> · 版本 {{ confirmation.file.version_id }}</span></p>
        <p>目标：{{ confirmation.targetName }} · ID {{ confirmation.targetId }}</p><p v-if="confirmation.target === 'group'" class="muted">将作为项目组共享资产分配给该组，遵守原件与组治理。</p><p v-else class="muted">资料级别 {{ confirmation.clearance }} · 期限 {{ confirmation.expiresAt || '无期限' }}。{{ confirmation.target === 'revoke' ? '仅撤销此个人来源，原件及其他合法来源保留。' : '授予此版本的合法读取和问答能力，不授转分享。' }}</p><p>原因：{{ confirmation.reason }}</p>
        <p v-if="writeError" class="alert" role="alert">{{ writeError }}</p><button class="primary" :disabled="writing || stale" @click="submit">确认执行</button>
      </section></div>
    </template></dialog>
  </section>
</template>
<style scoped>
.assign-split { display: grid; grid-template-columns: minmax(0, 1fr) 310px; gap: 25px; align-items: start; }
.assign-table { min-width: 600px; }
.assign-main { display: grid; gap: 20px; min-width: 0; }
.assign-panel { padding: 22px 24px 16px; }
.assign-panel-title { margin: 0 0 18px; font-size: 15px; font-weight: 600; }
.assign-toolbar { margin-bottom: 14px; }
.assign-toolbar .ws-search, .assign-search { background: var(--surface2); }
.assign-files, .assign-targets { display: grid; gap: 0; margin: 0; padding: 0; list-style: none; }
.assign-files li + li { border-top: 1px solid var(--border); }
.conversation-shell .assign-file { display: flex; align-items: center; justify-content: flex-start; gap: 14px; width: 100%; min-height: 0; padding: 14px 8px; border: 0; border-radius: 8px;
  background: transparent; color: var(--text); text-align: left; transition: background-color .32s var(--ease); }
.conversation-shell .assign-file:hover:not(:disabled) { background: var(--surface2); }
.assign-file .ws-file-copy { flex: 1; }
.assign-file .ws-file-copy strong { font-size: 13px; }
.assign-radio { width: 15px; height: 15px; flex: none; border: 1px solid color-mix(in srgb, var(--muted) 60%, var(--border)); border-radius: 50%; transition: border-color .32s var(--ease), box-shadow .32s var(--ease); }
.assign-file[aria-pressed="true"] .assign-radio { border-color: var(--primary); box-shadow: inset 0 0 0 3px var(--surface), inset 0 0 0 8px var(--primary); }
.assign-pager { display: flex; flex-wrap: wrap; gap: 8px; }
.assign-panel-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.assign-file-title { margin: 0; min-width: 0; font-size: 15px; font-weight: 600; overflow-wrap: anywhere; }
.assign-subtitle { margin: 8px 0 4px; color: var(--muted); font-size: 12px; font-weight: 400; }
.assign-person { display: flex; align-items: center; gap: 10px; white-space: nowrap; }
.assign-person .conversation-avatar .ws-icon, .assign-target .conversation-avatar .ws-icon { width: 15px; height: 15px; }
.assign-actions { display: inline-flex; flex-wrap: wrap; justify-content: flex-end; gap: 4px; }
.assign-note { display: flex; align-items: flex-start; gap: 10px; margin: 0; padding: 14px 16px; border-radius: 8px; background: color-mix(in srgb, var(--primary-soft) 40%, var(--bg)); color: var(--muted); font-size: 11px; line-height: 1.8; }
.assign-note .ws-icon { width: 15px; height: 15px; margin-top: 2px; }
.assign-side { position: sticky; top: 0; display: grid; gap: 12px; padding: 20px 22px 22px; border-radius: 16px; background: var(--surface); border: 1px solid var(--border); box-shadow: var(--mra-shadow-card); }
.assign-side .assign-panel-title { margin-bottom: 2px; }
.assign-side > p { margin: 0; }
.assign-field { display: grid; gap: 6px; font-size: 11.5px; }
.assign-field > :is(select, input), .assign-search { width: 100%; }
.assign-target-search { margin: 0; }
.assign-targets { max-height: 184px; overflow-y: auto; gap: 2px; }
.conversation-shell .assign-target { display: flex; align-items: center; justify-content: flex-start; gap: 10px; width: 100%; min-height: 0; padding: 6px 8px; border: 0; border-radius: 8px;
  background: transparent; color: var(--text); text-align: left; transition: background-color .32s var(--ease), color .32s var(--ease); }
.conversation-shell .assign-target:hover:not(:disabled) { background: var(--surface2); }
.conversation-shell .assign-target[aria-pressed="true"] { background: var(--primary-soft); color: var(--primary); }
.assign-target .conversation-avatar { width: 26px; height: 26px; flex-basis: 26px; font-size: 11px; }
.assign-target-copy { min-width: 0; overflow-wrap: anywhere; font-size: 12.5px; }
.assign-target-pager { justify-content: space-between; }
.assign-selected { padding: 9px 12px; border-radius: 8px; background: var(--primary-soft); color: var(--primary); font-size: 11.5px; }
.assign-summary { display: flex; justify-content: space-between; gap: 12px; padding-top: 12px; border-top: 1px solid var(--border); color: var(--muted); font-size: 12px; }
.assign-summary strong { min-width: 0; color: var(--text); font-weight: 500; text-align: right; overflow-wrap: anywhere; }
.assign-side > .primary { width: 100%; }
@media (max-width: 1120px) { .assign-split { grid-template-columns: minmax(0, 1fr) 280px; } }
@media (max-width: 860px) { .assign-split { grid-template-columns: 1fr; } .assign-side { position: static; } }
/* Right-side drawer from the prototype: 600px, light backdrop, 480ms enter, no blur. */
.ws-drawer { position: fixed; inset: 0 0 0 auto; width: min(560px, 96vw); max-width: 96vw; height: 100dvh; max-height: 100dvh; margin: 0 0 0 auto; padding: 0; border: 0; border-left: 1px solid var(--border); border-radius: 0;
  overflow-y: auto; color: var(--text); background: var(--bg); box-shadow: -18px 0 60px rgba(15, 23, 42, 0.14); }
.ws-drawer[open] { animation: assign-drawer-in .32s var(--ease); }
.ws-drawer::backdrop { background: var(--workspace-backdrop, rgba(15, 23, 42, 0.28)); backdrop-filter: blur(5px); }
.drawer-heading { position: sticky; top: 0; z-index: 1; padding: 22px 28px; border-bottom: 1px solid var(--border); background: var(--mra-glass); backdrop-filter: blur(18px) saturate(1.4); -webkit-backdrop-filter: blur(18px) saturate(1.4); }
.drawer-heading .eyebrow { font-size: 11px; }
.drawer-heading h3 { margin: 4px 0 0; font-size: 21px; font-weight: 600; letter-spacing: -.015em; }
.drawer-content { display: grid; gap: 18px; padding: 24px 28px; }
.drawer-card { display: grid; gap: 12px; padding: 20px 24px; border: 1px solid var(--border); border-radius: 16px; background: var(--surface); box-shadow: var(--mra-shadow-card); }
.drawer-card p { margin: 0; overflow-wrap: anywhere; }
.drawer-card > .primary { justify-self: start; margin-top: 6px; }
.drawer-file { display: flex; align-items: center; gap: 12px; font-weight: 500; }
@keyframes assign-drawer-in { from { opacity: 0; translate: 20px 0; } to { opacity: 1; translate: 0 0; } }
</style>
