<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import { managementRequest, message, type ManagementProps } from './managementHttp'
import { backupCheckLabels, backupCodeLabel, backupPathLabels, backupStateLabels, isBackupState, normalizeBackupTarget, type BackupState } from './backupState'
import UiIcon from '../../ui/UiIcon.vue'

// Display-only badge tones for the prototype's status chips.
const stateTones: Record<string, string> = { disabled: '', stopping: 'amber', not_ready: 'amber', scheduled: 'blue', running: 'blue', succeeded: 'green', failed: 'red' }
const pathTones: Record<string, string> = { available: 'green', missing: 'red', unavailable: 'amber' }
const checkTones: Record<string, string> = { passed: 'green', blocked: 'amber', failed: 'red' }

const props = defineProps<ManagementProps>()
const emit = defineEmits<{ 'identity-expired': [] }>()
const state = ref<BackupState | null>(null), loading = ref(false), pending = ref(false), stale = ref(false), error = ref(''), notice = ref('')
const profileId = ref(''), targetRoot = ref(''), reason = ref(''), action = ref<'save' | 'enable' | 'disable' | null>(null)
const dialog = ref<HTMLDialogElement | null>(null)
const pathOffset = ref(0)
let alive = true, generation = 0, actionGeneration = 0
const normalizedTarget = computed(() => normalizeBackupTarget(targetRoot.value))
const dirty = computed(() => !!state.value && (profileId.value !== state.value.configuration.profile_id || normalizedTarget.value !== state.value.configuration.target_root))
const sourcePaths = computed(() => state.value?.source.paths.slice(pathOffset.value, pathOffset.value + 50) || [])
const targetLabel = computed(() => state.value?.profiles.find(profile => profile.id === (action.value === 'save' ? profileId.value : state.value?.configuration.profile_id))?.label || '未确认')
const canEnable = computed(() => !!state.value && !state.value.enabled && state.value.readiness.ready && state.value.source.ready && state.value.probe?.status === 'passed' && !dirty.value && !stale.value)
function guard() { const epoch = generation, owner = props.ownerId; return () => alive && epoch === generation && owner === props.ownerId }
function accept(data: unknown) {
  if (!isBackupState(data)) throw new Error('备份状态回执不完整，请重新读取；不会自动重试操作')
  state.value = data; profileId.value = data.configuration.profile_id; targetRoot.value = data.configuration.target_root; pathOffset.value = 0; stale.value = false
}
async function request(path: string, current: () => boolean, body?: unknown, method = 'POST') {
  const headers = body === undefined ? {} : await props.getCsrf(current)
  if (!current()) throw new Error('操作已取消')
  return managementRequest(`/api/management/backups/${path}`, current, () => emit('identity-expired'), body === undefined ? {} : {
    method, headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
}
async function load() {
  if (loading.value || pending.value) return
  close()
  const current = guard(); loading.value = true; error.value = ''
  try { const data = await request('', current); if (current()) accept(data) }
  catch (failure) { if (current()) { error.value = message(failure); stale.value = true } }
  finally { if (current()) loading.value = false }
}
function close() {
  if (pending.value) { stale.value = true; notice.value = '提交结果待确认，请重新读取备份状态；不会自动重试。' }
  actionGeneration++; action.value = null; reason.value = ''; dialog.value?.close()
}
const backdrop = dialogBackdrop(close)
async function confirm(value: 'save' | 'enable' | 'disable') {
  if (!state.value || loading.value || pending.value || stale.value || value === 'enable' && !canEnable.value
      || value === 'save' && (!profileId.value || !normalizedTarget.value || !dirty.value)) return
  close(); action.value = value; error.value = ''
  const current = guard(), epoch = actionGeneration; await nextTick()
  if (current() && epoch === actionGeneration) dialog.value?.showModal()
}
async function submit() {
  const before = state.value, selected = action.value
  if (!before || !selected || pending.value || stale.value || !reason.value.trim() || selected === 'enable' && !canEnable.value) return
  const scope = guard(), epoch = actionGeneration, current = () => scope() && epoch === actionGeneration && action.value === selected
  const requestedProfile = profileId.value, requestedTarget = normalizedTarget.value
  if (selected === 'save' && (!requestedProfile || !requestedTarget || !dirty.value)) return
  const payload = selected === 'save'
    ? { profile_id: requestedProfile, target_root: requestedTarget, expected_revision: before.revision, reason: reason.value.trim() }
    : { enabled: selected === 'enable', expected_revision: before.revision, reason: reason.value.trim() }
  pending.value = true; error.value = ''; notice.value = ''
  try {
    const data = await request(selected === 'save' ? '' : 'enabled/', current, payload, selected === 'save' ? 'PUT' : 'POST')
    if (!current()) return
    if (!isBackupState(data) || data.revision !== before.revision + 1
        || selected === 'save' && (data.enabled || data.probe !== null || data.configuration.profile_id !== requestedProfile || data.configuration.target_root !== requestedTarget)
        || selected !== 'save' && (data.enabled !== (selected === 'enable') || data.configuration.profile_id !== before.configuration.profile_id
          || data.configuration.target_root !== before.configuration.target_root)) throw new Error('备份操作回执不匹配，请重新读取状态')
    accept(data); pending.value = false; close()
    notice.value = selected === 'save' ? '已保存禁用配置，请重新检测。' : selected === 'enable' ? '已允许五小时备份计划；尚不代表异地提交或恢复验证成功。' : '已关闭新备份计划；在途作业按安全检查点收束，已有备份保留。'
  } catch (failure) { if (current()) { error.value = `${message(failure)}。启用失败时请重新检测并查看逐项结果。`; stale.value = true } }
  finally { if (scope()) pending.value = false }
}
async function probe() {
  const before = state.value
  if (!before || loading.value || pending.value || stale.value || dirty.value || !before.configuration.profile_id || !before.configuration.target_root) return
  const current = guard(); pending.value = true; error.value = ''; notice.value = ''
  try {
    const data = await request('probe/', current, { expected_revision: before.revision })
    if (!current()) return
    if (!isBackupState(data) || data.revision !== before.revision || data.enabled !== before.enabled
        || data.configuration.profile_id !== before.configuration.profile_id || data.configuration.target_root !== before.configuration.target_root || !data.probe) throw new Error('检测回执与当前配置不一致，请重新读取')
    accept(data); notice.value = data.probe.status === 'passed' ? '本次检测通过，尚未生成或提交备份。' : '检测未全部通过，不能开启备份。'
  } catch (failure) { if (current()) { error.value = message(failure); stale.value = true } }
  finally { if (current()) pending.value = false }
}
const formatDate = (value: string | null) => value ? new Date(value).toLocaleString() : '暂无'
watch(() => props.ownerId, () => { generation++; close(); state.value = null; profileId.value = ''; targetRoot.value = ''; loading.value = false; pending.value = false; stale.value = false; notice.value = ''; void load() }, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; generation++; close() })
</script>

<template>
  <section class="backup-administration" aria-labelledby="backup-heading">
    <h1 id="backup-heading" class="ws-sr-only">容灾与备份</h1>
    <div class="ws-toolbar backup-toolbar">
      <p class="backup-status">
        <template v-if="state"><span class="ws-badge" :class="stateTones[state.state]">{{ backupStateLabels[state.state] }}</span><span>计划{{ state.enabled ? '已启用' : '已关闭' }}</span></template>
        <span v-else class="muted">每 5 小时一致代次备份状态</span>
      </p>
      <div class="ws-toolbar-actions">
        <button type="button" class="ws-icon-button backup-refresh" aria-label="刷新" title="刷新" :disabled="loading || pending" @click="load"><UiIcon name="refresh" /></button>
        <template v-if="state">
          <button v-if="!state.enabled" type="button" class="primary" :disabled="loading || pending || !canEnable" @click="confirm('enable')">开启五小时备份</button>
          <button v-else type="button" :disabled="loading || pending || stale" @click="confirm('disable')">关闭备份计划</button>
        </template>
      </div>
    </div>
    <p class="muted backup-intro">备份计划每5小时生成并推送一致数据代次。关闭不影响上传、共享或问答，也不会删除已有备份。</p>
    <LoadingPulse v-if="loading" label="正在读取备份状态…" /><p v-if="error" class="alert backup-message" role="alert">{{ error }}</p><p v-if="notice" class="notice backup-message" role="status">{{ notice }}</p>
    <template v-if="state">
      <div class="backup-grid">
        <fieldset class="backup-card" :disabled="loading || pending || stale"><legend>容灾服务器连接配置</legend>
          <label>受控服务器<select v-model="profileId"><option value="">请选择已由运维配置的服务器</option><option v-for="profile in state.profiles" :key="profile.id" :value="profile.id">{{ profile.label }}</option></select></label>
          <p v-if="!state.profiles.length" class="muted">尚无受控服务器配置，请由运维配置连接身份与允许存储范围。</p>
          <label>接收端备份存储目录<input v-model="targetRoot" class="backup-path" maxlength="1024" placeholder="服务器上已存在的绝对目录"></label>
          <p v-if="targetRoot.trim() && !normalizedTarget" class="alert">请输入有效的 POSIX 绝对目录，不使用根目录、点路径或反斜杠。</p>
          <div class="backup-card-footer"><p class="muted">修改连接或目录后须重新检测。保存配置将关闭计划；不会自动创建目录。</p>
            <button type="button" :disabled="!dirty || !profileId || !normalizedTarget" @click="confirm('save')">保存禁用配置</button></div>
        </fieldset>
        <section class="backup-card" aria-labelledby="backup-source-heading"><h2 id="backup-source-heading">核心数据来源与本地封存目录</h2>
          <dl class="backup-facts">
            <dt>来源身份</dt><dd>{{ state.source.source_id || '未确认' }}</dd>
            <dt>数据库</dt><dd>{{ state.source.database_engine || '未确认' }}</dd>
            <dt>当前可计算基线</dt><dd>{{ state.source.baseline_bytes.toLocaleString() }} 字节</dd>
            <dt>源材料</dt><dd><span class="ws-badge" :class="state.source.ready ? 'green' : 'amber'">{{ state.source.ready ? '源材料已就绪' : backupCodeLabel(state.source.code) }}</span></dd>
          </dl>
          <ul v-if="sourcePaths.length" class="backup-paths"><li v-for="(path, index) in sourcePaths" :key="`${path.kind}:${pathOffset + index}`"><UiIcon :name="path.kind === 'database' ? 'server' : path.kind === 'originals' ? 'file' : 'folder'" /><span class="backup-path-copy"><strong>{{ backupPathLabels[path.kind] }}</strong><span class="backup-path">{{ path.path }}</span></span><span class="ws-badge" :class="pathTones[path.status]">{{ path.status === 'available' ? '可用' : path.status === 'missing' ? '缺失' : '不可确认' }}</span></li></ul>
          <nav v-if="state.source.paths.length > 50" class="ws-table-footer" aria-label="源位置列表分页"><span>第 {{ pathOffset / 50 + 1 }} 页，共 {{ state.source.paths.length.toLocaleString() }} 项</span><span class="backup-pager"><button type="button" class="quiet" :disabled="pathOffset === 0" @click="pathOffset -= 50">上一页</button><button type="button" class="quiet" :disabled="pathOffset + 50 >= state.source.paths.length" @click="pathOffset += 50">下一页</button></span></nav>
        </section>
        <section class="backup-card" aria-labelledby="backup-probe-heading"><div class="backup-card-heading"><h2 id="backup-probe-heading">检测结果</h2>
          <button type="button" :disabled="loading || pending || stale || dirty || !state.configuration.profile_id || !state.configuration.target_root" @click="probe">{{ pending && !action ? '正在检测…' : '检测连接与存储位置' }}</button></div>
          <template v-if="state.probe"><p class="backup-probe-summary"><span class="ws-badge" :class="state.probe.status === 'passed' ? 'green' : 'red'">{{ state.probe.status === 'passed' ? '检测通过' : '检测未通过' }}</span><span class="muted">{{ formatDate(state.probe.checked_at) }}</span></p>
            <ul class="backup-checks"><li v-for="check in state.probe.checks" :key="check.name"><span>{{ backupCheckLabels[check.name] }}</span><span class="backup-check-result"><span v-if="check.status !== 'passed'" class="muted">{{ backupCodeLabel(check.code) }}</span><span class="ws-badge" :class="checkTones[check.status]">{{ check.status === 'passed' ? '通过' : check.status === 'blocked' ? '尚不能检查' : '失败' }}</span></span></li></ul>
          </template><p v-else class="muted">当前配置尚无有效检测结果。</p>
          <p v-if="!state.readiness.ready" class="backup-readiness">{{ backupCodeLabel(state.readiness.code) }}</p>
          <p class="muted backup-card-note">检测只检查备份条件，不复制业务数据，不自动开启计划或接管服务。</p>
        </section>
        <section class="backup-card" aria-labelledby="backup-enable-heading"><h2 id="backup-enable-heading">备份计划</h2>
          <dl class="backup-facts"><dt>执行间隔</dt><dd>每 5 小时</dd><dt>下次计划</dt><dd>{{ formatDate(state.schedule.next_due_at) }}</dd><dt>最近本地封存</dt><dd>{{ formatDate(state.schedule.last_local_at) }}</dd>
            <dt>最近异地提交</dt><dd>{{ formatDate(state.schedule.last_remote_at) }}</dd><dt>最后异地共同恢复点</dt><dd>{{ formatDate(state.schedule.last_remote_recovery_point_at) }}</dd>
            <dt>该恢复点距读取时年龄</dt><dd>{{ state.schedule.recovery_point_age_seconds === null ? '未知' : `${state.schedule.recovery_point_age_seconds.toLocaleString()} 秒` }}</dd>
            <dt>最近失败</dt><dd>{{ backupCodeLabel(state.schedule.last_failure_code) }}</dd></dl>
          <p class="muted backup-card-note">恢复验证独立进行；本页的启用、检测或异地提交状态均不表示恢复演练通过。</p>
        </section>
      </div>
    </template>
    <dialog v-if="action && state" ref="dialog" class="backup-dialog" aria-labelledby="backup-confirm-heading" @cancel.prevent="close" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
      <h2 id="backup-confirm-heading">{{ action === 'save' ? '保存禁用配置' : action === 'enable' ? '开启备份计划' : '关闭备份计划' }}</h2>
      <dl class="backup-facts"><dt>服务器</dt><dd>{{ targetLabel }}</dd><dt>目录</dt><dd class="backup-path">{{ action === 'save' ? normalizedTarget : state.configuration.target_root }}</dd></dl>
      <p v-if="action === 'enable'" class="muted">提交前会重新检测当前连接和目录。成功后只启用计划，不自动恢复或切换主站。</p>
      <p v-else-if="action === 'disable'" class="muted">禁止新作业及旧排队作业开始；在途作业会在安全检查点收束，既有备份保留。</p>
      <form @submit.prevent="submit"><label>操作原因<textarea v-model="reason" required maxlength="500" :disabled="pending || stale"></textarea></label><div class="backup-dialog-actions"><button type="submit" class="primary" :disabled="pending || stale || !reason.trim()">{{ pending ? '正在提交…' : '确认' }}</button></div></form>
      <p v-if="error" class="alert" role="alert">{{ error }}</p>
    </dialog>
  </section>
</template>
<style scoped>
.backup-administration { overflow-wrap: anywhere; }
.backup-toolbar { margin-bottom: 8px; }
.backup-status { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin: 0; font-size: 13px; }
.backup-intro { margin: 0 0 20px; }
.backup-message { margin: 0 0 16px; }
.backup-refresh { border: 1px solid var(--border); background: var(--surface); }
.backup-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px; align-items: start; }
.backup-card { min-width: 0; margin: 0; padding: 22px 24px; border: 1px solid var(--border); border-radius: 16px; background: var(--surface); box-shadow: var(--mra-shadow-card); }
fieldset.backup-card { display: grid; gap: 16px; }
.backup-card h2, .backup-card legend { margin: 0 0 4px; padding: 0; color: var(--text); font-size: 15px; font-weight: 600; }
fieldset.backup-card legend { float: left; width: 100%; margin-bottom: 0; }
.backup-card-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 14px; }
.backup-card-heading h2 { margin: 0; }
.backup-card p { margin: 0; }
.backup-card label { display: grid; gap: 8px; font-size: 11px; }
.backup-card input, .backup-card select, .backup-dialog textarea { box-sizing: border-box; width: 100%; font-size: 13px; }
.backup-card-footer { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 14px; padding-top: 18px; border-top: 1px solid var(--border); }
.backup-card-footer p { flex: 1 1 200px; }
.backup-card .backup-card-note { margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--border); }
.backup-path { overflow-wrap: anywhere; font-family: ui-monospace, monospace; }
.backup-facts { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 12px 18px; margin: 14px 0 0; font-size: 12px; }
.backup-facts dt { color: var(--muted); }
.backup-facts dd { margin: 0; text-align: right; }
.backup-paths, .backup-checks { display: grid; gap: 2px; margin: 18px 0 0; padding: 14px 0 0; list-style: none; border-top: 1px solid var(--border); }
.backup-paths li { display: flex; align-items: center; gap: 12px; padding: 8px 0; font-size: 12px; }
.backup-paths .ws-icon { width: 17px; height: 17px; color: var(--muted); }
.backup-path-copy { display: grid; flex: 1; min-width: 0; gap: 2px; }
.backup-path-copy strong { font-weight: 500; }
.backup-path-copy .backup-path { color: var(--muted); font-size: 11px; }
.backup-pager { display: flex; gap: 8px; }
.backup-probe-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.backup-checks li { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 7px 0; font-size: 12px; }
.backup-check-result { display: inline-flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 8px; }
.backup-card .backup-readiness { margin-top: 14px; color: var(--amber); font-size: 12px; }
.backup-administration .backup-dialog { width: min(90vw, 520px); max-height: 85vh; overflow: auto; padding: 28px; border: 0; border-radius: 14px; color: var(--text); background: var(--surface); box-shadow: var(--mra-shadow-dialog); }
.backup-dialog::backdrop { background: rgb(23 32 42 / 16%); }
.backup-dialog h2 { margin: 0; font-size: 17px; }
.backup-dialog > p { margin: 14px 0 0; }
.backup-dialog form label { display: grid; gap: 8px; margin: 18px 0 0; font-size: 11px; }
.backup-dialog textarea { min-height: 96px; resize: vertical; }
.backup-dialog-actions { display: flex; justify-content: flex-end; margin-top: 16px; }
@media (max-width: 900px) { .backup-grid { grid-template-columns: 1fr; } }
@media (max-width: 540px) { .backup-facts { grid-template-columns: 1fr; gap: 2px; } .backup-facts dd { margin-bottom: 8px; text-align: left; } }
</style>
