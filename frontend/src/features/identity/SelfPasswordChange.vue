<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import UiIcon from '../../ui/UiIcon.vue'

const props = defineProps<{
  ownerId: number
  getCsrf: (current?: () => boolean) => Promise<Record<string, string>>
  mfaEnabled?: boolean
  forced?: boolean
}>()
const emit = defineEmits<{ passwordChanged: []; identityExpired: [] }>()

const visible = ref(false)
const dialog = ref<HTMLDialogElement | null>(null)
const currentInput = ref<HTMLInputElement | null>(null)
const currentPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const factor = ref('')
const showCurrent = ref(false)
const showNew = ref(false)
const showConfirm = ref(false)
const pending = ref(false)
const error = ref('')
let generation = 0
let alive = true
let restoreFocus: HTMLElement | null = null

const hasMinLength = computed(() => newPassword.value.length >= 8)
const hasMixedChars = computed(() => /[A-Za-z]/.test(newPassword.value) && /[\d\W_]/.test(newPassword.value))
const differsFromCurrent = computed(() => Boolean(newPassword.value) && newPassword.value !== currentPassword.value)
const matchesConfirm = computed(() => Boolean(confirmPassword.value) && newPassword.value === confirmPassword.value)

const strengthScore = computed(() => {
  const value = newPassword.value
  if (!value) return 0
  let score = 0
  if (value.length >= 8) score++
  if (value.length >= 12) score++
  if (/[A-Za-z]/.test(value) && /\d/.test(value)) score++
  if (/[^A-Za-z0-9]/.test(value) || (/[a-z]/.test(value) && /[A-Z]/.test(value))) score++
  return Math.max(1, Math.min(4, score))
})

const strengthLabel = computed(() => {
  if (!newPassword.value) return ''
  return ['', '弱', '中', '良', '强'][strengthScore.value] || ''
})

function resetVisibility() {
  showCurrent.value = false
  showNew.value = false
  showConfirm.value = false
}

function clearFields() {
  currentPassword.value = ''
  newPassword.value = ''
  confirmPassword.value = ''
  factor.value = ''
  resetVisibility()
}

function close(restore = true) {
  if (props.forced) return
  const element = dialog.value
  const wasVisible = visible.value || Boolean(element?.open)
  visible.value = false
  clearFields()
  if (element?.open) element.close()
  const trigger = restoreFocus
  restoreFocus = null
  if (restore && wasVisible) void nextTick(() => {
    const active = document.activeElement
    if ((!active || active === document.body || active === element || element?.contains(active)) && trigger?.isConnected) trigger.focus()
  })
}

const backdrop = dialogBackdrop(() => close())

async function open(trigger: HTMLElement | null = null) {
  if (!alive || props.forced || pending.value || !Number.isSafeInteger(props.ownerId) || props.ownerId < 1) return
  if (!visible.value) restoreFocus = trigger || document.activeElement as HTMLElement | null
  resetVisibility()
  visible.value = true
  await nextTick()
  if (!alive || !visible.value || !dialog.value) return
  if (!dialog.value.open) dialog.value.showModal()
  currentInput.value?.focus()
}

function current(scope: number, owner: number) {
  return alive && scope === generation && owner === props.ownerId
}

function fieldErrorMessage(payload: unknown) {
  if (!payload || typeof payload !== 'object' || !('field_errors' in payload)) return '请检查输入内容后重试'
  const fields = (payload as { field_errors?: unknown }).field_errors
  if (!fields || typeof fields !== 'object' || Array.isArray(fields)) return '请检查输入内容后重试'
  if (Object.prototype.hasOwnProperty.call(fields, 'current_password')) return '当前密码未通过校验'
  if (Object.prototype.hasOwnProperty.call(fields, 'new_password')) return '新密码未通过校验'
  if (Object.prototype.hasOwnProperty.call(fields, 'confirm_password')) return '两次输入的新密码不一致'
  if (Object.prototype.hasOwnProperty.call(fields, 'factor')) return '二次验证未通过，请输入当前验证码或一枚未使用的恢复码'
  return '请检查输入内容后重试'
}

