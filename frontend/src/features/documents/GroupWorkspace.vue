<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { useAutoSearch } from '../../autoSearch'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop, makeClosingOverlayInert } from '../../dialogBackdrop'
import { isWorkspaceGroupCandidate, isWorkspaceGroupCandidatePage } from '../conversation/projectScopes'
import type { WorkspaceGroupCandidate } from '../conversation/projectScopes'
import { isGroupFile, isGroupMember, isGroupPage, isMemberRemovalPage, isMemberRemovalResult } from './groupWorkspaceTypes'
import type { GroupFileRow, GroupMember, MemberRemovalFile, MemberRemovalPage } from './groupWorkspaceTypes'
import GroupFileShare from './GroupFileShare.vue'
import GroupMembershipActions from './GroupMembershipActions.vue'
import GroupCreationRequest from './GroupCreationRequest.vue'
import GroupFileControls from './GroupFileControls.vue'
import FileNameLabel from './FileNameLabel.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { cardTilt as vCardTilt } from '../../ui/motionDirectives'
import { splitGraphemes } from './graphemes'
import type { ActiveUploadSummary } from '../uploads/uploadProgress'

function monogram(name: string) { return (splitGraphemes(name.trim())?.[0] || name.trim().slice(0, 1) || '组').toUpperCase() }
function sharedDate(value: string) {
  const moment = new Date(value)
  return Number.isNaN(moment.getTime()) ? '' : `${moment.getFullYear()} 年 ${moment.getMonth() + 1} 月 ${moment.getDate()} 日`
}

