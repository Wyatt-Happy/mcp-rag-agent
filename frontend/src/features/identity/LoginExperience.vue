<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import BrandSymbol from '../../ui/BrandSymbol.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { cardTilt as vCardTilt } from '../../ui/motionDirectives'

const props = defineProps<{
  username: string
  password: string
  busy: boolean
  error: string
  reduceMotion: boolean
  mfaRequired?: boolean
  factor?: string
  challengeExpiresAt?: string
}>()

const emit = defineEmits<{
  'update:username': [value: string]
  'update:password': [value: string]
  'update:factor': [value: string]
  restart: []
  submit: []
}>()

const page = ref<HTMLElement | null>(null)
const canvas = ref<HTMLCanvasElement | null>(null)
const usernameInput = ref<HTMLInputElement | null>(null)
const factorInput = ref<HTMLInputElement | null>(null)
const showPassword = ref(false)

let frame = 0
let motionQuery: MediaQueryList | undefined
let width = 0
let height = 0
let context: CanvasRenderingContext2D | null = null
let alive = true

type Star = { x: number; y: number; r: number; base: number; speed: number; phase: number; gold: boolean }
let stars: Star[] = []

const formattedChallengeExpiry = computed(() => {
  const raw = props.challengeExpiresAt
  if (!raw) return ''
  const parsed = new Date(raw)
  if (Number.isNaN(parsed.getTime())) return raw
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(parsed.getHours())}:${pad(parsed.getMinutes())}:${pad(parsed.getSeconds())}`
})

function buildStars() {
  const count = width < 640 ? 34 : 56
  stars = Array.from({ length: count }, (_, i) => ({
    x: Math.random() * width,
    y: Math.random() * height,
    r: 0.65 + (i % 5 === 0 ? 1.1 : Math.random() * 0.85),
    base: 0.16 + Math.random() * 0.34,
    speed: 0.00055 + Math.random() * 0.0008,
    phase: Math.random() * Math.PI * 2,
    gold: i % 3 === 0,
  }))
}

function drawFrame(now: number, animated: boolean) {
  if (!context || !width || !height) return
  context.clearRect(0, 0, width, height)
  for (const star of stars) {
    const twinkle = animated ? 0.62 + 0.38 * Math.sin(now * star.speed + star.phase) : 0.85
    const alpha = star.base * twinkle
    context.fillStyle = star.gold
      ? `rgba(125, 211, 252, ${alpha.toFixed(3)})`
      : `rgba(224, 238, 255, ${alpha.toFixed(3)})`
    context.beginPath()
    context.arc(star.x, star.y, star.r, 0, Math.PI * 2)
    context.fill()
  }
}

function stopLoop() {
  if (frame) cancelAnimationFrame(frame)
  frame = 0
}

function shouldAnimate() {
  return alive && !props.reduceMotion && !motionQuery?.matches && !document.hidden
}

function loop(now: number) {
  if (!shouldAnimate()) {
    stopLoop()
    drawFrame(now, false)
    return
  }
  drawFrame(now, true)
  frame = requestAnimationFrame(loop)
}

function fitCanvas() {
  const element = canvas.value
  if (!element) return
  width = Math.max(1, element.clientWidth)
  height = Math.max(1, element.clientHeight)
  const ratio = Math.min(window.devicePixelRatio || 1, 2)
  element.width = Math.ceil(width * ratio)
  element.height = Math.ceil(height * ratio)
  context?.setTransform(ratio, 0, 0, ratio, 0, 0)
  buildStars()
  drawFrame(performance.now(), shouldAnimate())
}

function syncAnimation() {
  stopLoop()
  if (shouldAnimate()) {
    frame = requestAnimationFrame(loop)
  } else {
    drawFrame(performance.now(), false)
  }
}

function onSubmit() {
  // 提交瞬间立即隐藏明文密码，防止 App.vue 的 captureLoginSurface() 拷贝到可见密码字符。
  showPassword.value = false
  emit('submit')
}

function onRestart() {
  showPassword.value = false
  emit('restart')
}

watch(() => props.mfaRequired, async value => {
  showPassword.value = false
  await nextTick()
  if (value) factorInput.value?.focus()
  else usernameInput.value?.focus()
})

watch(() => props.reduceMotion, syncAnimation)

onMounted(() => {
  try {
    motionQuery = window.matchMedia?.('(prefers-reduced-motion: reduce)')
    motionQuery?.addEventListener?.('change', syncAnimation)
    document.addEventListener('visibilitychange', syncAnimation)
    context = canvas.value?.getContext?.('2d') || null
    if (context) {
      fitCanvas()
      window.addEventListener('resize', fitCanvas)
      syncAnimation()
    }
  } catch { /* Static starlit background remains intact without canvas. */ }
})

onBeforeUnmount(() => {
  alive = false
  stopLoop()
  if (typeof window !== 'undefined') window.removeEventListener('resize', fitCanvas)
  if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', syncAnimation)
  motionQuery?.removeEventListener?.('change', syncAnimation)
})
</script>

<template>
  <main ref="page" class="login-page" aria-labelledby="login-brand">
    <div class="login-aurora" aria-hidden="true"></div>
    <div class="login-grid-sheen" aria-hidden="true"></div>
    <canvas ref="canvas" class="login-stars" aria-hidden="true"></canvas>

    <header class="login-header">
      <span class="login-wordmark">
        <BrandSymbol class="login-wordmark-mark" />
        <strong>MCP RAG Agent</strong>
      </span>
      <span class="login-env-pill">Agentic Knowledge Workspace</span>
    </header>

    <section class="login-stage">
      <div v-card-tilt="{ maxTilt: 3.5, shift: 3 }" class="login-card">
        <div class="login-card-top">
          <div class="login-brand-orb" aria-hidden="true">
            <BrandSymbol class="login-brand-symbol" />
          </div>
          <h1 id="login-brand">MCP RAG Agent</h1>
          <p class="login-subtitle">{{ mfaRequired ? '二次身份核验' : '连接文档、工具与推理的个人知识工作台' }}</p>
        </div>

        <form class="login-form" :aria-busy="busy" @submit.prevent="onSubmit">
          <template v-if="!mfaRequired">
            <div class="login-field">
              <label for="login-username">账号</label>
              <div class="login-input-wrap">
                <span class="login-input-icon" aria-hidden="true"><UiIcon name="user" /></span>
                <input
                  id="login-username"
                  ref="usernameInput"
                  :value="username"
                  name="username"
                  autocomplete="username"
                  placeholder="请输入账号"
                  required
                  :disabled="busy"
                  @input="emit('update:username', ($event.target as HTMLInputElement).value)"
                >
              </div>
            </div>

            <div class="login-field">
              <label for="login-password">密码</label>
              <div class="login-input-wrap has-toggle">
                <span class="login-input-icon" aria-hidden="true"><UiIcon name="lock" /></span>
                <input
                  id="login-password"
                  :value="password"
                  name="password"
                  :type="showPassword ? 'text' : 'password'"
                  autocomplete="current-password"
                  placeholder="请输入密码"
                  required
                  :disabled="busy"
                  :aria-describedby="error ? 'login-error' : undefined"
                  @input="emit('update:password', ($event.target as HTMLInputElement).value)"
                >
                <button
                  type="button"
                  class="login-eye"
                  :aria-label="showPassword ? '隐藏密码' : '显示密码'"
                  :title="showPassword ? '隐藏密码' : '显示密码'"
                  :disabled="busy"
                  @click="showPassword = !showPassword"
                >
                  <UiIcon :name="showPassword ? 'eye-off' : 'eye'" />
                </button>
              </div>
            </div>
          </template>

          <template v-else>
            <div class="login-mfa-banner" role="status">
              <span class="login-mfa-icon" aria-hidden="true"><UiIcon name="shield" /></span>
              <div>
                <strong>已开启二次验证</strong>
                <p>请输入验证器 6 位动态码或一枚未使用的恢复码<span v-if="formattedChallengeExpiry">（有效至 {{ formattedChallengeExpiry }}）</span>。</p>
              </div>
            </div>

            <div class="login-field">
              <label for="login-factor">验证码或一枚恢复码</label>
              <div class="login-input-wrap">
                <span class="login-input-icon" aria-hidden="true"><UiIcon name="key" /></span>
                <input
                  id="login-factor"
                  ref="factorInput"
                  class="login-factor-input"
                  :value="factor"
                  name="factor"
                  autocomplete="one-time-code"
                  inputmode="text"
                  maxlength="128"
                  placeholder="000000 或恢复码"
                  required
                  :disabled="busy"
                  :aria-describedby="error ? 'login-error' : undefined"
                  @input="emit('update:factor', ($event.target as HTMLInputElement).value)"
                >
              </div>
            </div>
          </template>

          <p v-if="error" id="login-error" class="login-error" role="alert">
            <UiIcon name="alert" />
            <span>{{ error }}</span>
          </p>

          <button class="login-submit" type="submit" :disabled="busy">
            <span v-if="busy" class="login-spinner" aria-hidden="true"></span>
            <span>{{ busy ? '正在登录…' : mfaRequired ? '验证并登录' : '登录' }}</span>
            <UiIcon v-if="!busy" name="arrow" class="login-submit-arrow" />
          </button>

          <button
            v-if="mfaRequired"
            type="button"
            class="login-restart"
            :disabled="busy"
            @click="onRestart"
          >
            <UiIcon name="chevron-left" />
            <span>重新输入账号密码</span>
          </button>
        </form>
      </div>
    </section>

    <footer class="login-footer">
      <span class="login-footer-line" aria-hidden="true"></span>
      <span>让经验沉淀，让知识流动</span>
      <span class="login-footer-line" aria-hidden="true"></span>
    </footer>
  </main>
</template>

<style scoped>
.login-page {
  --login-bg: #070a12;
  --login-card-bg: rgba(15, 23, 42, 0.68);
  --login-input-bg: rgba(255, 255, 255, 0.055);
  --login-border: rgba(255, 255, 255, 0.12);
  --login-border-hover: rgba(148, 197, 255, 0.28);
  --login-text: #f1f5f9;
  --login-muted: rgba(203, 213, 225, 0.72);
  --login-gold: #38bdf8;
  --login-gold-light: #bae6fd;
  --login-danger: #ff9c94;

  color-scheme: dark;
  position: relative;
  min-height: 100vh;
  min-height: 100svh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--login-bg);
  color: var(--login-text);
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  -webkit-font-smoothing: antialiased;
}

.login-aurora {
  position: absolute;
  inset: -12%;
  pointer-events: none;
  background:
    radial-gradient(680px 460px at 50% 34%, rgba(56, 189, 248, 0.18), transparent 72%),
    radial-gradient(780px 540px at 16% 18%, rgba(99, 102, 241, 0.18), transparent 68%),
    radial-gradient(700px 520px at 84% 82%, rgba(14, 165, 233, 0.14), transparent 70%),
    linear-gradient(180deg, #090d18 0%, #070a12 60%, #0b1120 100%);
}

.login-grid-sheen {
  position: absolute;
  inset: 0;
  pointer-events: none;
  background-image:
    linear-gradient(rgba(255, 255, 255, 0.025) 1px, transparent 1px),
    linear-gradient(90deg, rgba(255, 255, 255, 0.025) 1px, transparent 1px);
  background-size: 56px 56px;
  mask-image: radial-gradient(ellipse 72% 62% at 50% 48%, #000 18%, transparent 80%);
  -webkit-mask-image: radial-gradient(ellipse 72% 62% at 50% 48%, #000 18%, transparent 80%);
}

.login-stars {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}

.login-header {
  position: relative;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 24px clamp(20px, 4.5vw, 48px);
}

.login-wordmark {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  color: var(--login-text);
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.login-wordmark-mark {
  width: 24px;
  height: 24px;
  color: var(--login-gold);
}

.login-env-pill {
  padding: 5px 12px;
  border: 1px solid rgba(255, 255, 255, 0.1);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.045);
  color: var(--login-muted);
  font-size: 11.5px;
  letter-spacing: 0.04em;
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
}

.login-stage {
  position: relative;
  z-index: 2;
  flex: 1;
  display: grid;
  place-items: center;
  padding: 8px 20px 28px;
}

.login-card {
  width: min(100%, 420px);
  padding: 36px 32px 30px;
  border: 1px solid var(--login-border);
  border-radius: 26px;
  background: var(--login-card-bg);
  backdrop-filter: blur(32px) saturate(1.45);
  -webkit-backdrop-filter: blur(32px) saturate(1.45);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.12),
    0 28px 80px rgba(0, 0, 0, 0.56),
    0 0 0 1px rgba(56, 189, 248, 0.09);
  animation: login-card-in 420ms cubic-bezier(0.16, 1, 0.3, 1);
}

.login-card-top {
  display: grid;
  justify-items: center;
  text-align: center;
  margin-bottom: 28px;
}

.login-brand-orb {
  display: inline-grid;
  place-items: center;
  width: 62px;
  height: 62px;
  margin-bottom: 16px;
  border-radius: 20px;
  background: radial-gradient(circle at 30% 25%, rgba(125, 211, 252, 0.28), rgba(56, 189, 248, 0.08) 72%);
  border: 1px solid rgba(125, 211, 252, 0.34);
  box-shadow: 0 12px 34px rgba(56, 189, 248, 0.22), inset 0 1px 0 rgba(224, 242, 254, 0.32);
}

.login-brand-symbol {
  width: 34px;
  height: 34px;
  color: var(--login-gold-light);
}

.login-card-top h1 {
  margin: 0;
  font-size: 26px;
  font-weight: 650;
  letter-spacing: 0.02em;
  text-indent: 0;
  color: #f8fafc;
  line-height: 1.25;
}

.login-subtitle {
  margin: 8px 0 0;
  font-size: 13px;
  letter-spacing: 0.08em;
  color: var(--login-muted);
}

.login-form {
  display: grid;
  gap: 18px;
}

.login-field {
  display: grid;
  gap: 8px;
}

.login-field label {
  font-size: 12px;
  font-weight: 500;
  letter-spacing: 0.04em;
  color: rgba(235, 232, 224, 0.78);
}

.login-input-wrap {
  position: relative;
  display: flex;
  align-items: center;
}

.login-input-icon {
  position: absolute;
  left: 14px;
  display: inline-grid;
  place-items: center;
  width: 18px;
  height: 18px;
  color: rgba(214, 219, 228, 0.48);
  pointer-events: none;
  transition: color 180ms ease;
}

.login-input-icon :deep(.ws-icon) {
  width: 16px;
  height: 16px;
}

.login-input-wrap input {
  width: 100%;
  height: 48px;
  min-height: 48px;
  box-sizing: border-box;
  padding: 0 14px 0 42px;
  border: 1px solid var(--login-border);
  border-radius: 14px;
  background: var(--login-input-bg);
  color: var(--login-text);
  font-size: 14.5px;
  outline: none;
  transition: border-color 180ms ease, background-color 180ms ease, box-shadow 180ms ease;
}

.login-input-wrap.has-toggle input {
  padding-right: 46px;
}

.login-input-wrap input::placeholder {
  color: rgba(206, 212, 222, 0.36);
}

.login-input-wrap input:hover:not(:disabled) {
  border-color: var(--login-border-hover);
  background: rgba(255, 255, 255, 0.075);
}

.login-input-wrap input:focus {
  border-color: rgba(56, 189, 248, 0.65);
  background: rgba(255, 255, 255, 0.09);
  box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.18);
}

.login-input-wrap:focus-within .login-input-icon {
  color: var(--login-gold-light);
}

.login-input-wrap input:-webkit-autofill {
  -webkit-text-fill-color: var(--login-text);
  -webkit-box-shadow: 0 0 0 1000px #181c26 inset;
  caret-color: var(--login-text);
}

.login-factor-input {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 16px;
  letter-spacing: 0.14em;
}

.login-eye {
  position: absolute;
  right: 8px;
  display: inline-grid;
  place-items: center;
  width: 34px;
  height: 34px;
  padding: 0;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: rgba(214, 219, 228, 0.56);
  cursor: pointer;
  transition: color 160ms ease, background-color 160ms ease;
}

.login-eye:hover:not(:disabled) {
  color: var(--login-text);
  background: rgba(255, 255, 255, 0.08);
}

.login-eye :deep(.ws-icon) {
  width: 17px;
  height: 17px;
}

.login-mfa-banner {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 13px 14px;
  border: 1px solid rgba(56, 189, 248, 0.26);
  border-radius: 14px;
  background: rgba(56, 189, 248, 0.09);
}

.login-mfa-icon {
  display: inline-grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex: none;
  border-radius: 10px;
  background: rgba(56, 189, 248, 0.18);
  color: var(--login-gold-light);
}

.login-mfa-icon :deep(.ws-icon) {
  width: 16px;
  height: 16px;
}

.login-mfa-banner strong {
  display: block;
  font-size: 13px;
  font-weight: 600;
  color: var(--login-text);
}

.login-mfa-banner p {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--login-muted);
}

.login-error {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 0;
  padding: 11px 13px;
  border: 1px solid rgba(255, 130, 120, 0.28);
  border-radius: 12px;
  background: rgba(220, 68, 55, 0.13);
  color: var(--login-danger);
  font-size: 12.5px;
  line-height: 1.5;
}

.login-error :deep(.ws-icon) {
  width: 15px;
  height: 15px;
  flex: none;
  margin-top: 2px;
}

.login-submit {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  width: 100%;
  height: 48px;
  min-height: 48px;
  margin-top: 4px;
  padding: 0 20px;
  border: 0;
  border-radius: 14px;
  background: linear-gradient(180deg, #38bdf8 0%, #0071e3 100%);
  color: #ffffff;
  font-size: 14.5px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-indent: 0.08em;
  cursor: pointer;
  box-shadow: 0 10px 30px rgba(0, 113, 227, 0.36), inset 0 1px 0 rgba(255, 255, 255, 0.38);
  transition: transform 140ms cubic-bezier(0.16, 1, 0.3, 1), filter 180ms ease, box-shadow 180ms ease;
}

.login-submit:hover:not(:disabled) {
  filter: brightness(1.06);
  box-shadow: 0 12px 34px rgba(56, 189, 248, 0.42), inset 0 1px 0 rgba(255, 255, 255, 0.48);
}

.login-submit:active:not(:disabled) {
  transform: scale(0.985);
}

.login-submit:disabled {
  opacity: 0.65;
  cursor: not-allowed;
}

.login-submit-arrow {
  position: absolute;
  right: 16px;
  width: 17px;
  height: 17px;
  opacity: 0.82;
}

.login-spinner {
  width: 15px;
  height: 15px;
  border: 2px solid rgba(255, 255, 255, 0.35);
  border-top-color: #ffffff;
  border-radius: 50%;
  animation: login-spin 0.7s linear infinite;
}

.login-restart {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 36px;
  padding: 6px 12px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--login-muted);
  font-size: 12.5px;
  cursor: pointer;
  transition: color 160ms ease, background-color 160ms ease;
}

.login-restart:hover:not(:disabled) {
  color: var(--login-text);
  background: rgba(255, 255, 255, 0.06);
}

.login-restart :deep(.ws-icon) {
  width: 15px;
  height: 15px;
}

.login-page :is(button, input):focus-visible {
  outline: 2px solid var(--login-gold);
  outline-offset: 2px;
}

.login-footer {
  position: relative;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  padding: 0 24px 26px;
  color: rgba(212, 217, 228, 0.48);
  font-size: 11.5px;
  letter-spacing: 0.14em;
}

.login-footer-line {
  width: 28px;
  height: 1px;
  background: rgba(255, 255, 255, 0.14);
}

@keyframes login-card-in {
  from { opacity: 0; transform: translateY(14px) scale(0.98); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}

@keyframes login-spin {
  to { transform: rotate(360deg); }
}

@media (max-width: 480px) {
  .login-header { padding: 18px 20px; }
  .login-card { padding: 28px 22px 24px; border-radius: 22px; }
  .login-card-top h1 { font-size: 24px; }
  .login-footer { letter-spacing: 0.06em; font-size: 11px; }
}

@media (prefers-reduced-motion: reduce) {
  .login-card, .login-spinner { animation: none; }
  .login-submit { transition: none; }
}
</style>
