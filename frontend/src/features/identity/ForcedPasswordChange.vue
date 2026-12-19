<script setup lang="ts">
import BrandSymbol from '../../ui/BrandSymbol.vue'
import UiIcon from '../../ui/UiIcon.vue'
import SelfPasswordChange from './SelfPasswordChange.vue'
import { cardTilt as vCardTilt } from '../../ui/motionDirectives'

defineProps<{
  ownerId: number
  getCsrf: (current?: () => boolean) => Promise<Record<string, string>>
  mfaEnabled?: boolean
  busy?: boolean
}>()

const emit = defineEmits<{
  changed: []
  identityExpired: []
  signOut: []
}>()
</script>

<template>
  <main class="forced-password-page" aria-labelledby="forced-password-heading">
    <div class="forced-aurora" aria-hidden="true"></div>
    <div class="forced-backdrop-scrim" aria-hidden="true"></div>

    <div class="forced-top-brand">
      <BrandSymbol class="forced-brand-mark" />
      <span>MCP RAG Agent</span>
    </div>

    <section v-card-tilt="{ maxTilt: 3, shift: 2.5 }" class="forced-password-modal" role="dialog" aria-modal="true" aria-labelledby="forced-password-heading">
      <header class="forced-modal-header">
        <div class="forced-shield-orb" aria-hidden="true">
          <UiIcon name="shield" />
        </div>
        <span class="forced-modal-pill">安全引导 · 更新初始密码</span>
        <h1 id="forced-password-heading">首次登录请修改密码</h1>
        <p>为了保护账号与资料安全，请先设置新密码。修改成功后将返回登录页重新验证。</p>
      </header>

      <div class="forced-modal-body">
        <SelfPasswordChange
          :key="ownerId"
          :owner-id="ownerId"
          :get-csrf="getCsrf"
          :mfa-enabled="mfaEnabled"
          forced
          @password-changed="emit('changed')"
          @identity-expired="emit('identityExpired')"
        />
      </div>

      <footer class="forced-modal-footer">
        <button type="button" class="forced-signout" :disabled="busy" @click="emit('signOut')">
          <UiIcon name="logout" />
          <span>退出并重新登录</span>
        </button>
      </footer>
    </section>
  </main>
</template>

<style scoped>
.forced-password-page {
  --fp-text: #f3efe6;
  --fp-muted: rgba(212, 217, 228, 0.7);
  --fp-gold: #d6b274;
  --fp-gold-light: #edd39c;

  color-scheme: dark;
  position: relative;
  min-height: 100vh;
  min-height: 100dvh;
  box-sizing: border-box;
  display: grid;
  place-items: center;
  padding: clamp(20px, 5vw, 48px) 16px;
  background: #090b10;
  color: var(--fp-text);
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  -webkit-font-smoothing: antialiased;
  overflow-x: clip;
}

.forced-aurora {
  position: fixed;
  inset: -12%;
  pointer-events: none;
  background:
    radial-gradient(680px 460px at 50% 24%, rgba(214, 178, 116, 0.14), transparent 72%),
    radial-gradient(740px 520px at 14% 78%, rgba(77, 132, 214, 0.15), transparent 68%),
    radial-gradient(620px 480px at 88% 20%, rgba(120, 112, 220, 0.12), transparent 70%),
    linear-gradient(180deg, #0b0e14 0%, #090b10 100%);
}

.forced-backdrop-scrim {
  position: fixed;
  inset: 0;
  pointer-events: none;
  background: radial-gradient(circle at center, transparent 15%, rgba(0, 0, 0, 0.45) 100%);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
}

.forced-top-brand {
  position: fixed;
  top: 22px;
  left: clamp(20px, 4vw, 42px);
  z-index: 2;
  display: inline-flex;
  align-items: center;
  gap: 9px;
  color: rgba(243, 239, 230, 0.85);
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: 0.14em;
}

.forced-brand-mark {
  width: 22px;
  height: 22px;
  color: var(--fp-gold);
}

.forced-password-modal {
  position: relative;
  z-index: 3;
  box-sizing: border-box;
  width: min(100%, 476px);
  margin: auto;
  padding: 32px 30px 24px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 26px;
  background: rgba(20, 24, 33, 0.78);
  backdrop-filter: blur(32px) saturate(1.45);
  -webkit-backdrop-filter: blur(32px) saturate(1.45);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.11),
    0 32px 84px rgba(0, 0, 0, 0.6),
    0 0 0 1px rgba(214, 178, 116, 0.05);
  animation: forced-modal-in 380ms cubic-bezier(0.16, 1, 0.3, 1);
}

.forced-modal-header {
  display: grid;
  justify-items: center;
  text-align: center;
  margin-bottom: 22px;
}

.forced-shield-orb {
  display: inline-grid;
  place-items: center;
  width: 52px;
  height: 52px;
  margin-bottom: 14px;
  border-radius: 17px;
  background: linear-gradient(145deg, rgba(237, 211, 156, 0.2), rgba(214, 178, 116, 0.06));
  border: 1px solid rgba(214, 178, 116, 0.3);
  color: var(--fp-gold-light);
  box-shadow: 0 10px 28px rgba(214, 178, 116, 0.14);
}

.forced-shield-orb :deep(.ws-icon) {
  width: 24px;
  height: 24px;
}

.forced-modal-pill {
  display: inline-flex;
  align-items: center;
  padding: 3px 11px;
  margin-bottom: 10px;
  border: 1px solid rgba(214, 178, 116, 0.24);
  border-radius: 999px;
  background: rgba(214, 178, 116, 0.09);
  color: var(--fp-gold-light);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
}

.forced-modal-header h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 600;
  letter-spacing: -0.015em;
  color: #f8f5ee;
  line-height: 1.3;
}

.forced-modal-header p {
  margin: 8px 0 0;
  max-width: 380px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--fp-muted);
}

.forced-modal-body {
  display: grid;
}

.forced-modal-footer {
  display: flex;
  justify-content: center;
  margin-top: 18px;
  padding-top: 16px;
  border-top: 1px solid rgba(255, 255, 255, 0.09);
}

.forced-signout {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  min-height: 36px;
  padding: 6px 14px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--fp-muted);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: color 160ms ease, background-color 160ms ease;
}

.forced-signout:hover:not(:disabled) {
  color: var(--fp-text);
  background: rgba(255, 255, 255, 0.07);
}

.forced-signout:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.forced-signout :deep(.ws-icon) {
  width: 15px;
  height: 15px;
}

@keyframes forced-modal-in {
  from { opacity: 0; transform: translateY(14px) scale(0.97); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}

@media (max-width: 480px) {
  .forced-top-brand { position: static; margin-bottom: 14px; }
  .forced-password-page { align-content: center; }
  .forced-password-modal { padding: 26px 20px 20px; border-radius: 22px; }
  .forced-modal-header h1 { font-size: 20px; }
}

@media (prefers-reduced-motion: reduce) {
  .forced-password-modal { animation: none; }
}
</style>
