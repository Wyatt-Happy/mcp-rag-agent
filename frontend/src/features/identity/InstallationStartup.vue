<script setup lang="ts">
import BrandSymbol from '../../ui/BrandSymbol.vue'
import LoadingPulse from '../../ui/LoadingPulse.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { cardTilt as vCardTilt } from '../../ui/motionDirectives'
import { computed, onBeforeUnmount, ref } from 'vue'

const props = defineProps<{ getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ completed: []; refreshStatus: [] }>()

const username = ref('')
const password = ref('')
const confirmPassword = ref('')
const showPassword = ref(false)
const showConfirm = ref(false)
const pending = ref(false)
const error = ref('')
const needsStatusRefresh = ref(false)
const initialized = ref(false)
let alive = true
let generation = 0
let controller: AbortController | null = null

const strengthScore = computed(() => {
  const value = password.value
  if (!value) return 0
  let score = 0
  if (value.length >= 8) score++
  if (value.length >= 12) score++
  if (/[A-Za-z]/.test(value) && /\d/.test(value)) score++
  if (/[^A-Za-z0-9]/.test(value) || (/[a-z]/.test(value) && /[A-Z]/.test(value))) score++
  return Math.max(1, Math.min(4, score))
})
const strengthLabel = computed(() => password.value ? ['', '弱', '中', '良', '强'][strengthScore.value] || '' : '')
const matchesConfirm = computed(() => Boolean(confirmPassword.value) && password.value === confirmPassword.value)

function clearSecrets() {
  password.value = ''
  confirmPassword.value = ''
  showPassword.value = false
  showConfirm.value = false
}

function refreshStatus() {
  if (pending.value || !alive) return
  generation++
  clearSecrets()
  error.value = ''
  needsStatusRefresh.value = false
  emit('refreshStatus')
}

function initializedReceipt(value: unknown) {
  return !!value && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).length === 1 && Object.prototype.hasOwnProperty.call(value, 'status')
    && (value as { status: unknown }).status === 'initialized'
}

async function submit() {
  if (!alive || pending.value || initialized.value || needsStatusRefresh.value) return
  showPassword.value = false
  showConfirm.value = false
  const account = username.value.trim()
  if (!account || account.length > 150 || account.includes('\0') || !password.value || password.value.length > 4096 || password.value.includes('\0')) {
    error.value = '请填写有效的账号和密码'
    return
  }
  if (password.value !== confirmPassword.value) {
    error.value = '两次输入的密码不一致'
    return
  }
  const epoch = generation
  const current = () => alive && epoch === generation
  let requestStarted = false
  let timer: number | undefined
  pending.value = true
  error.value = ''
  try {
    const headers = await props.getCsrf(current)
    if (!current()) return
    const body = JSON.stringify({ username: account, password: password.value, confirm_password: confirmPassword.value })
    const transport = new AbortController()
    controller = transport
    timer = window.setTimeout(() => transport.abort(), 30_000)
    requestStarted = true
    clearSecrets()
    const response = await fetch('/api/installation/initialize/', {
      method: 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body,
      signal: transport.signal,
    })
    if (!current()) return
    if (response.status === 400) { error.value = '安装信息未通过校验，请检查账号和密码后重新填写'; return }
    if ([401, 403].includes(response.status)) { error.value = '请求校验未通过，请刷新页面后重新填写'; return }
    if (response.status === 409) { needsStatusRefresh.value = true; error.value = '该实例已有管理员，请刷新后直接登录'; return }
    if (response.status === 429) { error.value = '操作过于频繁，请稍后再试'; return }
    if (response.status !== 201) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!initializedReceipt(data)) throw new Error()
    initialized.value = true
    username.value = ''
    emit('completed')
  } catch {
    if (current()) {
      needsStatusRefresh.value = requestStarted
      error.value = requestStarted
        ? '安装结果未确认，请先刷新安装状态；不会自动重复提交'
        : '请求准备失败，请刷新安装状态后明确重试'
    }
  } finally {
    if (timer !== undefined) window.clearTimeout(timer)
    if (current()) {
      pending.value = false
      controller = null
      clearSecrets()
    }
  }
}

onBeforeUnmount(() => {
  alive = false
  generation++
  controller?.abort()
  controller = null
  clearSecrets()
  username.value = ''
  pending.value = false
})
</script>