async function submit() {
  if (pending.value || !(props.forced || visible.value) || !Number.isSafeInteger(props.ownerId) || props.ownerId < 1) return
  resetVisibility()
  if (!currentPassword.value || !newPassword.value || !confirmPassword.value) {
    error.value = '请填写全部密码项'
    return
  }
  if (newPassword.value !== confirmPassword.value) {
    error.value = '两次输入的新密码不一致'
    return
  }
  if (newPassword.value === currentPassword.value) {
    error.value = '新密码必须与当前密码不同'
    return
  }
  if (props.mfaEnabled && !factor.value.trim()) {
    error.value = '请输入当前验证码或一枚恢复码'
    return
  }

  const scope = generation
  const owner = props.ownerId
  const body = JSON.stringify({
    current_password: currentPassword.value,
    new_password: newPassword.value,
    confirm_password: confirmPassword.value,
    ...(props.mfaEnabled || props.forced && factor.value.trim() ? { factor: factor.value.trim() } : {}),
  })
  let requestStarted = false
  pending.value = true
  error.value = ''
  try {
    const headers = await props.getCsrf(() => current(scope, owner) && Boolean(props.forced || visible.value))
    if (!current(scope, owner) || !(props.forced || visible.value)) return
    requestStarted = true
    const response = await fetch('/api/identity/password/', {
      method: 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body,
      signal: AbortSignal.timeout(30_000),
    })
    if (!current(scope, owner)) return
    if (response.status === 204) {
      pending.value = false
      error.value = ''
      clearFields()
      close(false)
      emit('passwordChanged')
      return
    }
    if (response.status === 401) {
      pending.value = false
      clearFields()
      close(false)
      emit('identityExpired')
      return
    }
    if (response.status === 400) {
      let payload: unknown = null
      try { payload = await response.json() } catch { /* Use a fixed message for malformed error bodies. */ }
      if (current(scope, owner)) error.value = fieldErrorMessage(payload)
    } else if (response.status === 403) error.value = '请求校验失败，请刷新后重试'
    else if (response.status === 409) error.value = '身份状态已变化，请重新登录后再试'
    else if (response.status === 429) error.value = '操作过于频繁，请稍后重试'
    else error.value = '修改结果未确认，请重新登录确认当前状态；本页面不会自动重试'
  } catch {
    if (current(scope, owner) && (requestStarted || props.forced || visible.value)) {
      error.value = '修改结果未确认，请重新登录确认当前状态；本页面不会自动重试'
    }
  } finally {
    if (current(scope, owner)) pending.value = false
  }
}

watch(() => props.ownerId, () => {
  generation++
  pending.value = false
  error.value = ''
  restoreFocus = null
  clearFields()
  visible.value = false
  if (dialog.value?.open) dialog.value.close()
}, { immediate: true })

onBeforeUnmount(() => {
  alive = false
  generation++
  pending.value = false
  clearFields()
  restoreFocus = null
  if (dialog.value?.open) dialog.value.close()
})

defineExpose({ open })
</script>

