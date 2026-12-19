<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { onBeforeUnmount, ref, watch } from 'vue'
import UiIcon from '../../ui/UiIcon.vue'
import { makeClosingOverlayInert } from '../../dialogBackdrop'

// Notifications only: the "我提交的审批" page and approval cancellations were retired on 2026-10-29.
type ApprovalType = 'group_create' | 'group_join' | 'group_leave'
type Notification = { id: number; type: 'approval_result'; summary: string; approval_type: ApprovalType; approval_id: number;
  approval_revision: number; outcome: 'approved' | 'rejected'; created_at: string; read_at: string | null }
const props = defineProps<{ ownerId: number; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ 'identity-expired': []; 'unread-changed': [hasUnread: boolean] }>()
const notifications = ref<Notification[]>([]), offset = ref(0), more = ref(false)
const loading = ref(false), loaded = ref(false), pending = ref(false), error = ref(''), unread = ref(false)
let alive = true, generation = 0
const labels: Record<ApprovalType, string> = { group_create: '创建组', group_join: '加入组', group_leave: '退出组' }
const positive = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value > 0
const date = (value: unknown) => typeof value === 'string' && Number.isFinite(Date.parse(value))
// Display-only timestamp formatting; the raw value stays in each <time datetime>.
function when(value: string) {
  const moment = new Date(value)
  if (Number.isNaN(moment.getTime())) return value
  const pad = (part: number) => String(part).padStart(2, '0')
  return `${moment.getFullYear()}-${pad(moment.getMonth() + 1)}-${pad(moment.getDate())} ${pad(moment.getHours())}:${pad(moment.getMinutes())}`
}
function notification(value: any): value is Notification {
  return value && typeof value === 'object' && Object.keys(value).sort().join(',') === 'approval_id,approval_revision,approval_type,created_at,id,outcome,read_at,summary,type'
    && positive(value.id) && value.type === 'approval_result' && Object.hasOwn(labels, value.approval_type)
    && positive(value.approval_id) && positive(value.approval_revision) && ['approved', 'rejected'].includes(value.outcome)
    && typeof value.summary === 'string' && date(value.created_at) && (value.read_at === null || date(value.read_at))
}
function guard() { const epoch = generation, owner = props.ownerId; return () => alive && epoch === generation && owner === props.ownerId }
function reset() { generation++; pending.value = false; notifications.value = []; offset.value = 0; more.value = false; loading.value = false; loaded.value = false; void load() }
function refresh() { if (!pending.value) reset() }
function selectUnread(value: boolean) {
  if (value === unread.value || loading.value || pending.value) return
  unread.value = value
  reset()
}
async function load(page = 0) {
  if (!positive(props.ownerId) || loading.value || pending.value) return
  const current = guard(); loading.value = true; error.value = ''
  try {
    const response = await fetch(`/api/identity/notifications/?limit=20&offset=${page}${unread.value ? '&unread=true' : ''}`,
      { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(30_000) })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error('暂时无法读取，请重试')
    const data = await response.json()
    if (!current()) return
    if (!data || Object.keys(data).sort().join(',') !== 'has_next,limit,offset,results' || data.limit !== 20 || data.offset !== page
      || typeof data.has_next !== 'boolean' || !Array.isArray(data.results) || data.results.length > 20 || !data.results.every(notification)) throw new Error('返回记录不匹配，请刷新')
    if (new Set(data.results.map((row: Notification) => row.id)).size !== data.results.length) throw new Error('返回记录重复，请刷新')
    notifications.value = data.results
    offset.value = page; more.value = data.has_next; loaded.value = true
    if (unread.value || page === 0) emit('unread-changed', data.results.some((item: Notification) => !item.read_at))
  } catch (failure) { if (current()) error.value = failure instanceof Error ? failure.message : '读取失败，请重试' }
  finally { if (current()) loading.value = false }
}
async function markRead(row: Notification) {
  if (pending.value || loading.value || row.read_at !== null) return
  const current = guard(); pending.value = true; error.value = ''
  try {
    const headers = await props.getCsrf(current)
    if (!current()) return
    const response = await fetch(`/api/identity/notifications/${row.id}/`, { method: 'PUT', credentials: 'same-origin', signal: AbortSignal.timeout(30_000),
      headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ read: true }) })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error('已读状态未确认，请刷新')
    const data = await response.json()
    if (!current()) return
    if (!notification(data) || data.id !== row.id || data.approval_type !== row.approval_type || data.approval_id !== row.approval_id
      || data.approval_revision !== row.approval_revision || data.outcome !== row.outcome || data.read_at === null) throw new Error('通知回执不匹配')
    notifications.value = unread.value ? notifications.value.filter(item => item.id !== row.id) : notifications.value.map(item => item.id === row.id ? data : item)
    emit('unread-changed', notifications.value.some(item => !item.read_at) || more.value)
  } catch (failure) { if (current()) error.value = failure instanceof Error ? failure.message : '已读状态未确认' }
  finally { if (current()) pending.value = false }
}
watch(() => props.ownerId, reset, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; generation++ })
</script>

