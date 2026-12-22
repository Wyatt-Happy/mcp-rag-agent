<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { managementRequest } from '../administration/managementHttp'
import UiIcon from '../../ui/UiIcon.vue'

type Run = { id: number; version_id: number; document_name: string; model: string; status: string; error: string
  chunks: number; entities: number; aliases: number; relations: number; dropped: number
  started_at: string; finished_at: string | null }
type Status = { model: { profile_id: number; model: string } | null; nightly_enabled: boolean; machine_ready: boolean
  schedule: string; window_open: boolean; pending_versions: number | null; recent: Run[]
  linking: { id: number; model: string; status: string; merged: number; error: string; finished_at: string | null }[] }

const props = defineProps<{ getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ 'identity-expired': [] }>()
const status = ref<Status | null>(null)
const error = ref(''), notice = ref(''), busy = ref(false), reading = ref(false)
const labels: Record<string, string> = { running: '进行中', succeeded: '已完成', failed: '失败', superseded: '已被新抽取取代',
  paused: '已暂停', cancelled: '已取消' }
const errors: Record<string, string> = { invalid_model_response: '模型输出格式不符', model_unavailable: '模型暂不可用',
  source_changed: '文件在抽取期间已变化', source_deleted: '原件已删除', operator_cancelled: '已手动取消',
  quiet_window_closed: '等待夜间续跑', graph_stopped: '等待夜间续跑', foreground_busy: '优先处理问答',
  foreground_unknown: '等待确认问答状态' }
// Display-only badge tones for run states.
const tones: Record<string, string> = { running: 'blue', succeeded: 'green', failed: 'red', superseded: '', paused: 'amber' }
let alive = true
let timer: number | null = null, transport: AbortController | null = null
let unchangedPolls = 0, lastProjection = '', queuedReads = 0