<template>
  <p v-if="pending && !visible && !forced" class="muted" role="status">密码修改请求仍在确认，请等待结果；不会重复提交。</p>
  <p v-if="error && !visible && !forced" class="alert" role="alert">{{ error }}</p>
  <component
    :is="forced ? 'section' : 'dialog'"
    v-if="forced || visible"
    ref="dialog"
    :class="forced ? 'self-password-inline' : 'self-password-dialog'"
    aria-labelledby="self-password-heading"
    @cancel.prevent="close()"
    @pointerdown="backdrop.pointerdown"
    @pointercancel="backdrop.pointercancel"
    @click="backdrop.click"
  >
    <header v-if="!forced" class="password-heading">
      <span class="password-icon" aria-hidden="true"><UiIcon name="lock" /></span>
      <p class="eyebrow">账号安全</p>
      <h2 id="self-password-heading">修改密码</h2>
      <p class="password-sub">修改成功后当前会话会安全退出，需使用新密码重新登录。</p>
    </header>

    <div class="password-content">
      <form class="password-form" @submit.prevent="submit">
        <div class="password-field">
          <label for="self-password-current">当前密码</label>
          <div class="password-input-wrap">
            <input
              id="self-password-current"
              ref="currentInput"
              v-model="currentPassword"
              :type="showCurrent ? 'text' : 'password'"
              autocomplete="current-password"
              maxlength="4096"
              placeholder="请输入当前密码"
              :disabled="pending"
              required
            >
            <button type="button" class="password-eye" :aria-label="showCurrent ? '隐藏当前密码' : '显示当前密码'" :disabled="pending" @click="showCurrent = !showCurrent">
              <UiIcon :name="showCurrent ? 'eye-off' : 'eye'" />
            </button>
          </div>
        </div>

        <div class="password-field">
          <div class="password-label-row">
            <label for="self-password-new">新密码</label>
            <span v-if="newPassword" class="password-strength-text" :class="`is-${strengthScore}`">强度：{{ strengthLabel }}</span>
          </div>
          <div class="password-input-wrap">
            <input
              id="self-password-new"
              v-model="newPassword"
              :type="showNew ? 'text' : 'password'"
              autocomplete="new-password"
              maxlength="4096"
              placeholder="请设置新密码（建议 8 位以上含字母与数字）"
              :disabled="pending"
              required
            >
            <button type="button" class="password-eye" :aria-label="showNew ? '隐藏新密码' : '显示新密码'" :disabled="pending" @click="showNew = !showNew">
              <UiIcon :name="showNew ? 'eye-off' : 'eye'" />
            </button>
          </div>
          <div class="password-strength-track" aria-hidden="true">
            <span v-for="step in 4" :key="step" class="password-strength-seg" :class="newPassword && step <= strengthScore ? `is-${strengthScore}` : ''"></span>
          </div>
        </div>

        <div class="password-field">
          <label for="self-password-confirm">再次输入新密码</label>
          <div class="password-input-wrap">
            <input
              id="self-password-confirm"
              v-model="confirmPassword"
              :type="showConfirm ? 'text' : 'password'"
              autocomplete="new-password"
              maxlength="4096"
              placeholder="请再次输入新密码"
              :disabled="pending"
              required
            >
            <button type="button" class="password-eye" :aria-label="showConfirm ? '隐藏确认密码' : '显示确认密码'" :disabled="pending" @click="showConfirm = !showConfirm">
              <UiIcon :name="showConfirm ? 'eye-off' : 'eye'" />
            </button>
          </div>
        </div>

        <ul class="password-checklist" aria-label="密码设置检查">
          <li :class="{ 'is-met': hasMinLength }"><UiIcon name="check-circle" /><span>至少 8 个字符</span></li>
          <li :class="{ 'is-met': hasMixedChars }"><UiIcon name="check-circle" /><span>包含字母与数字或符号</span></li>
          <li :class="{ 'is-met': differsFromCurrent }"><UiIcon name="check-circle" /><span>与当前密码不同</span></li>
          <li :class="{ 'is-met': matchesConfirm }"><UiIcon name="check-circle" /><span>两次输入一致</span></li>
        </ul>

        <div v-if="mfaEnabled || forced" class="password-field">
          <label for="self-password-factor">{{ mfaEnabled ? '当前验证码或一枚恢复码' : '如已启用二次验证，请填写当前验证码或一枚恢复码' }}</label>
          <input
            id="self-password-factor"
            v-model="factor"
            class="password-factor-input"
            autocomplete="one-time-code"
            maxlength="128"
            :placeholder="mfaEnabled ? '6 位动态码或恢复码' : '未启用可留空'"
            :disabled="pending"
            :required="mfaEnabled"
          >
        </div>

        <p v-if="error" class="password-error" role="alert">
          <UiIcon name="alert" />
          <span>{{ error }}</span>
        </p>
        <LoadingPulse v-if="pending" label="正在确认修改结果…" />

        <div class="password-submit">
          <button class="password-submit-btn" type="submit" :disabled="pending">{{ pending ? '正在提交…' : '确认修改' }}</button>
          <p v-if="!forced" class="password-hint">按 Esc 或点击空白处返回</p>
        </div>
      </form>
    </div>
  </component>
</template>

