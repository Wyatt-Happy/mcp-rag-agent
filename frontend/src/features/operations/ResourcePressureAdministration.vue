<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { managementRequest } from '../administration/managementHttp'
import UiIcon from '../../ui/UiIcon.vue'

type Host = { host_id: string; hold_level: number; revision: number; sample_ok: boolean; observed_at: string
  sample_age_seconds: number; low_since: string | null; memory_available_bytes: number | null; memory_total_bytes: number | null }
type Change = { at: string; host_id: string; action: string; before: number | null; after: number | null
  automatic: boolean; administrator: boolean; reason: string }
type Status = { enabled: boolean; hosts: Host[]; recent: Change[] }

const props = defineProps<{ getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ 'identity-expired': [] }>()
const status = ref<Status | null>(null)
const reason = ref(''), error = ref(''), notice = ref(''), busy = ref(false)
let alive = true

const current = () => alive
const expired = () => emit('identity-expired')
const holdLabel = (level: number) => level === 0 ? '正常' : level >= 95 ? '已暂停全部新增处理' : level >= 90 ? '已暂停上传、生成和新建索引' : '已暂停解析与重建'
const gib = (value: number | null) => value === null ? '—' : `${(value / 2 ** 30).toFixed(1)} GB`
const time = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—'
// Display-only badge tone for the hold level.
const holdTone = (level: number) => level === 0 ? 'green' : level >= 90 ? 'red' : 'amber'
function changeLabel(row: Change) {
  if (row.administrator) return `管理员解除：${row.reason}`
  if (row.automatic) return '连续低压 5 分钟后自动解除'
  if (row.action === 'resume') return `手动解除：${row.reason}`
  return (row.after ?? 0) > (row.before ?? 0) ? '采样中断或压力升高，进入保护' : '保护等级下降'
}
async function refresh() {
  error.value = ''
  try { status.value = await managementRequest('/api/management/resource-pressure/', current, expired) as Status }
  catch (failure) { if (alive) error.value = failure instanceof Error ? failure.message : '读取失败' }
}
async function release(host: Host) {
  busy.value = true; error.value = ''; notice.value = ''
  try {
    const headers = await props.getCsrf()
    await managementRequest('/api/management/resource-pressure/release/', current, expired, {
      method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ host_id: host.host_id, expected_revision: host.revision, reason: reason.value.trim() }) })
    notice.value = '已解除。若资源确实紧张，下一次采样会重新进入保护。'
    reason.value = ''
    await refresh()
  } catch (failure) {
    if (alive) error.value = failure instanceof Error && failure.name === 'ManagementHTTP409'
      ? '状态已变化，已刷新，请确认后再解除。' : failure instanceof Error ? failure.message : '解除失败'
    if (alive) await refresh()
  } finally { if (alive) busy.value = false }
}
onMounted(refresh)
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <section class="resource-pressure" aria-label="资源保护">
    <p v-if="error" class="alert resource-pressure-message" role="alert">{{ error }}</p><p v-if="notice" class="notice resource-pressure-message" role="status">{{ notice }}</p>
    <div class="resource-pressure-layout">
      <div class="resource-pressure-main">
        <p v-if="status && !status.enabled" class="resource-pressure-card muted">资源保护未开启。</p>
        <section v-for="host in status?.hosts || []" :key="host.host_id" class="resource-pressure-card resource-pressure-host" :aria-label="`主机 ${host.host_id}`">
          <div class="resource-pressure-identity"><span class="resource-pressure-icon"><UiIcon name="server" /></span><div><h2>资源保护状态</h2><small>{{ host.host_id }}</small></div><span class="ws-badge" :class="holdTone(host.hold_level)">{{ host.hold_level === 0 ? '正常' : '保护中' }}</span></div>
          <dl class="resource-pressure-facts">
            <dt>主机</dt><dd>{{ host.host_id }}</dd>
            <dt>当前状态</dt><dd>{{ holdLabel(host.hold_level) }}</dd>
            <dt>最近采样</dt><dd>{{ time(host.observed_at) }}（{{ host.sample_age_seconds }} 秒前）</dd>
            <dt>可用内存</dt><dd>{{ gib(host.memory_available_bytes) }} / {{ gib(host.memory_total_bytes) }}</dd>
          </dl>
          <form v-if="host.hold_level > 0" class="resource-pressure-release" @submit.prevent="release(host)">
            <label>解除原因<input v-model="reason" maxlength="500" placeholder="例如：确认资源正常，服务重启后采样中断" /></label>
            <button type="submit" class="primary" :disabled="busy || !reason.trim()">立即解除</button>
          </form>
        </section>
        <section v-if="status?.recent.length" class="ws-table-panel" aria-labelledby="resource-pressure-changes-heading">
          <h2 id="resource-pressure-changes-heading" class="resource-pressure-table-title">保护记录</h2>
          <div class="ws-table-wrap"><table class="resource-pressure-changes">
            <thead><tr><th scope="col">时间</th><th scope="col">变化</th><th scope="col">说明</th></tr></thead>
            <tbody><tr v-for="row in status.recent" :key="row.at + row.host_id">
              <td class="ws-nowrap">{{ time(row.at) }}</td><td class="ws-nowrap">{{ row.before ?? '—' }} → {{ row.after ?? '—' }}</td><td>{{ changeLabel(row) }}</td>
            </tr></tbody>
          </table></div>
        </section>
      </div>
      <aside class="resource-pressure-card resource-pressure-aside" aria-labelledby="resource-pressure-rule-heading">
        <div class="resource-pressure-heading"><h2 id="resource-pressure-rule-heading">保护规则</h2><button type="button" class="ws-icon-button" aria-label="刷新" title="刷新" :disabled="busy" @click="refresh"><UiIcon name="refresh" /></button></div>
        <p class="muted">系统每 10 秒采样一次内存、磁盘和任务队列；资源紧张或采样中断时自动暂停新增处理，连续低压 5 分钟后自动解除。确认资源正常时，可在这里立即解除，解除会记入审计。</p>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.resource-pressure { min-width: 0; }
