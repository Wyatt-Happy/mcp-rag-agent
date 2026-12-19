<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import UiIcon from '../../ui/UiIcon.vue'

const props = defineProps<{ text: string; compact: boolean; streaming: boolean }>()
const emit = defineEmits<{ expand: [] }>()
const viewport = ref<HTMLElement>()
const following = ref(true)
const copyState = ref<'idle' | 'copied' | 'error'>('idle')
const paragraphs = computed(() => props.text.split(/\n\n+/))
let copyTimer: ReturnType<typeof setTimeout> | undefined
let copyRequest = 0

function scrollToLatest() {
  const element = viewport.value
  if (element) element.scrollTop = element.scrollHeight
}
function followLatest() {
  following.value = true
  scrollToLatest()
}
function trackReading() {
  const element = viewport.value
  if (element) following.value = element.scrollHeight - element.scrollTop - element.clientHeight <= 24
}
watch([viewport, () => props.text], () => {
  if (props.compact && following.value) scrollToLatest()
}, { flush: 'post' })
watch(() => props.compact, compact => {
  const element = viewport.value
  if (!element) return
  if (compact) followLatest()
  else if (!props.streaming) element.scrollTop = 0
}, { flush: 'post' })

async function copyReasoning() {
  const request = ++copyRequest
  clearTimeout(copyTimer)
  try {
    await navigator.clipboard.writeText(props.text)
    if (request !== copyRequest) return
    copyState.value = 'copied'
  } catch {
    if (request !== copyRequest) return
    copyState.value = 'error'
  }
  copyTimer = setTimeout(() => { copyState.value = 'idle' }, 2500)
}
onBeforeUnmount(() => { copyRequest += 1; clearTimeout(copyTimer) })
</script>

<template>
  <div class="timeline-reasoning" :data-compact="compact" :data-streaming="streaming">
    <div class="timeline-reasoning-heading">
      <span class="timeline-reasoning-title">
        <span v-if="streaming" class="timeline-reasoning-dot" aria-hidden="true"></span>
        <span>模型思考</span>
      </span>
      <button type="button" class="timeline-reasoning-copy" :aria-label="copyState === 'copied' ? '已复制思考文本' : '复制思考文本'"
        :title="copyState === 'copied' ? '已复制' : '复制思考文本'" @click="copyReasoning">
        <UiIcon :name="copyState === 'copied' ? 'check' : 'copy'" />
      </button>
    </div>
    <div ref="viewport" class="timeline-reasoning-scroll" tabindex="0" aria-label="模型思考文本" @scroll.passive="trackReading">
      <p v-for="(paragraph, index) in paragraphs" :key="index">{{ paragraph }}</p>
    </div>
    <div v-if="compact" class="timeline-reasoning-actions">
      <button v-if="!following" type="button" @click="followLatest">↓ 跟随最新思考</button>
      <button type="button" @click="emit('expand')">展开完整思考</button>
    </div>
    <p v-if="copyState === 'error'" class="timeline-reasoning-feedback" role="status">可选中文本后手动复制</p>
  </div>
</template>

<style scoped>
.timeline-reasoning {
  min-width: 0;
  margin: 4px 0 2px;
  padding: 8px 12px;
  border: 1px solid color-mix(in srgb, var(--border) 78%, transparent);
  border-left: 2.5px solid color-mix(in srgb, var(--muted) 42%, transparent);
  border-radius: 10px;
  background: color-mix(in srgb, var(--surface2) 44%, var(--surface));
  color: var(--text);
  font-size: 12.5px;
  line-height: 1.65;
}
.timeline-reasoning[data-streaming="true"] {
  border-left-color: var(--role-doc, #2563eb);
}
.timeline-reasoning-heading,
.timeline-reasoning-actions { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.timeline-reasoning-heading { color: var(--muted); font-size: 11px; font-weight: 600; margin-bottom: 4px; }
.timeline-reasoning-title { display: inline-flex; align-items: center; gap: 6px; }
.timeline-reasoning-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--role-doc, #2563eb);
  animation: reasoning-dot-pulse 1.5s ease-in-out infinite;
}
@keyframes reasoning-dot-pulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: .42; transform: scale(.86); } }
.timeline-reasoning-actions { flex-wrap: wrap; justify-content: flex-end; gap: 6px; margin-top: 6px; font-size: 11px; color: var(--muted); }
.timeline-reasoning button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 0;
  padding: 3px 8px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font: inherit;
  transition: background-color 150ms ease, color 150ms ease;
}
.timeline-reasoning button.timeline-reasoning-copy {
  width: 24px;
  height: 24px;
  padding: 0;
  border-radius: 6px;
}
.timeline-reasoning-actions button {
  background: color-mix(in srgb, var(--surface) 82%, transparent);
}
.timeline-reasoning button:hover { background: var(--primary-soft); color: var(--text); }
.timeline-reasoning button:focus-visible,
.timeline-reasoning-scroll:focus-visible { outline: 2px solid var(--green); outline-offset: 2px; }
.timeline-reasoning-copy svg { width: 13px; height: 13px; vertical-align: middle; }
.timeline-reasoning-scroll {
  max-height: 280px;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: var(--muted);
}
.timeline-reasoning[data-compact="true"] .timeline-reasoning-scroll {
  max-height: 92px;
  -webkit-mask-image: linear-gradient(to bottom, #000 62%, transparent 100%);
  mask-image: linear-gradient(to bottom, #000 62%, transparent 100%);
}
.timeline-reasoning-scroll p { margin: 0 0 6px; }
.timeline-reasoning-scroll p:last-child { margin-bottom: 0; }
.timeline-reasoning-feedback { margin: 4px 0 0; font-size: 11px; color: var(--muted); }
@media (prefers-reduced-motion: reduce) {
  .timeline-reasoning-dot { animation: none; }
}
@media (forced-colors: active) {
  .timeline-reasoning button:focus-visible,
  .timeline-reasoning-scroll:focus-visible { outline-color: Highlight; }
}
</style>