<style scoped>
.self-password-dialog {
  width: min(94vw, 468px);
  max-width: 94vw;
  max-height: min(92dvh, 760px);
  margin: auto;
  padding: 28px 26px 22px;
  overflow: auto;
  box-sizing: border-box;
  border: 1px solid color-mix(in srgb, var(--border) 90%, transparent);
  border-radius: 24px;
  color: var(--text);
  background: var(--mra-glass-strong, var(--surface));
  backdrop-filter: blur(28px) saturate(1.45);
  -webkit-backdrop-filter: blur(28px) saturate(1.45);
  box-shadow: var(--mra-shadow-dialog);
}
:root[data-mra-appearance="dark"] .self-password-dialog {
  background: rgba(21, 25, 33, 0.9);
  border-color: rgba(255, 255, 255, 0.12);
}
.self-password-dialog[open] {
  animation: password-modal-in 260ms cubic-bezier(0.16, 1, 0.3, 1);
}
.self-password-dialog::backdrop {
  background: var(--workspace-backdrop, rgba(15, 23, 42, 0.28));
  backdrop-filter: blur(6px);
  -webkit-backdrop-filter: blur(6px);
}

.password-heading {
  display: grid;
  justify-items: center;
  text-align: center;
  margin-bottom: 22px;
}
.password-icon {
  display: inline-grid;
  place-items: center;
  width: 48px;
  height: 48px;
  margin-bottom: 12px;
  border-radius: 16px;
  background: var(--primary-soft);
  color: var(--primary);
}
.password-icon :deep(.ws-icon) {
  width: 22px;
  height: 22px;
}
.password-heading .eyebrow {
  margin: 0 0 4px;
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--muted);
}
.password-heading h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.015em;
  color: var(--text);
}
.password-sub {
  margin: 6px 0 0;
  max-width: 340px;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--muted);
}

