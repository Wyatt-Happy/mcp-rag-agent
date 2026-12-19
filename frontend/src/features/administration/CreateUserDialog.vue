<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import UiIcon from '../../ui/UiIcon.vue'
import { exact, integer, type ManagementProps } from './managementHttp'

const props = defineProps<ManagementProps & { blocked: boolean; directoryRevision: number }>()
const emit = defineEmits<{ created: [username: string]; refresh: [username: string]; pending: [value: boolean]; identityExpired: [] }>()
const dialog = ref<HTMLDialogElement | null>(null), input = ref<HTMLInputElement | null>(null)
const username = ref(''), displayName = ref(''), initialPassword = ref(''), error = ref(''), pending = ref(false), uncertain = ref(false), visible = ref(false)
let alive = true, epoch = 0, ownerEpoch = 0
const backdrop = dialogBackdrop(close)
function clearSecret() { initialPassword.value = '' }
function close() {
  if (pending.value) uncertain.value = true
  epoch++; visible.value = false; clearSecret(); dialog.value?.close()
}
async function open() {
  if (!alive || pending.value || props.blocked) return
  if (!uncertain.value) { username.value = ''; displayName.value = ''; error.value = '' }
  else error.value = '上次创建结果待确认。请先刷新该账号的目录，不会重复创建。'
  clearSecret(); visible.value = true
  const request = ++epoch; await nextTick()
  if (alive && request === epoch && visible.value) { dialog.value?.showModal(); input.value?.focus() }
}
function refresh() {
  if (pending.value) return
  const name = username.value.trim(); close(); emit('refresh', name)
}
async function submit() {
  if (pending.value || uncertain.value || props.blocked || !username.value.trim() || !displayName.value.trim() || !initialPassword.value) return
  const request = epoch, owner = props.ownerId, ownerGeneration = ownerEpoch
  const current = () => alive && request === epoch && ownerGeneration === ownerEpoch && owner === props.ownerId && visible.value
  const requestedUsername = username.value.trim(), requestedName = displayName.value.trim()
  const body = JSON.stringify({ username: requestedUsername, display_name: requestedName, initial_password: initialPassword.value })
  let started = false
  pending.value = true; emit('pending', true); error.value = ''
  try {
    const headers = await props.getCsrf(current)
    if (!current()) return
    started = true
    const response = await fetch('/api/identity/users/', { method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { ...headers, 'Content-Type': 'application/json' }, body, signal: AbortSignal.timeout(30_000) })
    if (!current()) return
    if (response.status === 401) { clearSecret(); emit('identityExpired'); return }
    if (response.status === 400) { error.value = '账号、显示名或初始密码未通过校验，请修改后重试'; return }
    if (response.status === 403) { error.value = '当前无权创建用户，请重新确认管理员身份'; return }
    if (response.status !== 201) throw new Error('创建结果未确认')
    const data: unknown = await response.json()
    if (!current()) return
    if (!exact(data, ['id', 'username', 'display_name', 'role', 'must_change_password']) || !integer(data.id)
        || typeof data.username !== 'string' || data.username.normalize('NFKC') !== requestedUsername.normalize('NFKC')
        || data.display_name !== requestedName || data.role !== 'user' || data.must_change_password !== true) throw new Error('创建回执未确认')
    pending.value = false; emit('pending', false); clearSecret(); close(); emit('created', data.username)
  } catch {
    if (current()) {
      uncertain.value = started
      error.value = started ? '创建结果待确认。请先刷新该账号的目录，不会自动重复创建。' : '请求未发出，请确认连接后重试'
    }
  } finally {
    if (alive && ownerGeneration === ownerEpoch) { clearSecret(); pending.value = false; emit('pending', false) }
  }
}
watch(() => props.ownerId, () => {
  ownerEpoch++; close(); pending.value = false; uncertain.value = false; username.value = ''; displayName.value = ''; error.value = ''; emit('pending', false)
}, { flush: 'sync' })
watch(() => props.directoryRevision, () => { if (!pending.value) { uncertain.value = false; error.value = '' } })
onBeforeUnmount(() => { alive = false; ownerEpoch++; close(); emit('pending', false) })
defineExpose({ open })
</script>

