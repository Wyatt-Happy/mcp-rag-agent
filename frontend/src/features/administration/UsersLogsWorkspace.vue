<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { useAutoSearch } from '../../autoSearch'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import CreateUserDialog from './CreateUserDialog.vue'
import { isGroupPage } from '../documents/groupWorkspaceTypes'
import UiIcon from '../../ui/UiIcon.vue'
import { exact, integer, isManagedUser, managementRequest, message, nullableDate, validManagementReason, type ManagedUser, type ManagementProps } from './managementHttp'
type UserOperation = 'state' | 'delete' | 'group-creation'
type LogRow = { source: string; id: number; actor_id: number | null; action: string; target_type: string; target_id: number | null; result: string | null; revision: number; created_at: string; correlation: string | null
  actor_name: string; target_name: string }
function isLog(value: unknown): value is LogRow {
  return exact(value, ['source', 'id', 'actor_id', 'action', 'target_type', 'target_id', 'result', 'revision', 'created_at', 'correlation', 'actor_name', 'target_name'])
    && typeof value.actor_name === 'string' && typeof value.target_name === 'string'
    && ['workspace', 'identity', 'model_configuration', 'mfa', 'backup'].includes(String(value.source)) && integer(value.id)
    && (value.actor_id === null || integer(value.actor_id)) && typeof value.action === 'string' && typeof value.target_type === 'string'
    && (value.target_id === null || integer(value.target_id)) && (value.result === null || typeof value.result === 'string')
    && integer(value.revision, 0) && typeof value.created_at === 'string' && nullableDate(value.created_at)
    && (value.correlation === null || typeof value.correlation === 'string')
}
const sourceLabels: Record<string, string> = { workspace: '工作区', identity: '身份', model_configuration: '模型配置', mfa: '二次验证', backup: '容灾备份' }
const resultTones: Record<string, string> = { allowed: 'green', succeeded: 'green', denied: 'red', failed: 'red' }
const resultLabels: Record<string, string> = { allowed: '成功', succeeded: '成功', denied: '已拒绝', failed: '失败' }
const actionLabels: Record<string, string> = {
  manage_logs: '查看日志', manage_users: '查看用户', manage_groups: '查看组目录', manage_files: '查看全部原件',
  manage_group_files: '管理组文件', manage_file_assignments: '查看文件分配', manage_assignment_candidates: '查看可分配文件',
  assign_file: '分配文件', revoke_file_assignment: '撤销文件分配', create_group: '创建组', cancel_group_request: '撤回建组申请',
  set_group_active: '启停组', share_file: '共享文件到组', remove_group_file: '移出组文件', set_group_file_hidden: '隐藏组文件',
  set_group_file_disabled: '禁用组文件', issue_group_invitation: '发出组邀请', revoke_group_invitation: '撤销组邀请',
  request_group_membership: '申请加入组', decide_group_membership: '审批入组申请', view_membership_requests: '查看入组申请',
  set_question_exclusion: '设置问答停用', set_file_removed: '移除个人文件', private_document_deletion: '删除私人原件',
  upload_intake_assigned: '指派上传归属', upload_intake_auto_assigned: '上传自动归属', delete_user: '删除用户',
  block: '全局封禁原件', unblock: '解除全局封禁', delete: '删除', password_change: '修改密码', login: '登录', logout: '退出登录',
  installation_group: '初始化默认组', workspace_installation: '初始化工作区', conversation_delete: '删除对话',
  activate: '设为默认 / 启用', deactivate: '停用模型', open: '开放模型', disable: '停用', enable: '启用',
  create: '新建', update: '更新', publish: '发布版本', probe: '检测连接',
  set_user_state: '变更账号状态', set_group_creation: '变更创建组资格', create_user: '创建普通用户',
  test_connection: '测试模型连通性', save_configuration: '保存配置',
}
function actionLabel(code: string) { return actionLabels[code] || code }
function logTime(value: string) {
  const moment = new Date(value)
  if (Number.isNaN(moment.getTime())) return value
  const pad = (number: number) => String(number).padStart(2, '0')
  return `${pad(moment.getMonth() + 1)}-${pad(moment.getDate())} ${pad(moment.getHours())}:${pad(moment.getMinutes())}:${pad(moment.getSeconds())}`
}
function logTarget(row: LogRow) {
  if (row.target_name) return row.target_name
  return row.target_id === null ? row.target_type || '—' : `${row.target_type} #${row.target_id}`
}
const props = defineProps<ManagementProps & { page: 'users' | 'logs' }>()
const emit = defineEmits<{ 'identity-expired': [] }>()
const users = ref<ManagedUser[]>([]), logs = ref<LogRow[]>([]), query = ref(''), pending = ref(false), loaded = ref(false), error = ref(''), notice = ref('')
const offset = ref(0), hasNext = ref(false)
const filters = ref({ source: '', actor_id: '', action: '', target_type: '', target_id: '', result: '', since: '', until: '', correlation: '' })
const moreOpen = ref(false)
const advancedFilterKeys: Array<keyof typeof filters.value> = ['action', 'target_type', 'target_id', 'correlation']
const advancedFilterCount = computed(() => advancedFilterKeys.filter(key => filters.value[key].trim().length > 0).length)
const hasAnyFilter = computed(() => Object.values(filters.value).some(value => value.trim().length > 0))
function resetLogFilters() {
  for (const key of Object.keys(filters.value) as Array<keyof typeof filters.value>) filters.value[key] = ''
  moreOpen.value = false
  search()
}
const selected = ref<ManagedUser | null>(null), operation = ref<UserOperation>('state'), reason = ref(''), writing = ref(false), writeError = ref(''), stale = ref(false)
const groupCreationAllowed = ref(false)
const createUserDialog = ref<{ open: () => Promise<void> } | null>(null), creating = ref(false)
const directoryRevision = ref(0)
const dialog = ref<HTMLDialogElement | null>(null)
let alive = true, ownerEpoch = 0, epoch = 0, actionEpoch = 0, applied = new URLSearchParams(), deletionKey = ''
const expired = () => emit('identity-expired')
const backdrop = dialogBackdrop(close)
function close(notify = true) {
  if (writing.value && notify) { stale.value = true; notice.value = '用户操作的提交结果待确认，请等待请求收束后重新读取；不会自动重试。' }
  actionEpoch++; selected.value = null; dialog.value?.close()
}
async function load(next = 0) {
  if (writing.value || creating.value) return
  close()
  const request = ++epoch, current = () => alive && request === epoch
  pending.value = true; loaded.value = false; error.value = ''; users.value = []; logs.value = []
  try {
    const parameters = new URLSearchParams(applied); parameters.set('limit', '30'); parameters.set('offset', String(next))
    const data = await managementRequest(`/api/management/${props.page}/?${parameters}`, current, expired)
    if (props.page === 'users') {
      if (!isGroupPage(data, 30, next, isManagedUser)) throw new Error('用户目录回执无效')
      users.value = data.results; hasNext.value = data.has_next
    } else {
      if (!isGroupPage(data, 30, next, isLog)) throw new Error('日志回执无效')
      logs.value = data.results; hasNext.value = data.has_next
    }
    offset.value = next; loaded.value = true; stale.value = false; directoryRevision.value++
  } catch (failure) { if (current()) error.value = message(failure) }
  finally { if (current()) pending.value = false }
}
function search() {
  if (writing.value || creating.value) return
  close(); applied = new URLSearchParams()
  if (props.page === 'users') applied.set('q', query.value.trim())
  else for (const [key, value] of Object.entries(filters.value)) if (value.trim()) {
    if ((key === 'since' || key === 'until') && !Number.isFinite(Date.parse(value))) { error.value = '请输入有效日期'; return }
    applied.set(key, key === 'since' || key === 'until' ? new Date(value).toISOString() : value.trim())
  }
  void load()
}
async function choose(user: ManagedUser, action: UserOperation) {
  if (writing.value || creating.value || pending.value || stale.value || user.id === props.ownerId || user.role === 'admin' || user.deleted || user.revision === null
      || action === 'group-creation' && !user.active) return
  close(); selected.value = { ...user }; operation.value = action; groupCreationAllowed.value = !user.can_create_group
  reason.value = ''; writeError.value = ''; stale.value = false; deletionKey = crypto.randomUUID()
  const request = actionEpoch; await nextTick()
  if (alive && request === actionEpoch && selected.value) dialog.value?.showModal()
}
async function submit() {
  const user = selected.value, action = operation.value, request = actionEpoch, ownerGeneration = ownerEpoch
  if (!user || writing.value || stale.value || !validManagementReason(reason.value) || user.revision === null || user.id === props.ownerId || user.role === 'admin'
      || user.deleted || action === 'group-creation' && !user.active) return
  const requestedCapability = groupCreationAllowed.value, requestedReason = reason.value.trim()
  const current = () => alive && request === actionEpoch && selected.value?.id === user.id
  writing.value = true; writeError.value = ''
  try {
    const headers = await props.getCsrf(current); if (!current()) return
    const data = await managementRequest(`/api/identity/users/${user.id}/${action === 'state' ? 'state/' : action === 'group-creation' ? 'group-creation/' : ''}`, current, expired, {
      method: action === 'delete' ? 'DELETE' : 'POST', headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify(action === 'state' ? { active: !user.active, expected_revision: user.revision, reason: requestedReason }
        : action === 'group-creation' ? { can_create_group: requestedCapability, expected_revision: user.revision, reason: requestedReason }
          : { expected_revision: user.revision, reason: requestedReason, idempotency_key: deletionKey }),
    })
    if (action === 'state') {
      if (!exact(data, ['id', 'revision', 'active']) || data.id !== user.id || data.revision !== user.revision + 1 || data.active !== !user.active) throw new Error('状态回执未确认')
    } else if (action === 'group-creation') {
      const expectedRevision = user.revision + (user.can_create_group === requestedCapability ? 0 : 1)
      if (!exact(data, ['id', 'revision', 'can_create_group']) || data.id !== user.id
          || !integer(data.revision) || data.revision !== expectedRevision || data.can_create_group !== requestedCapability) throw new Error('创建组资格回执未确认')
    } else if (!exact(data, ['user_id', 'status', 'identity_revision', 'deleted_at', 'replayed']) || data.user_id !== user.id
      || data.status !== 'deleted' || !integer(data.identity_revision) || data.identity_revision <= user.revision
      || typeof data.deleted_at !== 'string' || !nullableDate(data.deleted_at) || typeof data.replayed !== 'boolean') throw new Error('删除回执未确认')
    notice.value = action === 'delete' ? '用户已删除，必要历史与资产保留'
      : action === 'group-creation' ? requestedCapability ? '已授予创建组资格' : '已撤销新建组资格，已有组管理保持' : '用户状态已更新'
    writing.value = false; close(); void load(offset.value)
  } catch (failure) { if (current()) { stale.value = true; writeError.value = `${message(failure)}；请重新读取用户后再确认` } }
  finally { if (alive && ownerGeneration === ownerEpoch) writing.value = false }
}
function refreshCreatedUser(username: string) {
  if (props.page !== 'users') return
  query.value = username; search()
}
function userCreated(username: string) {
  notice.value = '普通用户已创建，首次登录须修改初始密码'
  refreshCreatedUser(username)
}
watch(() => [props.ownerId, props.page], () => {
  ownerEpoch++; epoch++; close(false); writing.value = false; stale.value = false; notice.value = ''; query.value = ''; moreOpen.value = false
  for (const key of Object.keys(filters.value) as (keyof typeof filters.value)[]) filters.value[key] = ''
  search()
}, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; ownerEpoch++; epoch++; close(false) })
useAutoSearch(() => [query.value, JSON.stringify(filters.value)], search)
</script>
<template>
  <section class="management-page" :aria-label="page === 'users' ? '用户与权限管理' : '操作日志'">
    <form v-if="page === 'logs'" class="logs-filter-card" aria-label="日志筛选" @submit.prevent="search">
      <div class="logs-filter-primary">
        <label class="logs-field"><span>日志来源</span><select v-model="filters.source"><option value="">全部</option><option value="workspace">工作区</option><option value="identity">身份</option><option value="model_configuration">模型配置</option><option value="mfa">二次验证</option><option value="backup">容灾备份</option></select></label>
        <label class="logs-field"><span>操作者 ID</span><input v-model="filters.actor_id" inputmode="numeric" placeholder="请输入操作者 ID"></label>
        <label class="logs-field"><span>结果</span><input v-model="filters.result" maxlength="100" placeholder="allowed / denied"></label>
        <label class="logs-field"><span>开始时间</span><input v-model="filters.since" type="datetime-local"></label>
        <label class="logs-field"><span>结束时间</span><input v-model="filters.until" type="datetime-local"></label>
        <div class="logs-filter-actions">
          <button type="button" class="secondary logs-more-btn" :class="{ 'is-open': moreOpen }" :aria-expanded="moreOpen" aria-controls="logs-advanced-filters" @click="moreOpen = !moreOpen">
            <UiIcon name="sliders" /><span>更多筛选</span><span v-if="advancedFilterCount" class="logs-filter-count">{{ advancedFilterCount }}</span><UiIcon name="chevron" class="logs-chevron" />
          </button>
          <button v-if="hasAnyFilter" type="button" class="quiet logs-reset-btn" @click="resetLogFilters">清空</button>
        </div>
      </div>
      <div v-show="moreOpen" id="logs-advanced-filters" class="logs-filter-advanced">
        <label class="logs-field"><span>动作</span><input v-model="filters.action" maxlength="100" placeholder="如 login / activate"></label>
        <label class="logs-field"><span>目标类型</span><input v-model="filters.target_type" maxlength="100" placeholder="如 document / group"></label>
        <label class="logs-field"><span>目标 ID</span><input v-model="filters.target_id" inputmode="numeric" placeholder="请输入目标 ID"></label>
        <label class="logs-field"><span>关联标识</span><input v-model="filters.correlation" maxlength="128" placeholder="请求关联 ID"></label>
      </div>
    </form>
    <div v-else class="ws-toolbar management-toolbar">
      <form class="management-filters" @submit.prevent="search">
        <label class="ws-search"><UiIcon name="search" /><span class="ws-sr-only">搜索用户</span><input v-model="query" maxlength="200" placeholder="搜索账号或姓名"></label>
      </form>
      <div class="ws-toolbar-actions">
        <button type="button" class="primary" :disabled="writing || creating || pending || stale" @click="createUserDialog?.open()">创建普通用户</button>
        <CreateUserDialog ref="createUserDialog" :key="ownerId" :owner-id="ownerId" :get-csrf="getCsrf" :blocked="writing || pending || stale" :directory-revision="directoryRevision"
          @pending="creating = $event" @created="userCreated" @refresh="refreshCreatedUser" @identity-expired="expired" />
      </div>
    </div>
    <p v-if="error" class="alert" role="alert">{{ error }}</p><p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <section class="ws-table-panel">
      <h2 class="management-table-title">{{ page === 'users' ? '账号目录' : '操作记录' }}</h2>
      <div v-if="pending && !users.length && !logs.length" class="ws-skeleton-table" role="status" aria-label="正在读取管理记录">
        <div v-for="n in 5" :key="n" class="ws-skeleton-tr"><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span><span class="ws-skeleton-block"></span></div>
      </div>
      <div v-if="page === 'users' && users.length" class="ws-table-wrap"><table class="management-table">
        <thead><tr><th scope="col" class="management-primary-col">用户</th><th scope="col" class="ws-nowrap">角色</th><th scope="col" class="ws-nowrap">账号状态</th><th scope="col" class="ws-nowrap">创建组资格</th><th scope="col" class="ws-col-actions">操作</th></tr></thead>
        <tbody><tr v-for="user in users" :key="user.id">
          <td class="management-primary-col"><span class="management-user"><span class="conversation-avatar" aria-hidden="true">{{ (user.display_name || user.username).slice(0, 1).toUpperCase() }}</span><span class="ws-file-copy"><strong>{{ user.display_name || user.username }}</strong><small>{{ user.username }} · ID {{ user.id }}{{ user.id === ownerId ? ' · 当前账号' : '' }}</small></span></span></td>
          <td class="ws-nowrap"><span v-if="user.role === 'admin'" class="ws-badge">唯一管理员</span><template v-else>普通用户</template></td>
          <td class="ws-nowrap"><span class="ws-badge" :class="user.deleted ? 'red' : user.active ? 'green' : 'amber'">{{ user.deleted ? '已删除' : user.active ? '启用' : '停用' }}</span></td>
          <td class="ws-nowrap">{{ user.role === 'admin' ? '最高管理权限' : user.can_create_group ? '已授予' : '未授予' }}</td>
          <td class="ws-col-actions"><div class="management-actions">
            <template v-if="user.id !== ownerId && user.role !== 'admin' && !user.deleted && user.revision !== null">
              <button class="quiet" :disabled="writing || creating || stale" @click="choose(user, 'state')">{{ user.active ? '停用用户' : '启用用户' }}</button>
              <button v-if="user.active" class="quiet" :disabled="writing || creating || pending || stale" @click="choose(user, 'group-creation')">{{ user.can_create_group ? '撤销创建组资格' : '授予创建组资格' }}</button>
              <button class="quiet danger" :disabled="writing || creating || stale" @click="choose(user, 'delete')">删除用户</button>
            </template><span v-else-if="user.revision === null" class="muted">状态修订未知，不能操作</span><span v-else class="muted">—</span>
          </div></td>
        </tr></tbody>
      </table></div>
      <div v-else-if="page === 'logs' && logs.length" class="ws-table-wrap"><table class="management-table">
        <thead><tr><th scope="col" class="ws-nowrap">发生时间</th><th scope="col" class="management-mid-col">操作人 / 来源</th><th scope="col" class="management-mid-col">事件</th><th scope="col" class="management-mid-col">关联对象</th><th scope="col" class="ws-nowrap">结果</th></tr></thead>
        <tbody><tr v-for="row in logs" :key="`${row.source}:${row.id}`">
          <td class="ws-nowrap"><time :datetime="row.created_at">{{ logTime(row.created_at) }}</time></td>
          <td class="management-mid-col"><span class="ws-file-copy"><strong>{{ row.actor_name || (row.actor_id === null ? '系统' : `用户 ${row.actor_id}`) }}</strong><small>{{ sourceLabels[row.source] || row.source }}</small></span></td>
          <td class="management-mid-col"><span class="ws-file-copy"><strong>{{ actionLabel(row.action) }}</strong><small v-if="actionLabels[row.action]">{{ row.action }}</small></span></td>
          <td class="management-mid-col ws-nowrap">{{ logTarget(row) }}</td>
          <td class="ws-nowrap"><span class="ws-badge" :class="resultTones[row.result || ''] || ''">{{ resultLabels[row.result || ''] || row.result || '—' }}</span></td>
        </tr></tbody>
      </table></div>
      <p v-if="loaded && !users.length && !logs.length" class="muted ws-table-empty">没有符合条件的记录</p>
      <nav class="ws-table-footer" aria-label="管理记录分页"><span>第 {{ offset / 30 + 1 }} 页</span><span class="management-pager">
        <button class="quiet" :disabled="pending || writing || creating || offset === 0" @click="load(Math.max(0, offset - 30))">上一页</button>
        <button class="quiet" :disabled="pending || writing || creating || !hasNext" @click="load(offset + 30)">下一页</button></span></nav>
    </section>
    <dialog ref="dialog" @cancel.prevent="close()" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
      <template v-if="selected"><h3>{{ operation === 'delete' ? '确认删除用户' : operation === 'group-creation' ? groupCreationAllowed ? '确认授予创建组资格' : '确认撤销创建组资格' : selected.active ? '确认停用用户' : '确认启用用户' }}</h3><p>{{ selected.display_name }}（ID {{ selected.id }}）</p>
        <p>{{ operation === 'delete' ? '此操作将使该用户无法登录；原件、组资产、历史与审计保留。' : operation === 'group-creation' ? groupCreationAllowed ? '授予后，该用户可直接创建组，无需逐次申请审批。资格变更会使该用户当前会话失效。' : '撤销只影响新建组；已有组和创建者管理权限保留。资格变更会使该用户当前会话失效。' : '账户状态会立即影响登录及当前会话。' }}</p>
        <label>原因<input v-model="reason" maxlength="500" :disabled="writing"></label><p v-if="writeError" role="alert">{{ writeError }}</p>
        <div class="management-dialog-actions"><button type="button" :class="operation === 'delete' ? 'danger' : 'primary'" :disabled="writing || stale || !validManagementReason(reason)" @click="submit">确认执行</button></div>
      </template>
    </dialog>
  </section>