const props = defineProps<{ ownerId: number; getCsrf: (current?: () => boolean) => Promise<Record<string, string>>; pendingUploads?: ActiveUploadSummary[] }>()
const emit = defineEmits<{ preview: [versionId: number]; 'identity-expired': []; 'close-preview': []; upload: [group: WorkspaceGroupCandidate, trigger: HTMLElement | null]; 'open-upload-queue': [trigger: HTMLElement | null] }>()
const groupPendingUploads = computed(() => detail.value ? (props.pendingUploads || []).filter(item => item.groupId === detail.value!.id) : [])
const membershipActions = ref<InstanceType<typeof GroupMembershipActions> | null>(null)
const groupCreation = ref<InstanceType<typeof GroupCreationRequest> | null>(null)
const query = ref(''), groups = ref<WorkspaceGroupCandidate[]>([]), directoryError = ref(''), directoryPending = ref(false), directoryLoaded = ref(false)
const nextOffset = ref<number | null>(null)
const opened = ref(false), dialog = ref<HTMLDialogElement | null>(null), selectedId = ref<number | null>(null), detail = ref<WorkspaceGroupCandidate | null>(null)
const detailPending = ref(false), detailError = ref(''), manage = ref(false), sharing = ref(false)
const segment = ref<'files' | 'members'>('files')
const currentCounts = computed(() => groups.value.find(group => group.id === detail.value?.id) ?? detail.value)
const members = ref<GroupMember[]>([]), memberOffset = ref(0), memberMore = ref(false), memberPending = ref(false), memberError = ref(''), memberLoaded = ref(false)
const files = ref<GroupFileRow[]>([]), fileOffset = ref(0), fileMore = ref(false), filePending = ref(false), fileError = ref(''), fileLoaded = ref(false)
const checked = ref<number[]>([]), confirmation = ref<GroupFileRow[]>([]), removing = ref(false), outcomes = ref<Record<number, string>>({}), needsRefresh = ref(false)
const removalAction = ref<HTMLButtonElement | null>(null)
const memberRemovalDialog = ref<HTMLDialogElement | null>(null), removalMember = ref<GroupMember | null>(null), removalPage = ref<MemberRemovalPage | null>(null)
const removalFiles = ref<MemberRemovalFile[]>([]), removalChecked = ref<number[]>([]), removalPending = ref(false), removalSaving = ref(false), removalStale = ref(false), removalError = ref(''), memberNotice = ref('')
let removalEpoch = 0
let alive = true, directoryEpoch = 0, drawerEpoch = 0, savedScroll = 0, appliedQuery = '', previewing = false
const backdrop = dialogBackdrop(closeDrawer)
const memberRemovalBackdrop = dialogBackdrop(closeMemberRemoval)
function currentDrawer() {
  const epoch = drawerEpoch, owner = props.ownerId, id = selectedId.value
  return () => alive && opened.value && epoch === drawerEpoch && owner === props.ownerId && id === selectedId.value
}
function closeDrawer() {
  closeMemberRemoval()
  if (opened.value) savedScroll = dialog.value?.scrollTop ?? 0
  drawerEpoch++; opened.value = false; dialog.value?.close()
  detailPending.value = false; memberPending.value = false; filePending.value = false; removing.value = false; confirmation.value = []
}
function closeMemberRemoval() {
  removalEpoch++; memberRemovalDialog.value?.close(); removalMember.value = null; removalPage.value = null
  removalFiles.value = []; removalChecked.value = []; removalPending.value = false; removalSaving.value = false; removalStale.value = false; removalError.value = ''
}
async function openMemberRemoval(member: GroupMember) {
  if (removing.value || !member.allowed_actions.includes('remove_member') || member.user_id === props.ownerId || member.is_creator) return
  closeMemberRemoval(); removalMember.value = member; memberNotice.value = ''
  const epoch = removalEpoch, valid = currentDrawer()
  await nextTick()
  if (!valid() || epoch !== removalEpoch) return
  memberRemovalDialog.value?.showModal()
  await loadMemberRemoval()
}
async function loadMemberRemoval(more = false) {
  if (!detail.value || !removalMember.value || removalPending.value || removalSaving.value || more && !removalPage.value?.has_next) return
  const valid = currentDrawer(), epoch = removalEpoch, groupId = detail.value.id, userId = removalMember.value.user_id
  const current = () => valid() && epoch === removalEpoch && removalMember.value?.user_id === userId
  const offset = more && removalPage.value ? removalPage.value.offset + 100 : 0, previous = removalPage.value
  if (!more) { removalFiles.value = []; removalChecked.value = []; removalPage.value = null }
  removalPending.value = true; removalError.value = ''; removalStale.value = false
  try {
    const response = await fetch(`/api/groups/${groupId}/memberships/${userId}/removal/?limit=100&offset=${offset}`, { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(12_000) })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status === 403) { removalStale.value = true; throw new Error() }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isMemberRemovalPage(data, groupId, userId, offset) || more && (!previous || data.group_revision !== previous.group_revision || data.member.revision !== previous.member.revision || data.total !== previous.total
      || data.results.length > 0 && data.results[0]!.id <= (removalFiles.value.at(-1)?.id ?? 0))) { removalStale.value = true; throw new Error() }
    removalPage.value = data; removalFiles.value = more ? [...removalFiles.value, ...data.results] : data.results
  } catch { if (current()) { removalError.value = '成员文件读取失败或已变化，请重新读取后确认。'; removalStale.value = true } }
  finally { if (current()) removalPending.value = false }
}
async function removeMember() {
  const plan = removalPage.value, member = removalMember.value
  if (!plan || !member || !member.allowed_actions.includes('remove_member') || removalPending.value || removalSaving.value || removalStale.value || removalChecked.value.length > 100) return
  const valid = currentDrawer(), epoch = removalEpoch, current = () => valid() && epoch === removalEpoch
  const rows = removalFiles.value.filter(row => removalChecked.value.includes(row.id))
  if (rows.length !== removalChecked.value.length) return
  removalSaving.value = true; removalError.value = ''
  try {
    const headers = await props.getCsrf(current)
    if (!current()) return
    const response = await fetch(`/api/groups/${plan.group_id}/memberships/${member.user_id}/removal/`, { method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ expected_group_revision: plan.group_revision, expected_membership_revision: plan.member.revision, files: rows.map(row => ({ id: row.id, expected_revision: row.revision })) }) })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status === 409) { removalError.value = '成员或文件已变化，请重新读取后确认。'; removalStale.value = true; return }
    if (response.status !== 200 || !isMemberRemovalResult(await response.json(), plan.group_id, member.user_id, rows)) throw new Error()
    if (!current()) return
    closeMemberRemoval(); memberNotice.value = `已移除成员，同时移出本组 ${rows.length} 份文件；其余文件保留。`
    refreshGroups(); void loadMembers(); void loadFiles(fileOffset.value)
  } catch { if (current()) { removalError.value = '移除结果未确认，请重新读取后检查，勿重复提交。'; removalStale.value = true } }
  finally { if (current()) removalSaving.value = false }
}
async function loadGroups(more = false) {
  if (directoryPending.value || !props.ownerId || more && nextOffset.value === null) return
  const epoch = directoryEpoch, owner = props.ownerId, offset = more ? nextOffset.value! : 0
  const current = () => alive && epoch === directoryEpoch && owner === props.ownerId
  directoryPending.value = true; directoryError.value = ''
  try {
    const parameters = new URLSearchParams({ q: appliedQuery, limit: '30', offset: String(offset) })
    const response = await fetch(`/api/groups/?${parameters}`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isWorkspaceGroupCandidatePage(data) || data.limit !== 30 || data.offset !== offset
      || more && data.results.length > 0 && data.results[0]!.id <= (groups.value[groups.value.length - 1]?.id ?? 0)) throw new Error()
    groups.value = more ? [...groups.value, ...data.results] : data.results
    nextOffset.value = data.has_next ? offset + 30 : null; directoryLoaded.value = true
  } catch { if (current()) directoryError.value = '组加载失败，请重试' }
  finally { if (current()) directoryPending.value = false }
}
function refreshGroups() { appliedQuery = query.value.trim(); directoryEpoch++; directoryPending.value = false; directoryLoaded.value = false; groups.value = []; nextOffset.value = null; void loadGroups() }
function refreshWorkspace() { refreshGroups(); void groupCreation.value?.refresh() }
async function openGroup(id: number) {
  const same = selectedId.value === id
  closeDrawer(); selectedId.value = id; opened.value = true
  if (!same) savedScroll = 0
  detail.value = null; detailError.value = ''; segment.value = 'files'; manage.value = false; sharing.value = false
  members.value = []; files.value = []; checked.value = []; outcomes.value = {}; needsRefresh.value = false
  memberLoaded.value = false; fileLoaded.value = false; memberError.value = ''; fileError.value = ''; memberMore.value = false; fileMore.value = false
  const current = currentDrawer()
  await nextTick()
  if (!current()) return
  dialog.value?.showModal()
  if (dialog.value) dialog.value.scrollTop = same ? savedScroll : 0
  detailPending.value = true
  try {
    const response = await fetch(`/api/groups/${id}/`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isWorkspaceGroupCandidate(data) || data.id !== id) throw new Error()
    detail.value = data
    void loadMembers(); void loadFiles()
  } catch { if (current()) detailError.value = '组详情不可用，请重新读取' }
  finally { if (current()) detailPending.value = false }
}
async function loadMembers(more = false) {
  if (!detail.value || memberPending.value || more && !memberMore.value) return
  const current = currentDrawer(), offset = more ? memberOffset.value + 30 : 0, id = detail.value.id
  memberPending.value = true; memberError.value = ''
  try {
    const response = await fetch(`/api/groups/${id}/memberships/?limit=30&offset=${offset}`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isGroupPage(data, 30, offset, isGroupMember)) throw new Error()
    const rows = more ? [...members.value, ...data.results] : data.results
    if (rows.some((row, index) => index > 0 && row.user_id <= rows[index - 1]!.user_id)) throw new Error()
    members.value = rows; memberOffset.value = offset; memberMore.value = data.has_next; memberLoaded.value = true
  } catch { if (current()) memberError.value = '成员加载失败，请重试' }
  finally { if (current()) memberPending.value = false }
}
async function loadFiles(offset = 0) {
  if (!detail.value || filePending.value || removing.value) return
  const valid = currentDrawer(), mode = manage.value, id = detail.value.id
  const current = () => valid() && manage.value === mode
  filePending.value = true; fileError.value = ''; checked.value = []; confirmation.value = []; files.value = []; fileLoaded.value = false
  try {
    const response = await fetch(`/api/groups/${id}/files/?view=${mode ? 'manage' : 'personal'}&limit=50&offset=${offset}`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isGroupPage(data, 50, offset, (row): row is GroupFileRow => isGroupFile(row, !mode))
      || data.results.some((row, index, rows) => index > 0 && row.id <= rows[index - 1]!.id)) throw new Error()
    files.value = data.results; fileOffset.value = offset; fileMore.value = data.has_next; fileLoaded.value = true; needsRefresh.value = false
    await nextTick()
    if (current() && segment.value === 'files' && dialog.value) dialog.value.scrollTop = savedScroll
  } catch { if (current()) fileError.value = '组文件加载失败，请重试' }
  finally { if (current()) filePending.value = false }
}
function switchManage() {
  if (removing.value || filePending.value || !detail.value?.allowed_actions.includes('manage_files')) return
  manage.value = !manage.value; outcomes.value = {}; void loadFiles()
}
function selectSegment(next: 'files' | 'members') {
  if (segment.value === next || removing.value) return
  segment.value = next; confirmation.value = []
  if (dialog.value) dialog.value.scrollTop = 0
}
function preview(row: GroupFileRow) { if (!removing.value) { previewing = true; closeDrawer(); emit('preview', row.version_id) } }
function restoreAfterPreview() { if (alive && previewing && selectedId.value !== null) { previewing = false; void openGroup(selectedId.value) } }
function membershipAction(kind: 'invite' | 'leave') {
  const group = detail.value
  if (!group || group.is_system || removing.value || !group.allowed_actions.includes(kind === 'leave' ? 'request_leave' : 'invite')) return
  closeDrawer(); void membershipActions.value?.open(kind, group)
}
function upload(event: Event) {
  const group = detail.value
  if (!group || removing.value) return
  closeDrawer(); emit('upload', group, event.currentTarget instanceof HTMLElement ? event.currentTarget : null)
}
function openUploadQueue(event: Event) {
  if (removing.value) return
  closeDrawer(); emit('open-upload-queue', event.currentTarget instanceof HTMLElement ? event.currentTarget : null)
}
async function openInvitation(code: string) {
  closeDrawer()
  await membershipActions.value?.open('join', null, code)
}
function refreshShared(groupId: number) {
  refreshGroups()
  if (opened.value && detail.value?.id === groupId && !manage.value) void loadFiles(fileOffset.value)
}
defineExpose({ restoreAfterPreview, openInvitation, refreshShared })
function confirmRemoval() {
  if (segment.value !== 'files' || !manage.value || removing.value || needsRefresh.value || !detail.value?.allowed_actions.includes('manage_files')) return
  if (confirmation.value.length) { confirmation.value = []; return }
  confirmation.value = files.value.filter(row => checked.value.includes(row.id) && row.allowed_actions.includes('remove')).slice(0, 100)
}
function cancelRemoval() { confirmation.value = []; removalAction.value?.focus({ preventScroll: true }) }
async function removeFiles() {
  if (removing.value || segment.value !== 'files' || !manage.value || !detail.value?.allowed_actions.includes('manage_files') || !confirmation.value.length || needsRefresh.value) return
  const current = currentDrawer(), id = detail.value.id, rows = [...confirmation.value]
  let removed = 0
  removing.value = true; confirmation.value = []
  try {
    const headers = await props.getCsrf(current)
    if (!current()) return
    for (const row of rows) {
      const response = await fetch(`/api/groups/${id}/files/${row.id}/`, { method: 'DELETE', credentials: 'same-origin', cache: 'no-store', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ expected_revision: row.revision }) })
      if (!current()) return
      if (response.status === 204) { removed++; outcomes.value[row.id] = '已移出本组'; files.value = files.value.filter(file => file.id !== row.id); checked.value = checked.value.filter(key => key !== row.id) }
      else {
        outcomes.value[row.id] = response.status === 409 ? '版本已变化，请刷新后重新确认' : '未能确认移出，请刷新后检查'
        needsRefresh.value = true
        if (response.status === 401) { emit('identity-expired'); return }
        if (response.status === 403) break
      }
    }
  } catch { if (current()) { fileError.value = '移出结果未确认，请刷新后检查，勿重复提交'; needsRefresh.value = true } }
  finally {
    if (current()) {
      removing.value = false
      if (removed) refreshGroups()
      if (removed === rows.length) { manage.value = false; void loadFiles(fileOffset.value) }
    }
  }
}
watch(() => props.ownerId, () => { if (previewing) emit('close-preview'); previewing = false; closeDrawer(); selectedId.value = null; query.value = ''; refreshGroups() }, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; directoryEpoch++; closeDrawer(); emit('close-preview') })
useAutoSearch(query, refreshGroups)
</script>

