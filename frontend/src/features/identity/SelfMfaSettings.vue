<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import UiIcon from '../../ui/UiIcon.vue'
type MfaState = { enabled: boolean; revision: number; pending_expires_at: string | null }
type Candidate = { revision: number; secret: string; provisioning_uri: string; expires_at: string }
type Action = 'enroll' | 'rebind' | 'disable' | 'codes'
const props = defineProps<{ ownerId: number; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ 'identity-expired': []; 'security-changed': []; state: [enabled: boolean | null] }>()
const state = ref<MfaState | null>(null), loading = ref(false), pending = ref(false), error = ref(''), notice = ref(''), stale = ref(false)
const dialog = ref<HTMLDialogElement | null>(null), action = ref<Action>('enroll'), stage = ref<'authorize' | 'candidate' | 'recovery'>('authorize')
const visible = ref(false), password = ref(''), factor = ref(''), code = ref(''), candidate = ref<Candidate | null>(null), recoveryCodes = ref<string[]>([])
const copiedKey = ref('')
let copyTimer: ReturnType<typeof setTimeout> | undefined
async function copyText(value: string, key: string) {
  try {
    await navigator.clipboard.writeText(value)
    copiedKey.value = key
    if (copyTimer !== undefined) clearTimeout(copyTimer)
    copyTimer = setTimeout(() => { copiedKey.value = '' }, 2000)
    ;(copyTimer as { unref?: () => void } | null)?.unref?.()
  } catch { /* ignore clipboard refusal */ }
}
let alive = true, generation = 0, actionGeneration = 0
const positive = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value > 0
const date = (value: unknown): value is string => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value))
function exact(value: unknown, keys: string[]): value is Record<string, unknown> { return !!value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === keys.length && keys.every(key => Object.prototype.hasOwnProperty.call(value, key)) }
function guard() { const epoch = generation, owner = props.ownerId; return () => alive && epoch === generation && owner === props.ownerId }
function clearSecrets() { password.value = ''; factor.value = ''; code.value = ''; candidate.value = null; recoveryCodes.value = [] }
function unknownResult() { stale.value = true; emit('state', null); notice.value = '安全设置的提交结果需刷新确认，不会自动重试。' }
function close(notify = true) { if (pending.value && notify) unknownResult(); actionGeneration++; visible.value = false; clearSecrets(); dialog.value?.close() }
const backdrop = dialogBackdrop(close)
async function request(path: string, current: () => boolean, body?: unknown): Promise<unknown> {
  const headers = body === undefined ? {} : await props.getCsrf(current)
  if (!current()) throw new Error('操作已取消')
  const response = await fetch(`/api/identity/mfa/${path}`, { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(30_000),
    ...(body === undefined ? {} : { method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) })
  if (!current()) throw new Error('操作已取消')
  if (response.status === 401) emit('identity-expired')
  if (response.status !== 200) {
    const failure = new Error(response.status === 429 ? '验证失败次数过多，请稍后重试'
      : response.status === 400 ? '密码或验证码未通过验证，请检查后重试'
      : response.status === 409 ? '安全状态已变化或验证已过期，请重新读取后操作'
      : '安全设置结果未确认，请刷新后确认当前状态')
    failure.name = `MfaHTTP${response.status}`; throw failure
  }
  const data: unknown = await response.json(); if (!current()) throw new Error('操作已取消'); return data
}
async function load() {
  if (loading.value || pending.value) return
  close()
  const current = guard(); loading.value = true; error.value = ''
  try {
    const data = await request('', current)
    if (!current()) return
    if (!exact(data, ['enabled', 'revision', 'pending_expires_at']) || typeof data.enabled !== 'boolean' || !positive(data.revision)
      || !(data.pending_expires_at === null || date(data.pending_expires_at))) throw new Error('无法确认当前安全设置，请刷新')
    state.value = data as MfaState; stale.value = false; emit('state', data.enabled)
  } catch (failure) { if (current()) { error.value = failure instanceof Error ? failure.message : '安全设置读取失败'; state.value = null; stale.value = true; emit('state', null) } }
  finally { if (current()) loading.value = false }
}
async function open(value: Action) {
  if (loading.value || pending.value || stale.value || !state.value || (value === 'enroll' ? state.value.enabled : !state.value.enabled)) return
  close(); action.value = value; stage.value = 'authorize'; visible.value = true; error.value = ''
  const current = guard(), epoch = actionGeneration; await nextTick()
  if (current() && epoch === actionGeneration) dialog.value?.showModal()
}
function acceptCodes(data: unknown, previousRevision: number) {
  if (!exact(data, ['enabled', 'revision', 'recovery_codes']) || data.enabled !== true || data.revision !== previousRevision + 1 || !positive(data.revision)
    || !Array.isArray(data.recovery_codes) || data.recovery_codes.length !== 10 || !data.recovery_codes.every(value => typeof value === 'string' && /^[A-Za-z0-9_-]{32}$/.test(value))
    || new Set(data.recovery_codes).size !== 10) throw new Error('恢复码回执未确认，请重新读取安全状态；不会重复提交')
  state.value = { enabled: true, revision: data.revision, pending_expires_at: null }; clearSecrets(); recoveryCodes.value = data.recovery_codes as string[]
  stage.value = 'recovery'; emit('state', true); emit('security-changed')
}
async function authorize() {
  const before = state.value
  if (!before || !visible.value || stage.value !== 'authorize' || pending.value || stale.value || !password.value || before.enabled && !factor.value.trim()) return
  const scope = guard(), epoch = actionGeneration, current = () => scope() && epoch === actionGeneration && visible.value
  const requestedAction = action.value, body = { current_password: password.value, ...(before.enabled ? { factor: factor.value.trim() } : {}) }
  pending.value = true; error.value = ''
  try {
    const data = await request(requestedAction === 'enroll' || requestedAction === 'rebind' ? 'enroll/' : requestedAction === 'disable' ? 'disable/' : 'recovery-codes/', current, body)
    if (!current()) return
    password.value = ''; factor.value = ''
    if (requestedAction === 'enroll' || requestedAction === 'rebind') {
      if (!exact(data, ['revision', 'secret', 'provisioning_uri', 'expires_at']) || !positive(data.revision) || data.revision <= before.revision
        || typeof data.secret !== 'string' || !/^[A-Z2-7]{16,128}$/.test(data.secret) || typeof data.provisioning_uri !== 'string'
        || !data.provisioning_uri.startsWith('otpauth://totp/') || !date(data.expires_at)) throw new Error('验证材料回执不匹配，请重新读取安全状态')
      candidate.value = data as Candidate; stage.value = 'candidate'; state.value = { ...before, pending_expires_at: data.expires_at }
    } else if (requestedAction === 'codes') acceptCodes(data, before.revision)
    else {
      if (!exact(data, ['enabled', 'revision']) || data.enabled !== false || !positive(data.revision) || data.revision !== before.revision + 1) throw new Error('关闭结果未确认，请刷新')
      state.value = { enabled: false, revision: data.revision, pending_expires_at: null }; pending.value = false; close(); emit('state', false); emit('security-changed'); notice.value = '二次验证已关闭。'
    }
  } catch (failure) { if (current()) { error.value = failure instanceof Error ? failure.message : '操作结果未确认'; if (!(failure instanceof Error) || !['MfaHTTP400', 'MfaHTTP429'].includes(failure.name)) unknownResult() } }
  finally { if (scope()) { password.value = ''; factor.value = ''; pending.value = false } }
}
async function confirmCandidate() {
  const selected = candidate.value
  if (!selected || !visible.value || stage.value !== 'candidate' || pending.value || stale.value || !/^\d{6}$/.test(code.value)) return
  const scope = guard(), epoch = actionGeneration, current = () => scope() && epoch === actionGeneration && visible.value
  pending.value = true; error.value = ''
  try { const data = await request('confirm/', current, { revision: selected.revision, code: code.value }); if (current()) acceptCodes(data, selected.revision) }
  catch (failure) { if (current()) { error.value = failure instanceof Error ? failure.message : '启用结果未确认'; if (!(failure instanceof Error) || !['MfaHTTP400', 'MfaHTTP429'].includes(failure.name)) unknownResult() } }
  finally { if (scope()) { code.value = ''; pending.value = false } }
}
watch(() => props.ownerId, () => { generation++; close(false); state.value = null; loading.value = false; pending.value = false; stale.value = false; notice.value = ''; emit('state', null); void load() }, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; generation++; if (copyTimer !== undefined) clearTimeout(copyTimer); close(false) })
</script>
<template>
  <section class="self-mfa" aria-label="二次验证">
    <div class="mfa-row">
      <span class="mfa-icon" aria-hidden="true"><UiIcon name="shield" /></span>
      <div class="mfa-copy"><h3>二次验证</h3><LoadingPulse v-if="loading" compact label="正在读取安全设置…" />
        <p v-if="state" class="muted">{{ state.enabled ? '已启用：登录时还需验证器验证码或恢复码。' : '未启用：当前使用账号密码登录。' }}</p></div>
      <span v-if="state" class="ws-badge" :class="state.enabled ? 'green' : 'amber'">{{ state.enabled ? '已启用' : '未启用' }}</span>
    </div>
    <p v-if="state?.pending_expires_at" class="notice mfa-pending">有一份待确认绑定，有效至 {{ state.pending_expires_at }}；尚未确认的绑定不会替换当前登录方式。</p>
    <div class="mfa-footer">
      <span class="muted">{{ state?.enabled ? '更改二次验证前需要验证当前账户。' : '启用前需要验证当前账户。' }}</span>
      <div class="mfa-actions">
        <button type="button" class="ws-icon-button" aria-label="刷新安全状态" title="刷新安全状态" :disabled="loading || pending" @click="load"><UiIcon name="refresh" /></button>
        <template v-if="state && !stale"><button v-if="!state.enabled" type="button" :disabled="loading || pending" @click="open('enroll')">启用二次验证</button>
          <template v-else><button type="button" :disabled="loading || pending" @click="open('rebind')">重新绑定验证器</button><button type="button" :disabled="loading || pending" @click="open('codes')">重新生成恢复码</button><button type="button" class="danger" :disabled="loading || pending" @click="open('disable')">关闭二次验证</button></template></template>
      </div>
    </div>
    <p v-if="error && !visible" class="alert" role="alert">{{ error }}</p><p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <dialog v-if="visible" ref="dialog" class="mfa-drawer" aria-labelledby="self-mfa-title" @cancel.prevent="close()" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
      <header class="mfa-drawer-heading"><p class="eyebrow">账号安全</p><h2 id="self-mfa-title">{{ stage === 'recovery' ? '请妥善保存恢复码' : action === 'disable' ? '关闭二次验证' : action === 'codes' ? '重新生成恢复码' : '绑定验证器' }}</h2></header>
      <div class="mfa-drawer-content"><div class="mfa-card">
        <form v-if="stage === 'authorize'" @submit.prevent="authorize"><label>当前密码<input v-model="password" type="password" autocomplete="current-password" required :disabled="pending || stale"></label>
          <label v-if="state?.enabled">当前验证码或一枚恢复码<input v-model="factor" autocomplete="one-time-code" maxlength="128" required :disabled="pending || stale"></label>
          <p v-if="action === 'disable'" class="muted">确认后此账号恢复密码登录；旧会话将失效。</p><p v-else-if="action === 'codes'" class="muted">新恢复码生成后，旧恢复码将失效。</p><p v-else class="muted">验证新密钥成功后才生效。其他旧会话将失效。</p>
          <div class="mfa-submit"><button type="submit" class="primary" :disabled="pending || stale">{{ pending ? '正在验证…' : '验证并继续' }}</button></div>
        </form>
        <form v-else-if="stage === 'candidate' && candidate" @submit.prevent="confirmCandidate"><p class="muted">在验证器中手动添加以下密钥，然后输入其6位验证码。</p><div class="mfa-secret-row"><code class="mfa-secret">{{ candidate.secret }}</code><button type="button" class="quiet mfa-copy-btn" @click="copyText(candidate.secret, 'secret')"><UiIcon :name="copiedKey === 'secret' ? 'check' : 'copy'" />{{ copiedKey === 'secret' ? '已复制' : '复制' }}</button></div><p class="muted">本次绑定有效至 {{ candidate.expires_at }}。</p>
          <label>验证码<input v-model="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required :disabled="pending || stale"></label><div class="mfa-submit"><button type="submit" class="primary" :disabled="pending || stale || !/^\d{6}$/.test(code)">{{ pending ? '正在确认…' : '确认绑定' }}</button></div>
        </form>
        <template v-else-if="stage === 'recovery'"><p class="muted">这10枚恢复码只在本次显示。每枚只能使用一次，请离线妥善保存，收起后不会再次显示。</p><ol class="mfa-codes"><li v-for="recovery in recoveryCodes" :key="recovery"><code>{{ recovery }}</code></li></ol><div class="mfa-codes-copy"><button type="button" class="secondary" @click="copyText(recoveryCodes.join('\n'), 'codes')"><UiIcon :name="copiedKey === 'codes' ? 'check' : 'copy'" />{{ copiedKey === 'codes' ? '已复制全部恢复码' : '复制全部恢复码' }}</button></div></template>
        <p v-if="error" class="alert" role="alert">{{ error }}</p>
      </div></div>
    </dialog>
  </section>