.resource-pressure-message { margin: 0 0 16px; }
.resource-pressure-layout { display: grid; grid-template-columns: minmax(0, 1fr) 310px; gap: 24px; align-items: start; }
.resource-pressure-main { display: grid; gap: 20px; min-width: 0; }
.resource-pressure-card { margin: 0; padding: 22px 24px; border-radius: 20px; background: var(--surface-elevated); backdrop-filter: blur(18px) saturate(1.3); -webkit-backdrop-filter: blur(18px) saturate(1.3); border: 1px solid var(--border); box-shadow: var(--mra-shadow-card); }
.resource-pressure-identity { display: flex; align-items: center; gap: 14px; }
.resource-pressure-identity > div { flex: 1; min-width: 0; }
.resource-pressure-identity h2 { margin: 0; }
.resource-pressure-identity small { display: block; color: var(--muted); font-size: 11px; }
.resource-pressure-icon { display: inline-grid; place-content: center; width: 36px; height: 36px; flex: none; border-radius: 50%; background: var(--surface2); color: var(--muted); }
.resource-pressure-icon .ws-icon { width: 17px; height: 17px; }
.resource-pressure-facts { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 14px 18px; margin: 18px 0 0; padding-top: 18px; border-top: 1px solid var(--border); font-size: 12px; }
.resource-pressure-facts dt { color: var(--muted); }
.resource-pressure-facts dd { margin: 0; text-align: right; }
.resource-pressure-release { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 12px; margin-top: 20px; padding-top: 18px; border-top: 1px solid var(--border); }
.resource-pressure-release label { display: grid; flex: 1 1 280px; gap: 8px; font-size: 11px; }
.resource-pressure-release input { box-sizing: border-box; width: 100%; font-size: 13px; }
.resource-pressure-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.resource-pressure-heading h2 { margin: 0; }
.resource-pressure-aside p { margin: 14px 0 0; }
.resource-pressure-table-title { margin: 4px 0 8px; }
@media (max-width: 1080px) { .resource-pressure-layout { grid-template-columns: 1fr; } }
</style>