.password-form {
  display: grid;
  gap: 14px;
}
.password-field {
  display: grid;
  gap: 6px;
}
.password-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.password-field label {
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
}
.password-input-wrap {
  position: relative;
  display: flex;
  align-items: center;
}
.password-field input {
  width: 100%;
  height: 44px;
  min-height: 44px;
  box-sizing: border-box;
  padding: 0 13px;
  border: 1px solid var(--mra-border);
  border-radius: 12px;
  color: var(--mra-text);
  background: var(--mra-surface);
  font-size: 13.5px;
  outline: none;
  transition: border-color 180ms ease, box-shadow 180ms ease, background-color 180ms ease;
}
.password-input-wrap input {
  padding-right: 42px;
}
.password-field input:focus {
  border-color: var(--primary);
  box-shadow: 0 0 0 3px var(--mra-focus);
}
.password-eye {
  position: absolute;
  right: 6px;
  display: inline-grid;
  place-items: center;
  width: 32px;
  height: 32px;
  min-height: 0;
  padding: 0;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.password-eye:hover:not(:disabled) {
  background: var(--surface2);
  color: var(--text);
}
.password-eye :deep(.ws-icon) {
  width: 16px;
  height: 16px;
}
.password-factor-input {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  letter-spacing: 0.08em;
}

.password-strength-track {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 5px;
  margin-top: 2px;
}
.password-strength-seg {
  height: 4px;
  border-radius: 999px;
  background: var(--surface2);
  transition: background-color 220ms ease;
}
.password-strength-seg.is-1 { background: #ef4444; }
.password-strength-seg.is-2 { background: #f59e0b; }
.password-strength-seg.is-3 { background: #0ea5e9; }
.password-strength-seg.is-4 { background: #10b981; }
.password-strength-text {
  font-size: 11px;
  font-weight: 600;
}
.password-strength-text.is-1 { color: #ef4444; }
.password-strength-text.is-2 { color: #d97706; }
.password-strength-text.is-3 { color: #0284c7; }
.password-strength-text.is-4 { color: #059669; }

.password-checklist {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 7px 12px;
  margin: 0;
  padding: 11px 13px;
  list-style: none;
  border-radius: 12px;
  background: color-mix(in srgb, var(--surface2) 72%, transparent);
  border: 1px solid var(--border);
}
.password-checklist li {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--muted);
  transition: color 180ms ease;
}
.password-checklist li :deep(.ws-icon) {
  width: 13.5px;
  height: 13.5px;
  opacity: 0.42;
  flex: none;
}
.password-checklist li.is-met {
  color: var(--green);
  font-weight: 500;
}
.password-checklist li.is-met :deep(.ws-icon) {
  opacity: 1;
}

.password-error {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 0;
  padding: 10px 12px;
  border-radius: 11px;
  background: var(--mra-danger-bg);
  color: var(--mra-danger);
  font-size: 12.5px;
  line-height: 1.5;
}
.password-error :deep(.ws-icon) {
  width: 15px;
  height: 15px;
  flex: none;
  margin-top: 2px;
}

.password-submit {
  display: grid;
  gap: 10px;
  margin-top: 6px;
}
.password-submit-btn {
  width: 100%;
  height: 44px;
  min-height: 44px;
  border: 0;
  border-radius: 13px;
  background: var(--primary);
  color: var(--primary-text);
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  box-shadow: 0 6px 18px color-mix(in srgb, var(--primary) 26%, transparent);
  transition: transform 140ms cubic-bezier(0.16, 1, 0.3, 1), filter 180ms ease;
}
.password-submit-btn:hover:not(:disabled) {
  filter: brightness(1.06);
}
.password-submit-btn:active:not(:disabled) {
  transform: scale(0.985);
}
.password-submit-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.password-hint {
  margin: 0;
  text-align: center;
  font-size: 11.5px;
  color: var(--muted);
  opacity: 0.8;
}

/* Forced mode sits seamlessly inside the dark starlit ForcedPasswordChange modal */
.self-password-inline .password-field label {
  color: rgba(235, 232, 224, 0.78);
}
.self-password-inline .password-field input {
  border-color: rgba(255, 255, 255, 0.12);
  background: rgba(255, 255, 255, 0.06);
  color: #f3efe6;
}
.self-password-inline .password-field input::placeholder {
  color: rgba(206, 212, 222, 0.36);
}
.self-password-inline .password-field input:focus {
  border-color: rgba(214, 178, 116, 0.65);
  background: rgba(255, 255, 255, 0.085);
  box-shadow: 0 0 0 3px rgba(214, 178, 116, 0.18);
}
.self-password-inline .password-eye {
  color: rgba(214, 219, 228, 0.55);
}
.self-password-inline .password-eye:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.09);
  color: #f3efe6;
}
.self-password-inline .password-strength-seg:not(.is-1):not(.is-2):not(.is-3):not(.is-4) {
  background: rgba(255, 255, 255, 0.14);
}
.self-password-inline .password-strength-seg.is-1 {
  background: #f87171;
  box-shadow: 0 0 8px rgba(248, 113, 113, 0.45);
}
.self-password-inline .password-strength-seg.is-2 {
  background: #fbbf24;
  box-shadow: 0 0 8px rgba(251, 191, 36, 0.45);
}
.self-password-inline .password-strength-seg.is-3 {
  background: #38bdf8;
  box-shadow: 0 0 8px rgba(56, 189, 248, 0.45);
}
.self-password-inline .password-strength-seg.is-4 {
  background: #34d399;
  box-shadow: 0 0 10px rgba(52, 211, 153, 0.52);
}
.self-password-inline .password-strength-text.is-1 { color: #fca5a5; }
.self-password-inline .password-strength-text.is-2 { color: #fcd34d; }
.self-password-inline .password-strength-text.is-3 { color: #7dd3fc; }
.self-password-inline .password-strength-text.is-4 { color: #6ee7b7; }
.self-password-inline .password-checklist {
  background: rgba(255, 255, 255, 0.04);
  border-color: rgba(255, 255, 255, 0.09);
}
.self-password-inline .password-checklist li {
  color: rgba(212, 217, 228, 0.65);
}
.self-password-inline .password-checklist li.is-met {
  color: #5eead4;
}
.self-password-inline .password-error {
  background: rgba(220, 68, 55, 0.15);
  border: 1px solid rgba(255, 130, 120, 0.28);
  color: #ff9c94;
}
.self-password-inline .password-submit-btn {
  border-radius: 14px;
  height: 46px;
  min-height: 46px;
  background: linear-gradient(180deg, #e2c58a 0%, #c19b58 100%);
  color: #17130c;
  box-shadow: 0 10px 26px rgba(193, 155, 88, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.45);
}

@keyframes password-modal-in {
  from { opacity: 0; transform: translateY(10px) scale(0.97); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}

@media (max-width: 480px) {
  .self-password-dialog { padding: 24px 20px 18px; border-radius: 20px; }
  .password-checklist { grid-template-columns: 1fr; }
}
@media (prefers-reduced-motion: reduce) {
  .self-password-dialog[open] { animation: none; }
}
</style>