<template>
  <section class="group-workspace" aria-label="组">
    <header class="ws-page-heading"><div><h1>组</h1><p>在同一处共享资料，保留清晰的访问边界。</p></div></header>
    <div class="ws-toolbar">
      <form class="ws-search" @submit.prevent="refreshGroups"><UiIcon name="search" /><input v-model="query" type="search" maxlength="200" aria-label="搜索组" placeholder="搜索组" /></form>
      <div class="ws-toolbar-actions">
        <button type="button" class="ws-icon-button" aria-label="刷新" title="刷新" @click="refreshWorkspace"><UiIcon name="refresh" /></button>
        <button type="button" class="quiet" @click="membershipActions?.open('join')">加入组</button>
        <GroupCreationRequest ref="groupCreation" :owner-id="ownerId" :get-csrf="getCsrf" @identity-expired="emit('identity-expired')" @submitted="refreshGroups" />
      </div>
    </div>
    <div v-if="directoryPending && !groups.length" class="ws-skeleton-cards" role="status" aria-label="正在加载组">
      <span v-for="n in 3" :key="n" class="ws-skeleton-block ws-skeleton-card"></span>
    </div>
    <p v-if="directoryError" class="alert" role="alert">{{ directoryError }}</p>
    <p v-if="directoryLoaded && !directoryPending && !directoryError && !groups.length" class="muted">暂无匹配组</p>
    <div class="group-cards ws-stagger"><button v-for="group in groups" :key="group.id" v-card-tilt class="group-card" :title="group.name" @click="openGroup(group.id)">
      <span class="group-card-top"><span class="group-monogram" aria-hidden="true">{{ monogram(group.name) }}</span><UiIcon name="right" /></span>
      <strong>{{ group.name }}</strong><span class="group-role">{{ group.is_system ? '默认组' : group.is_creator ? '组创建者' : '成员' }}</span>
      <span class="group-meta"><span>{{ group.member_count }} 位成员</span><span>{{ group.file_count }} 份资料</span><span v-if="!group.qa_available">暂无可问答资料</span></span>
    </button></div>
    <button v-if="nextOffset !== null" class="quiet" :disabled="directoryPending" @click="loadGroups(true)">更多组</button>
    <p class="group-bottom-note">共享原件不复制文件，访问范围由组与文件权限共同决定。</p>
  </section>
  <GroupMembershipActions ref="membershipActions" :owner-id="ownerId" :get-csrf="getCsrf" @identity-expired="emit('identity-expired')" @submitted="refreshGroups" />
  <Transition :key="ownerId" name="workspace-drawer" @before-leave="makeClosingOverlayInert"><dialog
    v-if="opened" ref="dialog" class="group-drawer workspace-drawer" aria-label="组详情"
    @cancel.prevent="closeDrawer" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
    <LoadingPulse v-if="detailPending" label="正在读取组详情…" /><p v-if="detailError" role="alert">{{ detailError }}<button @click="openGroup(selectedId!)">重新读取</button></p>
    <template v-if="detail">
      <header class="group-drawer-heading" aria-label="组操作">
        <div class="group-drawer-title"><h2>{{ detail.name }}</h2><button v-if="!detail.is_system && detail.allowed_actions.includes('request_leave')" :disabled="removing" @click="membershipAction('leave')">退出组</button></div>
        <div class="ws-segmented group-segments" role="group" aria-label="项目组内容" :data-active-index="segment === 'members' ? 1 : 0">
          <button type="button" :aria-label="`资料 ${currentCounts?.file_count ?? 0}`" :aria-pressed="segment === 'files'" :disabled="removing" @click="selectSegment('files')">资料 <span>{{ currentCounts?.file_count ?? 0 }}</span></button>
          <button type="button" :aria-label="`成员 ${currentCounts?.member_count ?? 0}`" :aria-pressed="segment === 'members'" :disabled="removing" @click="selectSegment('members')">成员 <span>{{ currentCounts?.member_count ?? 0 }}</span></button>
        </div>
      </header>
      <section v-show="segment === 'files'" aria-label="组文件" class="group-file-section">
        <div class="group-files-heading">
          <button v-if="!manage && !sharing" type="button" class="primary group-share-button" :disabled="removing" @click="sharing = true"><UiIcon name="plus" />上传并共享</button>
          <button v-if="detail.allowed_actions.includes('manage_files')" type="button" class="quiet group-select-mode" :disabled="removing || filePending" @click="switchManage">{{ manage ? '完成选择' : '选择' }}</button>
        </div>
        <GroupFileShare v-if="!manage && sharing" :owner-id="ownerId" :group-id="detail.id" :is-system="detail.is_system" :get-csrf="getCsrf" @shared="sharing = false; openGroup(detail.id)" @upload="upload" @identity-expired="emit('identity-expired')" />
        <div v-if="groupPendingUploads.length" class="group-pending-uploads" aria-label="本组待完成上传">
          <div class="group-pending-head">
            <span>{{ groupPendingUploads.length }} 份文件正在上传或等待合格后共享至本组</span>
            <button type="button" class="quiet" @click="openUploadQueue">查看上传队列</button>
          </div>
          <div v-for="item in groupPendingUploads" :key="item.id" class="group-pending-item">
            <div class="group-pending-row">
              <strong><FileNameLabel :name="item.name" /></strong>
              <span>{{ item.indeterminate ? item.stageLabel : `${item.stageLabel} · ${item.percent}%` }}</span>
            </div>
            <span class="up-track is-compact" aria-hidden="true">
              <i v-if="item.indeterminate" class="up-fill is-indeterminate"></i>
              <i v-else class="up-fill" :class="`is-${item.tone}`" :style="{ width: `${item.percent}%` }"></i>
            </span>
          </div>
        </div>
        <LoadingPulse v-if="filePending" label="正在加载文件…" /><p v-if="fileError" role="alert">{{ fileError }}</p><p v-if="fileLoaded && !fileError && !files.length">暂无文件</p>
        <label v-if="manage && files.some(row => row.allowed_actions.includes('remove'))" class="group-select-all"><input type="checkbox" :disabled="removing || needsRefresh || Boolean(confirmation.length)" :checked="files.filter(row => row.allowed_actions.includes('remove')).every(row => checked.includes(row.id))" @change="checked = ($event.target as HTMLInputElement).checked ? files.filter(row => row.allowed_actions.includes('remove')).map(row => row.id) : []" />选择当前页可移出文件</label>
        <ul><li v-for="file in files" :key="file.id">
          <label v-if="manage && file.allowed_actions.includes('remove')" class="group-file-select"><input v-model="checked" type="checkbox" :value="file.id" :aria-label="`选择 ${file.name}`" :disabled="removing || needsRefresh || Boolean(confirmation.length)" /><span class="group-file-select-mark" aria-hidden="true"><UiIcon name="check" /></span></label>
          <button class="group-file-open" :title="file.name" :disabled="removing" @click="preview(file)"><span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span><span class="ws-file-copy"><strong><FileNameLabel :name="file.name || '未命名文件'" /></strong><small>{{ file.shared_by }} 共享 · {{ sharedDate(file.shared_at) }}</small></span></button>
          <GroupFileControls v-if="manage" :owner-id="ownerId" :group-id="detail.id" :file="file" :disabled="removing || filePending || needsRefresh" :get-csrf="getCsrf" @identity-expired="emit('identity-expired')" @changed="loadFiles(fileOffset)" />
        </li></ul>
        <p v-for="(message, id) in outcomes" :key="id" role="status">文件记录 {{ id }}：{{ message }}</p>
        <button v-if="needsRefresh || fileError" type="button" class="quiet" :disabled="filePending || removing" @click="loadFiles(fileOffset)">重新读取文件</button>
        <button v-if="fileOffset > 0" :disabled="filePending || removing" @click="loadFiles(fileOffset - 50)">上一页文件</button><button v-if="fileMore" :disabled="filePending || removing" @click="loadFiles(fileOffset + 50)">下一页文件</button>
        <div v-if="manage && (checked.length || removing)" class="group-selection-bar" role="group" aria-label="所选文件操作">
          <span role="status">{{ removing ? '正在移出…' : `已选 ${checked.length} 份` }}</span>
          <button ref="removalAction" type="button" class="danger" :aria-expanded="Boolean(confirmation.length)" :disabled="!checked.length || removing || needsRefresh" @click="confirmRemoval">移出本组（{{ checked.length }}）</button>
          <div v-if="confirmation.length" class="group-remove-confirmation" role="group" aria-label="确认移出本组" @keydown.esc.stop.prevent="cancelRemoval">
            <p>移出以下 {{ confirmation.length }} 份资料？原件及其他项目组中的文件保留。</p>
            <ul><li v-for="file in confirmation" :key="file.id"><FileNameLabel :name="file.name" /></li></ul>
            <div><button type="button" class="quiet" @click="cancelRemoval">取消</button><button type="button" class="danger" @click="removeFiles">确认移出</button></div>
          </div>
        </div>
      </section>
      <section v-show="segment === 'members'" aria-label="组成员">
        <div class="group-members-heading"><h3>成员</h3><button v-if="!detail.is_system && detail.allowed_actions.includes('invite')" type="button" class="group-invite" :disabled="removing" @click="membershipAction('invite')"><UiIcon name="plus" />邀请</button></div>
        <LoadingPulse v-if="memberPending" label="正在加载成员…" /><p v-if="memberError" role="alert">{{ memberError }}</p><p v-if="memberNotice" role="status">{{ memberNotice }}</p><p v-if="memberLoaded && !memberError && !members.length">暂无成员</p>
        <ul><li v-for="member in members" :key="member.user_id"><span class="group-member-name">{{ member.display_name }}<span v-if="member.is_creator">（创建者）</span></span><button v-if="member.allowed_actions.includes('remove_member')" type="button" class="quiet" :aria-label="`移除成员：${member.display_name}`" :disabled="removing || memberPending" @click="openMemberRemoval(member)">移除</button></li></ul>
        <button v-if="memberMore" :disabled="memberPending" @click="loadMembers(true)">更多成员</button>
      </section>
    </template>
  </dialog></Transition>
  <dialog v-if="removalMember" ref="memberRemovalDialog" class="member-removal-dialog" aria-label="移除项目组成员" @cancel.prevent="closeMemberRemoval" @pointerdown="memberRemovalBackdrop.pointerdown" @pointercancel="memberRemovalBackdrop.pointercancel" @click="memberRemovalBackdrop.click">
    <h2>移除 {{ removalMember.display_name }}</h2>
    <p>勾选同时移出本组的该成员原传文件。不选则全部留组；原件与其他项目组保留。</p>
    <LoadingPulse v-if="removalPending" label="正在查询成员文件…" />
    <p v-if="removalError" role="alert">{{ removalError }}</p>
    <template v-if="removalPage">
      <p v-if="!removalPage.total">该成员没有仍在本组的原传文件。</p>
      <div class="member-removal-files"><label v-for="file in removalFiles" :key="file.id" class="member-removal-file"><input v-model="removalChecked" type="checkbox" :value="file.id" :aria-label="`移出本组：${file.name}`" :disabled="removalPending || removalSaving || removalStale || removalChecked.length >= 100 && !removalChecked.includes(file.id)" /><span class="member-removal-circle" aria-hidden="true">✓</span><FileNameLabel :name="file.name" /></label></div>
      <button v-if="removalPage.has_next" type="button" class="quiet" :disabled="removalPending || removalSaving || removalStale" @click="loadMemberRemoval(true)">更多成员文件</button>
      <p>{{ removalChecked.length }} / {{ removalPage.total }} 份文件将移出本组{{ removalChecked.length === 100 ? '（每次最多 100 份）' : '' }}。</p>
    </template>
    <div class="member-removal-actions"><button v-if="removalStale" type="button" class="quiet" :disabled="removalPending || removalSaving" @click="loadMemberRemoval()">重新读取成员文件</button><button type="button" class="primary" :disabled="!removalPage || removalPending || removalSaving || removalStale || removalChecked.length > 100" @click="removeMember">{{ removalSaving ? '正在移除…' : '确认移除成员' }}</button></div>
  </dialog>