<template>
  <section class="workspace-inbox" aria-label="通知与提醒">
    <header class="ws-page-heading"><div><h1>通知与提醒</h1></div></header>
    <div class="ws-toolbar inbox-toolbar">
      <div class="ws-segmented inbox-filter" role="group" aria-label="通知筛选" :data-active-index="unread ? 1 : 0">
        <button type="button" :aria-pressed="!unread" :disabled="loading || pending" @click="selectUnread(false)">全部</button>
        <button type="button" :aria-pressed="unread" :disabled="loading || pending" @click="selectUnread(true)">未读</button>
      </div>
      <div class="ws-toolbar-actions"><button type="button" class="ws-icon-button" aria-label="刷新" title="刷新" :disabled="loading || pending" @click="refresh"><UiIcon name="refresh" /></button></div>
    </div>
    <p v-if="error" class="alert inbox-message" role="alert">{{ error }}</p>
    <section class="ws-table-panel inbox-panel" aria-label="最近通知">
      <div class="inbox-panel-head"><h2>最近通知</h2><span class="muted">按时间倒序</span></div>
      <LoadingPulse v-if="loading" label="正在读取…" />
      <p v-if="loaded && !loading && !notifications.length" class="muted ws-table-empty">暂无记录</p>
      <TransitionGroup v-if="loaded" tag="ol" name="inbox-row" class="inbox-notifications" @before-leave="makeClosingOverlayInert">
        <li v-for="row in notifications" :key="row.id"><article class="inbox-notification" :class="{ unread: !row.read_at }">
          <span class="inbox-avatar" aria-hidden="true"><UiIcon name="groups" /></span>
          <div class="inbox-notification-copy">
            <div class="inbox-notification-title"><h3>{{ row.summary }}</h3><time :datetime="row.created_at">{{ when(row.created_at) }}</time>
              <Transition name="inbox-dot"><span v-if="!row.read_at" class="inbox-dot" aria-hidden="true"></span></Transition>
            </div>
            <p class="muted">{{ labels[row.approval_type] }} #{{ row.approval_id }}</p>
          </div>
          <span v-if="row.read_at" class="muted inbox-read">已读</span><button v-else type="button" class="quiet inbox-mark" :disabled="loading || pending" @click="markRead(row)"><UiIcon name="check" />标为已读</button>
        </article></li>
      </TransitionGroup>
      <nav v-if="loaded" class="ws-table-footer" aria-label="记录分页"><span>第 {{ offset / 20 + 1 }} 页</span><span class="inbox-pages">
        <button type="button" class="quiet" :disabled="offset === 0 || loading || pending" @click="load(Math.max(0, offset - 20))">上一页</button><button type="button" class="quiet" :disabled="!more || loading || pending" @click="load(offset + 20)">下一页</button></span></nav>
    </section>
  </section>
</template>

<style scoped>
.workspace-inbox { min-width: 0; }
.inbox-toolbar { margin-top: 22px; }
.inbox-filter { font-size: 12px; }
.inbox-message { margin: 0 0 16px; }
.inbox-panel { padding-top: 22px; }
.inbox-panel-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 14px; }
.inbox-panel-head h2 { margin: 0; }
.inbox-panel-head .muted { font-size: 11px; }
.inbox-notifications { margin: 0 -24px; padding: 0; list-style: none; }
.inbox-notifications li + li { border-top: 1px solid var(--border); }
.inbox-notification { display: flex; align-items: flex-start; gap: 16px; padding: 20px 24px; transition: background-color .2s var(--ease-soft); }
.inbox-notification:hover { background: color-mix(in srgb, var(--surface2) 72%, transparent); }
.inbox-avatar { display: inline-grid; place-content: center; width: 38px; height: 38px; flex: 0 0 38px; border-radius: 12px; background: var(--primary-soft); color: var(--primary); }
.inbox-avatar :deep(.ws-icon) { width: 16px; height: 16px; }
.inbox-notification-copy { flex: 1; min-width: 0; }
.inbox-notification-title { display: flex; align-items: baseline; gap: 14px; }
.inbox-notification-title h3 { flex: 1; min-width: 0; margin: 0; font-size: 14px; font-weight: 600; overflow-wrap: anywhere; }
.inbox-notification-title time { color: var(--muted); font-size: 11px; white-space: nowrap; }
.inbox-dot { width: 8px; height: 8px; flex: none; align-self: center; border-radius: 50%; background: var(--primary); box-shadow: 0 0 0 3px var(--primary-soft); }
.inbox-dot-leave-active, .inbox-row-leave-active .inbox-dot { transition: scale 180ms var(--ease), opacity 180ms var(--ease); }
.inbox-dot-leave-to, .inbox-row-leave-to .inbox-dot { scale: 0; opacity: 0; }
.inbox-row-leave-active { transition: opacity 180ms var(--ease); pointer-events: none; }
.inbox-row-leave-to { opacity: 0; }
.inbox-notification-copy p { margin: 8px 0 0; }
.inbox-notification:not(.unread) .inbox-notification-title h3 { font-weight: 500; color: var(--muted); }
.inbox-read { align-self: center; flex: none; font-size: 11px; }
.inbox-mark { align-self: center; flex: none; gap: 6px; min-height: 30px; padding: 4px 10px; font-size: 11px; }
.inbox-mark :deep(.ws-icon) { width: 14px; height: 14px; }
.inbox-pages { display: flex; gap: 6px; }
.inbox-pages button { min-height: 30px; padding: 4px 10px; font-size: 11px; }
@media (max-width: 720px) {
  .inbox-notification { padding: 18px 16px; gap: 12px; }
  .inbox-notifications { margin: 0 -16px; }
}
@media (prefers-reduced-motion: reduce) {
  .inbox-dot-leave-active, .inbox-row-leave-active, .inbox-row-leave-active .inbox-dot { transition: none; }
}
</style>
