<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import GroupFileControls from '../documents/GroupFileControls.vue'
import FileNameLabel from '../documents/FileNameLabel.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { isGroupFile, isGroupMember, isGroupPage, type GroupFileRow, type GroupMember } from '../documents/groupWorkspaceTypes'
import { exact, integer, isManagedGroup, managementRequest, message, nullableDate, type ManagedGroup, type ManagementProps } from './managementHttp'
type Member = GroupMember & { active: boolean; clearance: number | null; expires_at: string | null; revision: number | null; implicit: boolean }
function isMember(value: unknown): value is Member {
  if (!exact(value, ['user_id', 'display_name', 'is_creator', 'active', 'clearance', 'expires_at', 'revision', 'implicit', 'allowed_actions'])) return false
  const { active, clearance, expires_at, revision, implicit, ...member } = value
  return isGroupMember(member) && typeof active === 'boolean' && typeof implicit === 'boolean'
    && (clearance === null || integer(clearance, 0) && clearance <= 3) && nullableDate(expires_at)
    && (revision === null || integer(revision)) && (member.allowed_actions.length === 0 || active && !implicit)
}
const props = defineProps<ManagementProps>()
const emit = defineEmits<{ 'identity-expired': []; preview: [versionId: number] }>()
const groups = ref<ManagedGroup[]>([]), query = ref(''), pending = ref(false), error = ref(''), loaded = ref(false), offset = ref(0), more = ref(false)
const detail = ref<ManagedGroup | null>(null), dialog = ref<HTMLDialogElement | null>(null), opened = ref(false), detailError = ref(''), detailPending = ref(false)
const members = ref<Member[]>([]), memberOffset = ref(0), memberMore = ref(false), memberPending = ref(false), memberError = ref('')
const files = ref<GroupFileRow[]>([]), fileOffset = ref(0), fileMore = ref(false), filePending = ref(false), fileError = ref('')
const checked = ref<number[]>([]), confirmation = ref<GroupFileRow[]>([]), removing = ref(false), outcomes = ref<Record<number, string>>({}), stale = ref(false)
const groupAction = ref<ManagedGroup | null>(null), groupReason = ref(''), groupWriting = ref(false), groupWriteError = ref(''), groupStale = ref(false)
const notice = ref('')
let alive = true, ownerEpoch = 0, listEpoch = 0, drawerEpoch = 0, fileEpoch = 0, memberEpoch = 0, selectedId: number | null = null, appliedQuery = ''
const expired = () => emit('identity-expired'), backdrop = dialogBackdrop(close)
function drawerCurrent() { const epoch = drawerEpoch; return () => alive && opened.value && epoch === drawerEpoch }
function close(notify = true) {
  if (notify && (removing.value || groupWriting.value)) notice.value = '组管理操作的提交结果待确认，请等待请求收束后重新打开本组以读取最新状态；不会自动重试。'
  drawerEpoch++; opened.value = false; dialog.value?.close(); confirmation.value = []; groupAction.value = null
}
async function load(next = 0) {
  if (removing.value || groupWriting.value) return
  const epoch = ++listEpoch, current = () => alive && epoch === listEpoch
  pending.value = true; loaded.value = false; error.value = ''; groups.value = []
  try {
    const parameters = new URLSearchParams({ q: appliedQuery, limit: '30', offset: String(next) })
    const data = await managementRequest(`/api/management/groups/?${parameters}`, current, expired)
    if (!isGroupPage(data, 30, next, isManagedGroup)) throw new Error('组目录回执无效')
    groups.value = data.results; offset.value = next; more.value = data.has_next; loaded.value = true
  } catch (failure) { if (current()) error.value = `${message(failure)}；请返回上级后重新进入全部组管理以读取最新状态。` }
  finally { if (current()) pending.value = false }
}
function search() { if (removing.value || groupWriting.value) return; close(); appliedQuery = query.value.trim(); void load() }
async function openGroup(id: number) {
  if (removing.value || groupWriting.value) return
  close(); selectedId = id; opened.value = true; detail.value = null; detailError.value = ''; detailPending.value = true
  members.value = []; files.value = []; memberError.value = ''; fileError.value = ''; memberPending.value = false; filePending.value = false
  checked.value = []; outcomes.value = {}; stale.value = false; groupStale.value = false; groupWriteError.value = ''
  const current = drawerCurrent(); await nextTick(); if (!current()) return; dialog.value?.showModal()
  try {
    const data = await managementRequest(`/api/management/groups/${id}/`, current, expired)
    if (!isManagedGroup(data) || data.id !== id) throw new Error('组详情回执无效')
    detail.value = data; void loadMembers(); void loadFiles()
  } catch (failure) { if (current()) detailError.value = message(failure) }
  finally { if (current()) detailPending.value = false }
}
async function loadMembers(next = 0) {
  if (!detail.value || removing.value || groupWriting.value) return
  const valid = drawerCurrent(), epoch = ++memberEpoch, current = () => valid() && epoch === memberEpoch
  memberPending.value = true; memberError.value = ''; members.value = []; memberOffset.value = next; memberMore.value = false
  try {
    const data = await managementRequest(`/api/management/groups/${detail.value.id}/memberships/?limit=30&offset=${next}`, current, expired)
    if (!isGroupPage(data, 30, next, isMember)) throw new Error('成员列表格式异常，暂时无法显示。')
    members.value = data.results; memberMore.value = data.has_next
  } catch (failure) { if (current()) memberError.value = message(failure) }
  finally { if (current()) memberPending.value = false }
}
async function loadFiles(next = 0) {
  if (!detail.value || removing.value || groupWriting.value) return
  const valid = drawerCurrent(), epoch = ++fileEpoch, current = () => valid() && epoch === fileEpoch
  filePending.value = true; fileError.value = ''; files.value = []; checked.value = []; confirmation.value = []
  try {
    const data = await managementRequest(`/api/groups/${detail.value.id}/files/?view=manage&limit=30&offset=${next}`, current, expired)
    if (!isGroupPage(data, 30, next, (value): value is GroupFileRow => isGroupFile(value, false))) throw new Error('组文件回执无效')
    files.value = data.results; fileOffset.value = next; fileMore.value = data.has_next; stale.value = false
  } catch (failure) { if (current()) fileError.value = `${message(failure)}；请关闭后重新打开本组以读取最新状态。` }
  finally { if (current()) filePending.value = false }
}
function prepareRemoval() {
  if (removing.value || groupWriting.value || stale.value) return
  confirmation.value = files.value.filter(row => checked.value.includes(row.id) && row.allowed_actions.includes('remove')).map(row => ({ ...row }))
}
async function remove() {
  if (removing.value || groupWriting.value || stale.value || !confirmation.value.length || !detail.value) return
  const current = drawerCurrent(), id = detail.value.id, rows = [...confirmation.value], ownerGeneration = ownerEpoch
  removing.value = true; confirmation.value = []
  try {
    const headers = await props.getCsrf(current); if (!current()) return
    for (const row of rows) {
      try {
        await managementRequest(`/api/groups/${id}/files/${row.id}/`, current, expired, { method: 'DELETE', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ expected_revision: row.revision }) }, [204])
        outcomes.value[row.id] = `${row.name}：已移出本组`; files.value = files.value.filter(item => item.id !== row.id)
      } catch (failure) {
        if (!current()) return
        outcomes.value[row.id] = `${row.name}：${message(failure)}`
        if (failure instanceof Error && ['ManagementHTTP401', 'ManagementHTTP403'].includes(failure.name)) break
      }
    }
  } catch (failure) { if (current()) fileError.value = message(failure) }
  finally { if (current()) { stale.value = true; groupStale.value = true; checked.value = [] }; if (alive && ownerGeneration === ownerEpoch) removing.value = false }
}
function preview(file: GroupFileRow) { if (removing.value || groupWriting.value) return; close(); emit('preview', file.version_id) }
function prepareGroup() {
  if (!detail.value || detail.value.is_system || groupWriting.value || removing.value || groupStale.value) return
  groupAction.value = { ...detail.value }; groupReason.value = ''; groupWriteError.value = ''
}
async function submitGroup() {
  const action = groupAction.value, valid = drawerCurrent(), ownerGeneration = ownerEpoch
  if (!action || groupWriting.value || groupStale.value || !groupReason.value.trim()) return
  const current = () => valid() && groupAction.value === action
  groupWriting.value = true
  try {
    const headers = await props.getCsrf(current); if (!current()) return
    const data = await managementRequest(`/api/management/groups/${action.id}/`, current, expired, {
      method: 'PATCH', headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ active: !action.active, expected_revision: action.revision, reason: groupReason.value.trim() }),
    })
    if (!isManagedGroup(data) || data.id !== action.id || data.revision !== action.revision + 1
      || data.name !== action.name || data.is_system !== action.is_system || data.sharing_clearance !== action.sharing_clearance
      || data.active !== !action.active || data.creator_id !== action.creator_id) throw new Error('组管理回执未确认')
    groupWriting.value = false; void load(offset.value); void openGroup(action.id)
  } catch (failure) { if (current()) { groupStale.value = true; groupWriteError.value = `${message(failure)}；请关闭后重新打开本组以读取最新状态。` } }
  finally { if (alive && ownerGeneration === ownerEpoch) groupWriting.value = false }
}
watch(() => props.ownerId, () => {
  ownerEpoch++; listEpoch++; close(false); removing.value = false; groupWriting.value = false; notice.value = ''; query.value = ''; selectedId = null
  detail.value = null; members.value = []; files.value = []; search()
}, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; ownerEpoch++; listEpoch++; close(false) })
</script>
<template>
  <section class="management-page" aria-label="全部组管理">
    <p v-if="error" class="alert" role="alert">{{ error }}</p><p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <section class="ws-table-panel">
      <h2 class="admin-groups-title">全部组</h2>
      <div v-if="pending && !groups.length" class="ws-skeleton-table" role="status" aria-label="正在读取组目录">
        <div v-for="n in 4" :key="n" class="ws-skeleton-tr"><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span></div>
      </div>
      <div v-if="groups.length" class="ws-table-wrap"><table class="admin-groups-table">
        <thead><tr><th scope="col" class="admin-group-name-col">组名称</th><th scope="col" class="ws-nowrap">类型</th><th scope="col" class="ws-nowrap">创建者</th><th scope="col" class="ws-nowrap">状态</th><th scope="col" class="ws-col-actions">操作</th></tr></thead>
        <tbody><tr v-for="group in groups" :key="group.id">
          <td class="admin-group-name-col"><div class="admin-group-cell"><span class="conversation-avatar" aria-hidden="true"><UiIcon name="groups" /></span><span class="admin-group-copy"><button type="button" class="admin-group-name" :title="group.name || `组 ${group.id}`" :disabled="removing || groupWriting" @click="openGroup(group.id)">{{ group.name || `组 ${group.id}` }}</button><small class="ws-nowrap">组 ID {{ group.id }}</small></span></div></td>
          <td class="ws-nowrap"><span class="ws-badge" :class="group.is_system ? '' : 'blue'">{{ group.is_system ? '默认组' : '共享组' }}</span></td>
          <td class="ws-nowrap">{{ group.creator_name ?? '系统' }}</td>
          <td class="ws-nowrap"><span class="ws-badge" :class="group.active ? 'green' : 'amber'">{{ group.active ? '启用' : '停用' }}</span></td>
          <td class="ws-col-actions"><button type="button" class="quiet" :disabled="removing || groupWriting" @click="openGroup(group.id)">管理组</button></td>
        </tr></tbody>
      </table></div>
      <p v-if="loaded && !groups.length" class="muted ws-table-empty">没有符合条件的组</p>
      <nav class="ws-table-footer" aria-label="组目录分页"><span>第 {{ offset / 30 + 1 }} 页</span><span class="admin-groups-pager">
        <button class="quiet" :disabled="pending || removing || groupWriting || !offset" @click="load(offset - 30)">上一页</button>
        <button class="quiet" :disabled="pending || removing || groupWriting || !more" @click="load(offset + 30)">下一页</button></span></nav>
    </section>
    <p class="admin-groups-note"><UiIcon name="shield" /><span>此处以管理员身份管理，不代表已加入该组。</span></p>
    <dialog ref="dialog" class="ws-drawer wide group-admin-drawer" aria-labelledby="group-admin-heading" @cancel.prevent="close()" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
      <header class="drawer-heading"><span class="eyebrow">全部组管理</span><h3 id="group-admin-heading">{{ detail ? `${detail.name} · 管理组` : '组详情' }}</h3></header>
      <div class="drawer-content">
        <LoadingPulse v-if="detailPending" label="正在读取组详情…" /><p v-if="detailError" class="alert drawer-retry" role="alert">{{ detailError }}<button class="quiet" @click="selectedId !== null && openGroup(selectedId)">重新读取</button></p>
        <div v-if="detail" class="drawer-split">
          <div class="drawer-main">
            <section class="drawer-card" aria-labelledby="group-admin-members">
              <h4 id="group-admin-members">成员</h4>
              <LoadingPulse v-if="memberPending" label="正在读取成员…" /><p v-if="memberError" class="alert drawer-retry" role="alert">{{ memberError }}<button type="button" class="quiet" :disabled="removing || groupWriting" @click="loadMembers(memberOffset)">重试读取成员</button></p>
              <div v-if="members.length" class="ws-table-wrap admin-members-wrap"><table>
                <thead><tr><th scope="col">成员</th><th scope="col">组内身份</th><th scope="col">成员状态</th><th scope="col">到期</th></tr></thead>
                <tbody><tr v-for="member in members" :key="member.user_id">
                  <td><span class="admin-group-cell"><span class="conversation-avatar" aria-hidden="true">{{ member.display_name.slice(0, 1).toUpperCase() }}</span><span class="ws-file-copy"><strong :title="member.display_name">{{ member.display_name }}</strong><small>ID {{ member.user_id }}</small></span></span></td>
                  <td><span v-if="member.is_creator" class="ws-badge">创建者</span><span v-else-if="member.implicit" class="ws-badge blue">默认成员</span><template v-else>成员</template></td>
                  <td><span class="ws-badge" :class="member.active ? 'green' : 'amber'">{{ member.active ? '成员启用' : '成员停用' }}</span></td>
                  <td class="ws-nowrap">{{ member.expires_at ? `到期 ${member.expires_at}` : '—' }}</td>
                </tr></tbody>
              </table></div>
              <p v-if="!memberPending && !memberError && !members.length" class="muted ws-table-empty">当前没有成员记录</p>
              <nav class="ws-table-footer" aria-label="成员分页"><span>第 {{ memberOffset / 30 + 1 }} 页</span><span class="admin-groups-pager">
                <button class="quiet" :disabled="memberPending || !memberOffset" @click="loadMembers(memberOffset - 30)">上一页成员</button>
                <button class="quiet" :disabled="memberPending || !memberMore" @click="loadMembers(memberOffset + 30)">下一页成员</button></span></nav>
            </section>
            <section class="drawer-card" aria-labelledby="group-admin-files">
              <h4 id="group-admin-files">组文件</h4>
              <LoadingPulse v-if="filePending" label="正在读取文件…" /><p v-if="fileError" class="alert" role="alert">{{ fileError }}</p>
              <div v-if="files.length" class="ws-table-wrap admin-files-wrap"><table class="admin-group-files">
                <colgroup><col class="selection-col"><col><col class="source-col"><col class="controls-col"></colgroup>
                <thead><tr><th scope="col"><span class="ws-sr-only">选择</span></th><th scope="col">文件</th><th scope="col">来源</th><th scope="col">操作</th></tr></thead>
                <tbody><tr v-for="file in files" :key="file.id">
                  <td class="admin-group-check"><input v-if="file.allowed_actions.includes('remove')" v-model="checked" :value="file.id" type="checkbox" :aria-label="`选择${file.name}`" :disabled="removing || stale"></td>
                  <td><span class="ws-file-cell"><span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span><span class="ws-file-copy"><button class="admin-group-name" :disabled="removing" @click="preview(file)"><FileNameLabel :name="file.name || `文件 ${file.document_id}`" /></button><small>版本 {{ file.version_id }}</small></span></span></td>
                  <td class="file-source" :title="file.shared_by">{{ file.shared_by || '—' }}</td>
                  <td><GroupFileControls :key="`${file.id}:${file.revision}:${file.administrative_control_revision}`" :owner-id="ownerId" :group-id="detail.id" :file="file" :disabled="removing || stale || groupWriting" :get-csrf="getCsrf" @identity-expired="expired" @changed="loadFiles(fileOffset)" /></td>
                </tr></tbody>
              </table></div>
              <p v-if="!filePending && !fileError && !files.length" class="muted ws-table-empty">当前页没有文件</p>
              <div class="admin-group-remove"><button class="danger" :disabled="removing || stale || !checked.length" @click="prepareRemoval">移出所选文件</button><span class="muted">只解除本组关系，原件和其他组保留。</span></div>
              <div v-if="confirmation.length" class="admin-group-confirm"><p>确认从“{{ detail.name }}”移出 {{ confirmation.length }} 项？仅移出本组，原件、上传者本人和其他组保留。</p><ul><li v-for="file in confirmation" :key="file.id"><FileNameLabel :name="file.name" /></li></ul><button class="danger" :disabled="removing" @click="remove">确认移出本组</button></div>
              <p v-for="(result, id) in outcomes" :key="id" class="muted" role="status">{{ result }}</p><p v-if="stale" class="alert">请关闭后重新打开本组以读取最新状态；不会自动重试。</p>
              <nav class="ws-table-footer" aria-label="组文件分页"><span>第 {{ fileOffset / 30 + 1 }} 页</span><span class="admin-groups-pager">
                <button class="quiet" :disabled="filePending || removing || !fileOffset" @click="loadFiles(fileOffset - 30)">上一页文件</button>
                <button class="quiet" :disabled="filePending || removing || !fileMore" @click="loadFiles(fileOffset + 30)">下一页文件</button></span></nav>
            </section>
          </div>
          <aside class="drawer-card drawer-side" aria-labelledby="group-admin-actions">
            <h4 id="group-admin-actions">组操作</h4>
            <dl class="admin-group-facts">
              <div><dt>组 ID</dt><dd><code>{{ detail.id }}</code></dd></div>
              <div><dt>创建者</dt><dd>{{ detail.creator_name ?? '系统' }}</dd></div>
              <div><dt>组类型</dt><dd>{{ detail.is_system ? '默认组' : '共享组' }}</dd></div>
              <div><dt>组状态</dt><dd><span class="ws-badge" :class="detail.active ? 'green' : 'amber'">{{ detail.active ? '启用' : '停用' }}</span></dd></div>
            </dl>
            <button v-if="!detail.is_system" :class="{ danger: detail.active }" :disabled="groupWriting || removing || groupStale" @click="prepareGroup()">{{ detail.active ? '停用本组' : '启用本组' }}</button>
            <div v-if="groupAction" class="admin-group-confirm"><h4>{{ groupAction.active ? '确认停用组' : '确认启用组' }}</h4><p>{{ groupAction.name }}</p><p class="muted">组状态影响全部成员通过本组访问资料；原件和其他合法来源保留。</p><label>原因<input v-model="groupReason" maxlength="500" :disabled="groupWriting"></label><p v-if="groupWriteError" class="alert" role="alert">{{ groupWriteError }}</p><button class="primary" :disabled="groupWriting || groupStale || !groupReason.trim()" @click="submitGroup">确认组操作</button></div>
          </aside>
        </div>
      </div>
    </dialog>
  </section>