</template>
<style scoped>
.self-mfa { display: grid; gap: 16px; margin-top: 20px; padding-top: 20px; border-top: 1px solid var(--border); }
.mfa-row { display: flex; align-items: flex-start; gap: 14px; }
.mfa-icon { display: inline-grid; place-content: center; width: 34px; height: 34px; flex: 0 0 34px; border-radius: 50%; background: var(--surface2); color: var(--muted); }
.mfa-icon :deep(.ws-icon) { width: 17px; height: 17px; }
.mfa-copy { flex: 1; min-width: 0; }
.mfa-copy h3 { margin: 0 0 4px; font-size: 13px; }
.mfa-copy p { margin: 0; line-height: 1.6; }
.mfa-pending { margin: 0; }
.mfa-footer { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding-top: 16px; border-top: 1px solid var(--border); }
.mfa-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.self-mfa > p { margin: 0; }
.mfa-drawer {
  margin: auto; width: min(500px, 94vw); max-width: 94vw; max-height: min(92dvh, 760px); box-sizing: border-box; padding: 26px 26px 22px; overflow: auto;
  border: 1px solid color-mix(in srgb, var(--border) 90%, transparent); border-radius: 24px; color: var(--text);
  background: var(--mra-glass-strong, var(--surface)); backdrop-filter: blur(28px) saturate(1.45); -webkit-backdrop-filter: blur(28px) saturate(1.45);
  box-shadow: var(--mra-shadow-dialog);
}
:root[data-mra-appearance="dark"] .mfa-drawer { background: rgba(21, 25, 33, 0.92); border-color: rgba(255, 255, 255, 0.12); }
.mfa-drawer[open] { animation: mfa-modal-in .26s var(--ease); }
.mfa-drawer::backdrop { background: var(--workspace-backdrop, rgba(15, 23, 42, 0.28)); backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px); }
.mfa-drawer-heading { text-align: center; padding: 0 0 18px; }
.password-heading .eyebrow, .mfa-drawer-heading .eyebrow { margin: 0 0 4px; font-size: 11px; letter-spacing: .08em; }
.mfa-drawer-heading h2 { margin: 0; font-size: 20px; font-weight: 600; letter-spacing: -.015em; }
.mfa-drawer-content { padding: 0; }
.mfa-card { display: grid; gap: 16px; padding: 20px; border: 1px solid var(--border); border-radius: 16px; background: color-mix(in srgb, var(--surface2) 48%, var(--surface)); }
.mfa-card form { display: grid; gap: 14px; }
.mfa-card label { display: grid; gap: 7px; color: var(--muted); font-size: 12px; font-weight: 500; }
.mfa-card input { width: 100%; height: 42px; box-sizing: border-box; border-radius: 11px; }
.mfa-card p { margin: 0; line-height: 1.6; }
.mfa-submit { display: flex; justify-content: flex-end; padding-top: 14px; border-top: 1px solid var(--border); }
.mfa-submit button { width: 100%; min-height: 42px; border-radius: 12px; }
.mfa-secret-row { display: flex; align-items: center; gap: 8px; }
.mfa-secret { flex: 1; min-width: 0; display: block; padding: 11px 13px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; letter-spacing: 1px; overflow-wrap: anywhere; user-select: all; }
.mfa-copy-btn { flex: none; min-height: 38px; padding: 0 11px; border-radius: 10px; font-size: 12px; }
.mfa-codes { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin: 0; padding: 0; list-style: none; }
.mfa-codes li { padding: 9px 11px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); overflow-wrap: anywhere; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
.mfa-codes-copy { display: flex; justify-content: flex-end; }
@keyframes mfa-modal-in { from { opacity: 0; transform: translateY(10px) scale(.97); } to { opacity: 1; transform: translateY(0) scale(1); } }
@media (max-width: 560px) { .mfa-codes { grid-template-columns: 1fr; } .mfa-drawer { padding: 22px 18px 18px; border-radius: 20px; } }
</style>