<template>
  <main class="installation-startup" aria-labelledby="installation-startup-heading">
    <div class="install-aurora" aria-hidden="true"></div>

    <section v-card-tilt="{ maxTilt: 3.5, shift: 3 }" class="installation-card">
      <header class="install-head">
        <div class="install-brand-orb" aria-hidden="true">
          <BrandSymbol class="install-brand-symbol" />
        </div>
        <span class="install-pill">全新实例部署向导</span>
        <h1 id="installation-startup-heading">首次安装</h1>
        <p>设置唯一管理员的账号和密码，完成后使用该账号登录并配置模型服务。</p>
      </header>

      <form v-if="!initialized" class="install-form" autocomplete="off" @submit.prevent="submit">
        <div class="install-field">
          <label for="installation-username">管理员账号</label>
          <input
            id="installation-username"
            v-model="username"
            autocomplete="off"
            maxlength="150"
            placeholder="请输入管理员账号"
            :disabled="pending || needsStatusRefresh"
            required
          >
        </div>

        <div class="install-field">
          <div class="install-label-row">
            <label for="installation-password">管理员密码</label>
            <span v-if="password" class="install-strength-text" :class="`is-${strengthScore}`">强度：{{ strengthLabel }}</span>
          </div>
          <div class="install-input-wrap">
            <input
              id="installation-password"
              v-model="password"
              :type="showPassword ? 'text' : 'password'"
              autocomplete="new-password"
              maxlength="4096"
              placeholder="请设置高强度密码"
              :disabled="pending || needsStatusRefresh"
              required
            >
            <button type="button" class="install-eye" :aria-label="showPassword ? '隐藏密码' : '显示密码'" :disabled="pending || needsStatusRefresh" @click="showPassword = !showPassword">
              <UiIcon :name="showPassword ? 'eye-off' : 'eye'" />
            </button>
          </div>
          <div class="install-strength-track" aria-hidden="true">
            <span v-for="step in 4" :key="step" class="install-strength-seg" :class="password && step <= strengthScore ? `is-${strengthScore}` : ''"></span>
          </div>
        </div>

        <div class="install-field">
          <div class="install-label-row">
            <label for="installation-confirm-password">确认密码</label>
            <span v-if="matchesConfirm" class="install-match-ok"><UiIcon name="check-circle" />一致</span>
          </div>
          <div class="install-input-wrap">
            <input
              id="installation-confirm-password"
              v-model="confirmPassword"
              :type="showConfirm ? 'text' : 'password'"
              autocomplete="new-password"
              maxlength="4096"
              placeholder="请再次输入密码"
              :disabled="pending || needsStatusRefresh"
              required
            >
            <button type="button" class="install-eye" :aria-label="showConfirm ? '隐藏确认密码' : '显示确认密码'" :disabled="pending || needsStatusRefresh" @click="showConfirm = !showConfirm">
              <UiIcon :name="showConfirm ? 'eye-off' : 'eye'" />
            </button>
          </div>
        </div>

        <button class="install-submit" type="submit" :disabled="pending || needsStatusRefresh">
          {{ pending ? '正在确认安装…' : '初始化管理员' }}
        </button>
      </form>

      <p v-if="initialized" class="install-success" role="status">
        <UiIcon name="check-circle" />
        <span>初始化已完成，正在重新确认安装状态。请使用刚设置的账号和密码登录。</span>
      </p>
      <LoadingPulse v-if="pending" label="正在确认安装结果，请勿重复提交。" />
      <p v-if="error" class="installation-error" role="alert">
        <UiIcon name="alert" />
        <span>{{ error }}</span>
      </p>

      <footer class="install-footer">
        <button type="button" class="install-refresh" :disabled="pending" @click="refreshStatus">
          <UiIcon name="refresh" />
          <span>刷新安装状态</span>
        </button>
      </footer>
    </section>
  </main>
</template>