</template>
<style scoped>
.admin-groups-title { margin: 4px 0 8px; }
.admin-groups-pager { display: flex; gap: 8px; }
.admin-groups-table { min-width: 680px; }
.admin-group-name-col { min-width: 240px; max-width: 420px; }
.admin-group-cell { display: flex; align-items: center; gap: 12px; min-width: 0; }
.admin-group-cell .conversation-avatar { flex: 0 0 36px; }
.admin-group-cell .conversation-avatar .ws-icon { width: 16px; height: 16px; }
.admin-group-copy { display: grid; gap: 2px; min-width: 0; flex: 1 1 auto; }
.admin-group-copy small { color: var(--muted); font-size: 11.5px; white-space: nowrap; }
.conversation-shell .admin-group-name {
  display: block; width: fit-content; max-width: 100%; min-height: 0; padding: 0; border: 0; background: none;
  color: var(--text); font-size: 13.5px; font-weight: 600; text-align: left;
  white-space: nowrap; word-break: keep-all; overflow: hidden; text-overflow: ellipsis;
}
.conversation-shell .admin-group-name:hover:not(:disabled) { background: none; color: var(--primary); }
.admin-groups-note { display: flex; align-items: flex-start; gap: 10px; margin: 20px 0 0; padding: 14px 16px; border-radius: 12px; border: 1px solid var(--border); background: color-mix(in srgb, var(--primary-soft) 45%, var(--surface)); color: var(--muted); font-size: 12px; line-height: 1.7; }
.admin-groups-note .ws-icon { width: 15px; height: 15px; margin-top: 2px; flex: none; }
/* Floating rounded glass drawer on desktop */
.ws-drawer {
  position: fixed; inset: 12px 12px 12px auto; width: min(600px, calc(96vw - 24px)); max-width: calc(96vw - 24px);
  height: calc(100dvh - 24px); max-height: calc(100dvh - 24px); margin: 0; padding: 0;
  border: 1px solid var(--mra-glass-border, var(--border)); border-radius: 22px;
  overflow-y: auto; color: var(--text); background: var(--mra-glass-strong);
  backdrop-filter: blur(26px) saturate(1.45); -webkit-backdrop-filter: blur(26px) saturate(1.45);
  box-shadow: var(--mra-shadow-dialog);
}
.ws-drawer.wide { width: min(1060px, calc(94vw - 24px)); max-width: calc(94vw - 24px); }
@media (max-width: 720px) { .ws-drawer, .ws-drawer.wide { inset: 0 0 0 auto; width: 100vw; max-width: 100vw; height: 100dvh; max-height: 100dvh; border-radius: 0; border-right: 0; } }
.ws-drawer[open] { animation: groups-drawer-in .32s var(--ease); }
.ws-drawer::backdrop { background: var(--workspace-backdrop, rgba(15, 23, 42, 0.28)); backdrop-filter: blur(5px); }
.drawer-heading { position: sticky; top: 0; z-index: 1; padding: 22px 28px; border-bottom: 1px solid var(--border); background: var(--mra-glass); backdrop-filter: blur(18px) saturate(1.4); -webkit-backdrop-filter: blur(18px) saturate(1.4); }
.drawer-heading .eyebrow { font-size: 11px; }
.drawer-heading h3 { margin: 4px 0 0; font-size: 21px; font-weight: 600; letter-spacing: -.015em; overflow-wrap: anywhere; }
.drawer-content { display: grid; grid-template-columns: minmax(0, 1fr); gap: 18px; padding: 24px 28px; }
.drawer-content > p { margin: 0; }
.drawer-retry { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.drawer-split { display: grid; grid-template-columns: minmax(0, 1fr) 280px; gap: 20px; align-items: start; }
.drawer-main { display: grid; grid-template-columns: minmax(0, 1fr); gap: 18px; min-width: 0; }
.drawer-card { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; min-width: 0; padding: 20px 24px; border: 1px solid var(--border); border-radius: 16px; background: var(--surface); box-shadow: var(--mra-shadow-card); }
.drawer-card > h4 { margin: 0; font-size: 15px; font-weight: 600; }
.drawer-card p { margin: 0; overflow-wrap: anywhere; }
.drawer-side { position: sticky; top: 98px; gap: 16px; }
.admin-group-facts { display: grid; gap: 14px; margin: 0; padding-bottom: 18px; border-bottom: 1px solid var(--border); }
.admin-group-facts > div { display: flex; align-items: center; justify-content: space-between; gap: 12px; font-size: 12px; }
.admin-group-facts dt { color: var(--muted); }
.admin-group-facts dd { margin: 0; text-align: right; }
.admin-group-facts code { padding: 6px 10px; border-radius: 7px; background: var(--surface2); font-size: 11px; }
.drawer-side > button { justify-self: start; }
.admin-files-wrap, .admin-members-wrap { container-type: inline-size; }
.admin-members-wrap .ws-file-copy { grid-template-columns: minmax(0, 1fr); }
.admin-members-wrap strong { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.admin-group-files { table-layout: fixed; width: 100%; }
.admin-group-files .selection-col { width: 40px; }
.admin-group-files .source-col { width: 90px; }
.admin-group-files .controls-col { width: 176px; }
.admin-group-files :is(th, td) { padding-inline: 8px; }
.admin-group-files .file-source { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.admin-group-files .ws-file-copy { grid-template-columns: minmax(0, 1fr); }
.admin-group-files .ws-file-copy :deep(.file-name-end) { flex: 0 0 auto; white-space: pre; overflow: hidden; text-overflow: ellipsis; }
.admin-group-files .ws-file-copy :deep(.file-name-start + .file-name-end) { max-width: 70%; }
.admin-group-files :deep(.group-file-controls) { grid-template-columns: minmax(0, 1fr); justify-items: start; }
.admin-group-files :deep(.group-file-buttons) { flex-direction: column; gap: 2px; align-items: start; }
.admin-group-files :deep(.group-file-confirm input) { min-width: 0; width: 100%; }
@container (max-width: 570px) {
  .admin-members-wrap table, .admin-members-wrap tbody { display: block; }
  .admin-members-wrap thead { position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }
  .admin-members-wrap tr { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; align-items: center; gap: 8px; padding-block: 12px; border-bottom: 1px solid var(--border); }
  .admin-members-wrap tr td { padding: 0; border: none; min-width: 0; }
  .admin-members-wrap tr td:last-child { grid-column: 1 / -1; color: var(--muted); white-space: normal; overflow-wrap: anywhere; }
  .admin-members-wrap .admin-group-cell { gap: 6px; }
  .admin-group-files, .admin-group-files tbody { display: block; }
  .admin-group-files thead { position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }
  .admin-group-files tr { display: grid; grid-template-columns: 30px minmax(0, 1fr); gap: 6px; align-items: center; padding-block: 12px; border-bottom: 1px solid var(--border); }
  .admin-group-files tr td { padding: 0; border: none; min-width: 0; }
  .admin-group-files .file-source { grid-column: 2; font-size: 12px; color: var(--muted); }
  .admin-group-files .file-source::before { content: '来源  '; }
  .admin-group-files tr td:last-child { grid-column: 1 / -1; }
  .admin-group-files :deep(.group-file-buttons) { flex-flow: row wrap; }
  .admin-group-files .ws-file-icon { display: none; }
}
.admin-group-remove { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
.admin-group-confirm { display: grid; gap: 10px; padding: 14px 16px; border-radius: 9px; background: var(--surface2); }
.admin-group-confirm h4 { margin: 0; }
.admin-group-confirm ul { margin: 0; padding-left: 18px; font-size: 12px; }
.admin-group-confirm label { display: grid; gap: 6px; }
.admin-group-confirm > button { justify-self: start; }
@media (max-width: 960px) { .drawer-split { grid-template-columns: minmax(0, 1fr); } .drawer-side { position: static; } }
@media (max-width: 540px) { .drawer-content, .drawer-card { padding: 14px; } }
@keyframes groups-drawer-in { from { opacity: 0; translate: 20px 0; } to { opacity: 1; translate: 0 0; } }
</style>
