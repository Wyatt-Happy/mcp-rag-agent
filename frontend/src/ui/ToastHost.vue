<script setup lang="ts">
import UiIcon from './UiIcon.vue'
import { useToast, type ToastTone } from './useToast'

defineProps<{ reduceMotion?: boolean }>()
const { toasts } = useToast()

function iconFor(tone: ToastTone) {
  if (tone === 'success') return 'check-circle'
  if (tone === 'error') return 'alert'
  return 'info'
}
</script>

<template>
  <Teleport to="body">
    <div class="mra-toast-host" :class="{ 'is-still': reduceMotion }" role="region" aria-label="状态提示" aria-live="polite">
      <TransitionGroup name="mra-toast">
        <div v-for="item in toasts" :key="item.id" class="mra-toast-pill" :class="`is-${item.tone}`" :role="item.tone === 'error' ? 'alert' : 'status'">
          <span class="mra-toast-icon" aria-hidden="true"><UiIcon :name="iconFor(item.tone)" /></span>
          <span class="mra-toast-text">{{ item.message }}</span>
        </div>
      </TransitionGroup>
    </div>
  </Teleport>
</template>

<style scoped>
.mra-toast-host {
  position: fixed;
  top: max(18px, env(safe-area-inset-top));
  left: 50%;
  z-index: 95;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  width: min(calc(100vw - 32px), 440px);
  transform: translateX(-50%);
  pointer-events: none;
}
.mra-toast-pill {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  max-width: 100%;
  padding: 9px 15px 9px 12px;
  border: 1px solid color-mix(in srgb, var(--border) 90%, transparent);
  border-radius: 999px;
  background: color-mix(in srgb, var(--surface) 84%, transparent);
  color: var(--text);
  font: 500 13px/1.4 var(--ws-font, system-ui, sans-serif);
  letter-spacing: -0.005em;
  backdrop-filter: blur(20px) saturate(1.45);
  -webkit-backdrop-filter: blur(20px) saturate(1.45);
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.14), 0 2px 6px rgba(15, 23, 42, 0.06);
}
:root[data-mra-appearance="dark"] .mra-toast-pill {
  background: rgba(24, 29, 38, 0.84);
  border-color: rgba(255, 255, 255, 0.13);
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.5), 0 2px 8px rgba(0, 0, 0, 0.3);
}
.mra-toast-icon {
  display: inline-grid;
  place-items: center;
  flex: none;
  width: 18px;
  height: 18px;
  color: var(--blue, #0066cc);
}
.mra-toast-icon :deep(.ws-icon) { width: 16px; height: 16px; }
.mra-toast-pill.is-success .mra-toast-icon { color: var(--green, #1f8a4c); }
.mra-toast-pill.is-error .mra-toast-icon { color: var(--red, #d92d20); }
.mra-toast-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.mra-toast-enter-active { transition: opacity 220ms cubic-bezier(0.16, 1, 0.3, 1), transform 260ms cubic-bezier(0.16, 1, 0.3, 1); }
.mra-toast-leave-active { transition: opacity 160ms ease-in, transform 180ms ease-in; }
.mra-toast-enter-from { opacity: 0; transform: translateY(-10px) scale(0.96); }
.mra-toast-leave-to { opacity: 0; transform: translateY(-6px) scale(0.96); }
.mra-toast-move { transition: transform 220ms cubic-bezier(0.16, 1, 0.3, 1); }

.is-still .mra-toast-enter-active,
.is-still .mra-toast-leave-active,
.is-still .mra-toast-move { transition: none; }
.is-still .mra-toast-enter-from,
.is-still .mra-toast-leave-to { opacity: 1; transform: none; }

@media (prefers-reduced-motion: reduce) {
  .mra-toast-enter-active,
  .mra-toast-leave-active,
  .mra-toast-move { transition: none; }
  .mra-toast-enter-from,
  .mra-toast-leave-to { opacity: 1; transform: none; }
}
</style>