<style scoped>
.installation-startup {
  color-scheme: dark;
  position: relative;
  min-height: 100dvh;
  box-sizing: border-box;
  display: grid;
  place-items: center;
  padding: clamp(20px, 5vw, 48px) 16px;
  background: #090b10;
  color: #f3efe6;
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  -webkit-font-smoothing: antialiased;
}
.install-aurora {
  position: fixed;
  inset: -12%;
  pointer-events: none;
  background:
    radial-gradient(660px 440px at 50% 28%, rgba(214, 178, 116, 0.14), transparent 72%),
    radial-gradient(720px 520px at 20% 80%, rgba(77, 132, 214, 0.16), transparent 68%),
    linear-gradient(180deg, #0b0e14 0%, #090b10 100%);
}
.installation-card {
  position: relative;
  z-index: 2;
  box-sizing: border-box;
  width: min(100%, 468px);
  padding: 34px 30px 24px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 26px;
  background: rgba(20, 24, 33, 0.78);
  backdrop-filter: blur(32px) saturate(1.45);
  -webkit-backdrop-filter: blur(32px) saturate(1.45);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.1), 0 32px 84px rgba(0, 0, 0, 0.6);
}
.install-head { display: grid; justify-items: center; text-align: center; margin-bottom: 24px; }
.install-brand-orb { display: inline-grid; place-items: center; width: 54px; height: 54px; margin-bottom: 14px; border-radius: 18px; background: radial-gradient(circle at 30% 25%, rgba(237, 211, 156, 0.24), rgba(214, 178, 116, 0.06) 72%); border: 1px solid rgba(214, 178, 116, 0.3); }
.install-brand-symbol { width: 30px; height: 30px; color: #edd39c; }
.install-pill { display: inline-flex; padding: 3px 11px; margin-bottom: 10px; border: 1px solid rgba(214, 178, 116, 0.24); border-radius: 999px; background: rgba(214, 178, 116, 0.09); color: #edd39c; font-size: 11px; font-weight: 500; }
.install-head h1 { margin: 0; font-size: 24px; font-weight: 600; color: #f8f5ee; }
.install-head p { margin: 8px 0 0; font-size: 13px; line-height: 1.6; color: rgba(212, 217, 228, 0.7); }

.install-form { display: grid; gap: 15px; }
.install-field { display: grid; gap: 7px; }
.install-label-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.install-field label { font-size: 12px; font-weight: 500; color: rgba(235, 232, 224, 0.78); }
.install-input-wrap { position: relative; display: flex; align-items: center; }
.install-field input {
  width: 100%; height: 46px; box-sizing: border-box; padding: 0 14px;
  border: 1px solid rgba(255, 255, 255, 0.12); border-radius: 13px;
  color: #f3efe6; background: rgba(255, 255, 255, 0.06); font-size: 14px; outline: none;
  transition: border-color 180ms ease, box-shadow 180ms ease, background-color 180ms ease;
}
.install-input-wrap input { padding-right: 44px; }
.install-field input::placeholder { color: rgba(206, 212, 222, 0.36); }
.install-field input:focus { border-color: rgba(214, 178, 116, 0.65); background: rgba(255, 255, 255, 0.085); box-shadow: 0 0 0 3px rgba(214, 178, 116, 0.18); }
.install-eye { position: absolute; right: 7px; display: inline-grid; place-items: center; width: 32px; height: 32px; padding: 0; border: 0; border-radius: 8px; background: transparent; color: rgba(214, 219, 228, 0.56); cursor: pointer; }
.install-eye:hover:not(:disabled) { color: #f3efe6; background: rgba(255, 255, 255, 0.09); }
.install-eye :deep(.ws-icon) { width: 16px; height: 16px; }
.install-strength-track { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 5px; }
.install-strength-seg { height: 4px; border-radius: 999px; background: rgba(255, 255, 255, 0.12); transition: background-color 200ms ease; }
.install-strength-seg.is-1 { background: #ef4444; }
.install-strength-seg.is-2 { background: #f59e0b; }
.install-strength-seg.is-3 { background: #0ea5e9; }
.install-strength-seg.is-4 { background: #10b981; }
.install-strength-text { font-size: 11px; font-weight: 600; }
.install-strength-text.is-1 { color: #f87171; }
.install-strength-text.is-2 { color: #fbbf24; }
.install-strength-text.is-3 { color: #38bdf8; }
.install-strength-text.is-4 { color: #34d399; }
.install-match-ok { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; color: #34d399; font-weight: 500; }
.install-match-ok :deep(.ws-icon) { width: 13px; height: 13px; }
.install-submit {
  width: 100%; height: 46px; margin-top: 6px; border: 0; border-radius: 14px;
  background: linear-gradient(180deg, #e2c58a 0%, #c19b58 100%); color: #17130c;
  font-size: 14.5px; font-weight: 650; letter-spacing: 0.06em; cursor: pointer;
  box-shadow: 0 10px 26px rgba(193, 155, 88, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.45);
}
.install-submit:disabled { opacity: 0.55; cursor: not-allowed; }
.install-success { display: flex; align-items: flex-start; gap: 8px; margin: 14px 0 0; padding: 12px 14px; border-radius: 13px; background: rgba(52, 211, 153, 0.12); border: 1px solid rgba(52, 211, 153, 0.26); color: #6ee7b7; font-size: 13px; line-height: 1.55; }
.install-success :deep(.ws-icon), .installation-error :deep(.ws-icon) { width: 16px; height: 16px; flex: none; margin-top: 2px; }
.installation-error { display: flex; align-items: flex-start; gap: 8px; margin: 14px 0 0; padding: 11px 13px; border-radius: 12px; background: rgba(220, 68, 55, 0.15); border: 1px solid rgba(255, 130, 120, 0.28); color: #ff9c94; font-size: 12.5px; line-height: 1.5; }
.install-footer { display: flex; justify-content: center; margin-top: 18px; padding-top: 16px; border-top: 1px solid rgba(255, 255, 255, 0.09); }
.install-refresh { display: inline-flex; align-items: center; gap: 7px; min-height: 36px; padding: 6px 14px; border: 0; border-radius: 999px; background: transparent; color: rgba(212, 217, 228, 0.68); font-size: 12.5px; cursor: pointer; }
.install-refresh:hover:not(:disabled) { color: #f3efe6; background: rgba(255, 255, 255, 0.07); }
.install-refresh :deep(.ws-icon) { width: 14px; height: 14px; }
@media (max-width: 480px) { .installation-card { padding: 28px 20px 20px; border-radius: 22px; } }
</style>