<template>
  <dialog ref="dialog" class="ws-drawer" aria-labelledby="create-user-heading" @cancel.prevent="close" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
    <header class="drawer-heading"><span class="eyebrow">用户管理</span><h3 id="create-user-heading">创建普通用户</h3></header>
    <div class="drawer-content">
      <section class="drawer-card" aria-labelledby="create-user-account">
        <h4 id="create-user-account">账号信息</h4>
        <form @submit.prevent="submit">
          <div class="create-user-grid">
            <label>账号<input ref="input" v-model="username" autocomplete="off" maxlength="150" required placeholder="请输入登录账号" :disabled="pending || uncertain"></label>
            <label>显示名<input v-model="displayName" autocomplete="off" maxlength="150" required placeholder="请输入显示名称" :disabled="pending || uncertain"></label>
          </div>
          <label>初始密码<input v-model="initialPassword" type="password" autocomplete="new-password" maxlength="4096" required placeholder="请输入初始密码" :disabled="pending || uncertain"></label>
          <p v-if="error" class="alert" role="alert">{{ error }}</p>
          <LoadingPulse v-if="pending" label="正在确认创建结果…" />
          <div class="create-user-actions">
            <button type="submit" class="primary" :disabled="pending || uncertain || !username.trim() || !displayName.trim() || !initialPassword">创建用户</button>
            <button v-if="uncertain" type="button" :disabled="pending" @click="refresh">先刷新该账号目录</button>
          </div>
        </form>
      </section>
      <section class="drawer-card" aria-labelledby="create-user-scope">
        <h4 id="create-user-scope">权限起点</h4>
        <span class="create-user-pill"><UiIcon name="user" />普通用户</span>
        <p>用户首次登录须修改初始密码。创建组资格默认关闭，可在用户目录中单独授予。</p>
      </section>
    </div>
  </dialog>
</template>

<style scoped>
/* Right-side drawer from the prototype: 600px, light backdrop, 480ms enter, no blur. */
.ws-drawer { position: fixed; inset: 0 0 0 auto; width: min(560px, 96vw); max-width: 96vw; height: 100dvh; max-height: 100dvh; margin: 0 0 0 auto; padding: 0; border: 0; border-left: 1px solid var(--border); border-radius: 0;
  overflow-y: auto; color: var(--text); background: var(--bg); box-shadow: -18px 0 60px rgba(15, 23, 42, 0.14); }
.ws-drawer[open] { animation: create-user-drawer-in .32s var(--ease); }
.ws-drawer::backdrop { background: var(--workspace-backdrop, rgba(15, 23, 42, 0.28)); backdrop-filter: blur(5px); }
.drawer-heading { position: sticky; top: 0; z-index: 1; padding: 22px 28px; border-bottom: 1px solid var(--border); background: var(--mra-glass); backdrop-filter: blur(18px) saturate(1.4); -webkit-backdrop-filter: blur(18px) saturate(1.4); }
.drawer-heading .eyebrow { font-size: 11px; }
.drawer-heading h3 { margin: 4px 0 0; font-size: 21px; font-weight: 600; letter-spacing: -.015em; }
.drawer-content { display: grid; gap: 18px; padding: 24px 28px; }
.drawer-card { display: grid; gap: 16px; padding: 22px 24px; border: 1px solid var(--border); border-radius: 16px; background: var(--surface); box-shadow: var(--mra-shadow-card); }
.drawer-card > h4 { margin: 0; font-size: 15px; font-weight: 600; }
.drawer-card p { margin: 0; overflow-wrap: anywhere; }
form { display: grid; gap: 16px; }
label { display: grid; gap: 8px; font-size: 11px; }
input { width: 100%; min-width: 0; box-sizing: border-box; }
.create-user-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
.create-user-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
.create-user-pill { display: flex; align-items: center; gap: 8px; padding: 6px 12px; border-radius: 30px; background: var(--primary-soft); color: var(--primary); font-size: 11px; }
.create-user-pill .ws-icon { width: 15px; height: 15px; }
.drawer-card > p { line-height: 1.8; }
@media (max-width: 560px) { .create-user-grid { grid-template-columns: 1fr; } }
@keyframes create-user-drawer-in { from { opacity: 0; translate: 20px 0; } to { opacity: 1; translate: 0 0; } }
</style>