</template>

<style scoped>
.group-members-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.group-member-name { flex: 1; }
.member-removal-dialog { width: min(680px, 92vw); max-height: 85dvh; box-sizing: border-box; overflow: auto; padding: 28px; border: 1px solid var(--border); border-radius: 14px; background: var(--surface); color: var(--text); }
.member-removal-dialog::backdrop { background: rgb(23 32 42 / 18%); }
.member-removal-dialog h2 { margin-top: 0; font-size: 20px; }
.member-removal-dialog p { color: var(--muted); line-height: 1.7; }
.member-removal-files { display: flex; flex-wrap: wrap; gap: 10px; margin: 20px 0; }
.member-removal-file { position: relative; display: inline-flex; align-items: center; gap: 8px; max-width: 100%; padding: 10px 12px; border: 1px solid var(--border); border-radius: 999px; cursor: pointer; font-size: 14px; }
.member-removal-file input { position: absolute; opacity: 0; width: 20px; height: 20px; }
.member-removal-circle { display: inline-grid; place-items: center; flex: 0 0 18px; height: 18px; box-sizing: border-box; border: 1px solid var(--muted); border-radius: 50%; color: transparent; font-size: 12px; }
.member-removal-file input:checked + .member-removal-circle { border-color: var(--primary); background: var(--primary); color: var(--surface); }
.member-removal-file input:focus-visible + .member-removal-circle { outline: 2px solid var(--primary); outline-offset: 3px; }
.member-removal-file input:disabled ~ * { opacity: .55; }
.member-removal-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 10px; margin-top: 20px; }
.group-drawer .group-invite { display: inline-flex; align-items: center; gap: 6px; min-height: 30px; padding: 4px 12px; border-radius: 999px; font-size: 12.5px; }
.group-invite :deep(.ws-icon) { width: 14px; height: 14px; }
.group-cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 18px; }
.group-card { min-width: 0; display: flex; flex-direction: column; align-items: stretch; justify-content: flex-start; gap: 0; padding: 24px; white-space: normal; word-break: normal; border: 1px solid var(--border); border-radius: 20px; background: var(--surface-elevated); backdrop-filter: blur(18px) saturate(1.3); -webkit-backdrop-filter: blur(18px) saturate(1.3); color: var(--text); text-align: left; box-shadow: var(--mra-shadow-card); transition: border-color .22s var(--ease), box-shadow .22s var(--ease), background-color .22s var(--ease); }
.group-card:hover:not(:disabled) { background: var(--surface); border-color: color-mix(in srgb, var(--mra-brand) 42%, var(--border)); box-shadow: var(--mra-shadow-popover); }
.group-card:hover:not(:disabled) .group-card-top :deep(.ws-icon) { transform: translateX(3px); color: var(--primary); }
.group-card-top { display: flex; align-items: center; justify-content: space-between; color: var(--muted); }
.group-card-top :deep(.ws-icon) { width: 17px; height: 17px; transition: transform .2s var(--ease), color .2s var(--ease); }
.group-monogram { display: inline-grid; place-content: center; width: 42px; height: 42px; border-radius: 13px; background: linear-gradient(145deg, var(--primary-soft), color-mix(in srgb, var(--primary) 16%, transparent)); color: var(--primary); font-size: 18px; font-weight: 650; }
.group-card strong { margin: 22px 0 6px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 16.5px; font-weight: 600; letter-spacing: -.01em; }
.group-role { color: var(--muted); font-size: 12px; }
.group-meta { display: flex; flex-wrap: wrap; gap: 6px 16px; margin-top: 22px; padding-top: 14px; border-top: 1px solid color-mix(in srgb, var(--border) 68%, transparent); color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.group-bottom-note { margin: 24px 0 0; color: var(--muted); font-size: 12px; }
.group-drawer { margin: 12px 12px 12px auto; height: calc(100dvh - 24px); max-height: calc(100dvh - 24px); box-sizing: border-box; width: min(600px, calc(96vw - 24px)); max-width: calc(96vw - 24px); border: 1px solid var(--mra-glass-border, var(--border)); border-radius: 22px; padding: 0 26px 26px; overflow: auto; background: var(--mra-glass-strong); backdrop-filter: blur(26px) saturate(1.45); -webkit-backdrop-filter: blur(26px) saturate(1.45); box-shadow: var(--mra-shadow-dialog); }
@media (max-width: 720px) { .group-drawer { margin: 0 0 0 auto; width: 100vw; max-width: 100vw; height: 100dvh; max-height: 100dvh; border-radius: 0; } }
.group-drawer section { margin-bottom: 16px; padding: 20px; border: 1px solid var(--border); border-radius: 16px; background: var(--surface); box-shadow: var(--mra-shadow-card); }
.group-drawer-heading { position: sticky; top: 0; z-index: 3; display: grid; gap: 14px; margin: 0 -26px 16px; padding: 20px 26px 14px; border-bottom: 1px solid var(--border); background: var(--mra-glass); backdrop-filter: blur(18px) saturate(1.4); -webkit-backdrop-filter: blur(18px) saturate(1.4); }
.group-drawer-title { display: flex; align-items: center; gap: 10px; }
.group-drawer-heading h2 { flex: 1; margin: 0; font-size: 23px; font-weight: 500; }
.group-segments { justify-self: start; }
.group-segments span { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.group-drawer h3 { margin: 0 0 12px; font-size: 14px; }
.group-members-heading h3 { margin: 0; }
.group-files-heading { display: flex; align-items: center; gap: 8px; }
.group-select-mode { margin-inline-start: auto; }
.group-select-all { display: inline-flex; align-items: center; gap: 5px; margin-top: 12px; }
.group-drawer ul { margin: 10px 0; padding: 0; list-style: none; display: grid; gap: 6px; }
.group-drawer li { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; overflow-wrap: anywhere; }
.group-drawer h2, .group-drawer p { overflow-wrap: anywhere; }
.group-file-open { display: flex; align-items: center; justify-content: flex-start; gap: 12px; min-width: 0; max-width: 100%; padding: 6px 4px; border: 0; background: none; text-align: left; white-space: normal; }
.group-file-select { position: relative; flex: 0 0 auto; display: inline-grid; place-items: center; width: 24px; height: 30px; animation: group-file-select-in 220ms var(--ease); }
.group-file-select input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; }
.group-file-select-mark { display: grid; place-items: center; width: 20px; height: 20px; border: 1px solid var(--muted); border-radius: 50%; color: transparent; pointer-events: none; }
.group-file-select-mark :deep(.ws-icon) { width: 13px; height: 13px; }
.group-file-select input:checked + .group-file-select-mark { border-color: var(--primary); background: var(--primary); color: var(--primary-text); }
.group-file-select input:focus-visible + .group-file-select-mark { outline: 2px solid var(--primary); outline-offset: 3px; }
.group-file-select input:disabled + .group-file-select-mark { opacity: .55; }
.group-selection-bar { position: sticky; bottom: 12px; z-index: 2; display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 12px; padding: 7px 10px; border: 1px solid var(--border); border-radius: 12px; background: var(--surface); box-shadow: var(--mra-shadow-popover); }
.group-remove-confirmation { position: absolute; inset-inline-end: 0; bottom: calc(100% + 8px); box-sizing: border-box; width: min(100%, 380px); padding: 12px; border: 1px solid var(--border); border-radius: 12px; background: var(--surface); box-shadow: var(--mra-shadow-popover); }
.group-remove-confirmation p { margin: 0; }
.group-remove-confirmation ul { max-height: 7rem; overflow-y: auto; }
.group-remove-confirmation > div { display: flex; justify-content: flex-end; gap: 8px; }
@keyframes group-file-select-in { from { width: 0; opacity: 0; } to { width: 24px; opacity: 1; } }
@media (forced-colors: active) { .group-file-select input:checked + .group-file-select-mark { color: HighlightText; background: Highlight; forced-color-adjust: none; } }
@media (max-width: 1120px) { .group-cards { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; } .group-card { padding: 23px; } }
@media (max-width: 560px) { .group-cards { grid-template-columns: 1fr; } }
</style>