const current = () => alive
const expired = () => emit('identity-expired')
function pause() {
  if (timer !== null) window.clearTimeout(timer); timer = null
  transport?.abort(); transport = null; reading.value = false
}
async function refresh(automatic = false) {
  if (!alive || reading.value || document.visibilityState === 'hidden') return
  if (timer !== null) window.clearTimeout(timer); timer = null
  const controller = new AbortController(); transport = controller; reading.value = true
  const isCurrent = () => alive && transport === controller && !controller.signal.aborted
  error.value = ''
  try {
    const data = await managementRequest('/api/management/graph-sync/', isCurrent, expired,
      { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(60_000)]) }) as Status
    status.value = data
    const projection = JSON.stringify(data)
    unchangedPolls = automatic && projection === lastProjection ? Math.min(unchangedPolls + 1, 3) : 0
    lastProjection = projection
    const active = data.recent.some(row => row.status === 'running') || data.linking.some(row => row.status === 'running')
    queuedReads = active ? 0 : Math.max(0, queuedReads - 1)
    if (active || queuedReads) timer = window.setTimeout(() => { timer = null; void refresh(true) }, Math.min(30_000, 4_000 * 2 ** unchangedPolls))
  } catch (failure) { if (isCurrent()) error.value = failure instanceof Error ? failure.message : '读取失败' }
  finally { if (transport === controller) { transport = null; reading.value = false } }
}
async function run() {
  busy.value = true; error.value = ''; notice.value = ''
  try {
    const headers = await props.getCsrf()
    const result = await managementRequest('/api/management/graph-sync/run/', current, expired,
      { method: 'POST', headers }, [202]) as { status: string }
    if (!alive) return
    notice.value = result.status === 'deferred' ? '当前不在夜间运行时段。' : '已提交抽取任务，最多处理 5 个文件。'
    queuedReads = result.status === 'deferred' ? 0 : 4
    pause()
    await refresh()
  } catch (failure) {
    if (alive) error.value = failure instanceof Error && failure.name === 'ManagementHTTP409'
      ? '请先在「模型配置」启用图谱抽取模型，并由运维开通抽取机器身份。' : failure instanceof Error ? failure.message : '启动失败'
  } finally { if (alive) busy.value = false }
}
function time(value: string | null) { return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—' }
function focus() { void refresh() }
function visibility() { if (document.visibilityState === 'hidden') pause(); else focus() }
onMounted(() => { void refresh(); document.addEventListener('visibilitychange', visibility); window.addEventListener('focus', focus) })
onBeforeUnmount(() => { alive = false; pause(); document.removeEventListener('visibilitychange', visibility); window.removeEventListener('focus', focus) })
</script>

<template>
  <section class="graph-sync" aria-label="图谱同步">
    <p v-if="error" class="alert graph-sync-message" role="alert">{{ error }}</p><p v-if="notice" class="notice graph-sync-message" role="status">{{ notice }}</p>
    <div class="graph-sync-layout">
      <div class="graph-sync-main">
        <section class="graph-sync-card" aria-labelledby="graph-sync-status-heading">
          <div class="graph-sync-identity"><span class="graph-sync-icon"><UiIcon name="graph" /></span><div><h2 id="graph-sync-status-heading">图谱同步状态</h2><small>文件发布 → 图谱抽取 → 每晚合并重复实体</small></div></div>
          <p class="muted graph-sync-note">图谱仅在北京时间 22:00 至次日 06:00 运行，白天暂停并保留已核验的批次。抽取时文件内容会发送到已配置的图谱模型。</p>
          <dl v-if="status" class="graph-sync-facts">
            <dt>图谱抽取模型</dt><dd><span class="ws-badge" :class="status.model ? 'green' : 'amber'">{{ status.model ? status.model.model : '未启用' }}</span></dd>
            <dt>每晚自动运行</dt><dd>{{ status.nightly_enabled ? '已开启' : '未开启' }}{{ status.machine_ready ? '' : '（抽取机器身份未开通）' }}</dd>
          </dl>
        </section>
        <section class="ws-table-panel graph-sync-records" aria-labelledby="graph-sync-records-heading">
          <h2 id="graph-sync-records-heading">任务记录</h2>
          <div v-if="status?.recent.length" class="ws-table-wrap"><table class="graph-sync-runs">
            <thead><tr><th scope="col">文件</th><th scope="col">状态</th><th scope="col">实体</th><th scope="col">别名</th><th scope="col">关系</th><th scope="col">完成时间</th></tr></thead>
            <tbody><tr v-for="row in status.recent" :key="row.id">
              <td class="graph-sync-doc">{{ row.document_name }}</td>
              <td class="graph-sync-status-cell"><span class="ws-badge" :class="tones[row.status] || ''">{{ labels[row.status] || row.status }}</span><small v-if="row.error" class="graph-sync-error">{{ errors[row.error] || row.error }}</small></td>
              <td class="ws-nowrap">{{ row.entities }}</td><td class="ws-nowrap">{{ row.aliases }}</td><td class="ws-nowrap">{{ row.relations }}</td><td class="ws-nowrap">{{ time(row.finished_at) }}</td>
            </tr></tbody>
          </table></div>
          <p v-else-if="status" class="muted ws-table-empty">还没有抽取记录。</p>
        </section>
      </div>
      <aside class="graph-sync-card graph-sync-aside" aria-labelledby="graph-sync-summary-heading">
        <div class="graph-sync-heading"><h2 id="graph-sync-summary-heading">执行概况</h2><button type="button" class="ws-icon-button" aria-label="刷新" title="刷新" :disabled="busy || reading" @click="refresh()"><UiIcon name="refresh" /></button></div>
        <dl v-if="status" class="graph-sync-facts">
          <dt>待抽取文件</dt><dd>{{ status.pending_versions ?? '—' }}</dd>
          <dt>运行时段</dt><dd>{{ status.schedule }}</dd>
          <dt>最近别名链接</dt><dd>{{ status.linking[0] ? `${labels[status.linking[0].status] || status.linking[0].status} · 合并 ${status.linking[0].merged} 个重复实体 · ${time(status.linking[0].finished_at)}` : '尚未运行' }}</dd>
        </dl>
        <div class="graph-sync-run"><button type="button" class="primary" :disabled="busy || !status?.model || !status?.machine_ready || !status.window_open" @click="run">立即运行</button></div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.graph-sync { min-width: 0; }
.graph-sync-message { margin: 0 0 16px; }
.graph-sync-layout { display: grid; grid-template-columns: minmax(0, 1fr) 310px; gap: 24px; align-items: start; }
.graph-sync-main { display: grid; gap: 20px; min-width: 0; }
.graph-sync-card { padding: 22px 24px; border-radius: 20px; background: var(--surface-elevated); backdrop-filter: blur(18px) saturate(1.3); -webkit-backdrop-filter: blur(18px) saturate(1.3); border: 1px solid var(--border); box-shadow: var(--mra-shadow-card); }
.graph-sync-identity { display: flex; align-items: center; gap: 14px; }
.graph-sync-identity h2 { margin: 0; }
.graph-sync-identity small { display: block; color: var(--muted); font-size: 11px; }
.graph-sync-icon { display: inline-grid; place-content: center; width: 36px; height: 36px; flex: none; border-radius: 50%; background: var(--surface2); color: var(--muted); }
.graph-sync-icon .ws-icon { width: 17px; height: 17px; }
.graph-sync-note { margin: 16px 0 0; }
.graph-sync-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.graph-sync-heading h2 { margin: 0; }
.graph-sync-facts { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 12px 18px; margin: 16px 0 0; padding-top: 16px; border-top: 1px solid var(--border); font-size: 12px; }
.graph-sync-facts dt { color: var(--muted); }
.graph-sync-facts dd { margin: 0; text-align: right; }
.graph-sync-records h2 { margin: 4px 0 8px; }
.graph-sync-doc { min-width: 180px; }
.graph-sync-status-cell { white-space: nowrap; }
.graph-sync-error { display: block; margin-top: 4px; color: var(--muted); font-size: 11px; white-space: nowrap; }
.graph-sync-run { margin-top: 18px; padding-top: 16px; border-top: 1px solid var(--border); }
.graph-sync-run button { width: 100%; }
@media (max-width: 1080px) { .graph-sync-layout { grid-template-columns: 1fr; } }
</style>