</template>
<style scoped>
.management-toolbar { align-items: flex-end; }
.management-filters { display: flex; flex-wrap: wrap; gap: 12px 14px; align-items: flex-end; }
.management-filters > label:not(.ws-search) { display: grid; gap: 6px; font-size: 12px; }
.management-filters > label:not(.ws-search) :is(input, select) { height: 38px; }
.logs-filter-card {
  margin-bottom: 18px; padding: 14px 16px; border: 1px solid var(--border); border-radius: 16px;
  background: var(--surface-elevated); backdrop-filter: blur(18px) saturate(1.35); -webkit-backdrop-filter: blur(18px) saturate(1.35);
  box-shadow: var(--mra-shadow-card);
}
.logs-filter-primary {
  display: grid; align-items: end; gap: 12px;
  grid-template-columns: minmax(108px, 0.8fr) minmax(118px, 0.9fr) minmax(126px, 0.95fr) minmax(168px, 1.2fr) minmax(168px, 1.2fr) auto;
}
.logs-field { display: grid; gap: 6px; min-width: 0; font-size: 11.5px; font-weight: 500; color: var(--muted); }
.logs-field > span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.logs-field :is(input, select) { width: 100%; height: 38px; min-height: 38px; border-radius: 10px; }
.logs-filter-actions { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
.logs-more-btn {
  display: inline-flex; align-items: center; gap: 6px; height: 38px; min-height: 38px; padding: 0 12px;
  border-radius: 10px; font-size: 12.5px; font-weight: 500; white-space: nowrap;
}
.logs-more-btn :deep(.ws-icon) { width: 14px; height: 14px; flex: none; }
.logs-more-btn .logs-chevron { width: 13px; height: 13px; transition: transform .22s var(--ease); }
.logs-more-btn.is-open { border-color: color-mix(in srgb, var(--primary) 46%, var(--border)); background: var(--primary-soft); color: var(--primary); }
.logs-more-btn.is-open .logs-chevron { transform: rotate(180deg); }
.logs-filter-count {
  display: inline-grid; place-items: center; min-width: 18px; height: 18px; padding: 0 5px;
  border-radius: 999px; background: var(--primary); color: var(--primary-text); font-size: 10.5px; font-weight: 650; font-variant-numeric: tabular-nums;
}
.logs-reset-btn { height: 38px; min-height: 38px; padding: 0 10px; border-radius: 10px; font-size: 12.5px; white-space: nowrap; }
.logs-filter-advanced {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px;
  margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--border);
}
@media (max-width: 1160px) {
  .logs-filter-primary { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .logs-filter-actions { justify-self: end; }
  .logs-filter-advanced { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 680px) {
  .logs-filter-primary, .logs-filter-advanced { grid-template-columns: 1fr; }
  .logs-filter-actions { justify-self: stretch; justify-content: flex-end; }
}
.management-table { min-width: 720px; }
.management-primary-col { min-width: 220px; }
.management-mid-col { min-width: 140px; }
.management-table-title { margin: 4px 0 10px; }
.management-user { display: flex; align-items: center; gap: 12px; min-width: 0; }
.management-user .conversation-avatar { flex: 0 0 34px; }
.management-user .ws-file-copy strong { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.management-actions { display: inline-flex; flex-wrap: nowrap; align-items: center; justify-content: flex-end; gap: 6px; white-space: nowrap; }
.management-pager { display: flex; gap: 8px; }
.management-dialog-actions { display: flex; justify-content: flex-end; margin-top: 16px; }
dialog { border: 1px solid color-mix(in srgb, var(--border) 90%, transparent); border-radius: 22px; max-width: min(92vw, 480px); padding: 26px; color: var(--mra-text); background: var(--mra-glass-strong, var(--mra-surface)); backdrop-filter: blur(26px) saturate(1.45); -webkit-backdrop-filter: blur(26px) saturate(1.45); box-shadow: var(--mra-shadow-dialog); }
dialog::backdrop { background: var(--workspace-backdrop, rgba(15, 23, 42, 0.28)); backdrop-filter: blur(6px); }
dialog h3 { margin: 0 0 8px; font-size: 18px; font-weight: 600; letter-spacing: -.01em; }
dialog p { margin: 6px 0; line-height: 1.55; color: var(--muted); font-size: 13px; }
dialog label { display: grid; gap: 6px; margin: 14px 0; }
</style>
