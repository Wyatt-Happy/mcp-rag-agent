<script setup lang="ts">
// Shared waiting state: a ring turning in the centre of the page (or drawer) while what is
// behind it softens out of focus. The words stay for screen readers only, so a wait never
// flashes text at the user. `compact` is the small inline ring for menus and short lists.
defineProps<{ label: string; overlay?: boolean; compact?: boolean }>()
</script>

<template>
  <div class="ws-loading" :class="compact ? 'ws-loading-compact' : 'ws-loading-overlay'" role="status" aria-live="polite">
    <span class="ws-loading-orb" aria-hidden="true">
      <span class="ws-loading-ring"></span>
      <span class="ws-loading-ring-inner"></span>
    </span>
    <span class="ws-sr-only">{{ label }}</span>
  </div>
</template>

<style scoped>
.ws-loading { display: grid; place-items: center; }
/* Covers the nearest positioned area (main page, drawer, dialog) and softens it smoothly. */
.ws-loading-overlay {
  position: absolute; inset: 0; z-index: 30; min-height: 120px;
  background: color-mix(in srgb, var(--bg, #f3f1eb) 46%, transparent);
  backdrop-filter: blur(10px) saturate(1.25); -webkit-backdrop-filter: blur(10px) saturate(1.25);
  animation: ws-loading-in .26s var(--ease, cubic-bezier(0.16, 1, 0.3, 1)) 90ms both;
}
.ws-loading-compact { min-height: 36px; }
.ws-loading-orb { position: relative; display: inline-grid; place-items: center; width: 38px; height: 38px; }
.ws-loading-compact .ws-loading-orb { width: 18px; height: 18px; }
.ws-loading-ring {
  position: absolute; inset: 0;
  border: 2px solid color-mix(in srgb, var(--primary, #173b5e) 14%, transparent);
  border-top-color: var(--primary, #173b5e);
  border-radius: 50%; animation: ws-spin .9s cubic-bezier(0.45, 0.1, 0.55, 0.9) infinite;
}
.ws-loading-ring-inner {
  width: 62%; height: 62%;
  border: 1.5px solid transparent;
  border-bottom-color: var(--mra-brand, #b8883b);
  border-radius: 50%; animation: ws-spin-rev 1.15s cubic-bezier(0.45, 0.1, 0.55, 0.9) infinite;
}
.ws-loading-compact .ws-loading-ring { border-width: 1.8px; }
.ws-loading-compact .ws-loading-ring-inner { display: none; }
@keyframes ws-spin { to { transform: rotate(360deg); } }
@keyframes ws-spin-rev { to { transform: rotate(-360deg); } }
@keyframes ws-loading-in { from { opacity: 0; } to { opacity: 1; } }
@media (prefers-reduced-motion: reduce) {
  .ws-loading-ring, .ws-loading-ring-inner { animation-duration: 1.8s; }
  .ws-loading-overlay { animation: none; opacity: 1; }
}
</style>
