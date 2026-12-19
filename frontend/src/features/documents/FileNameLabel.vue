<script lang="ts">
// Shared by every file name on the page: closing the previous tooltip before opening another.
let openTooltip: (() => void) | null = null
</script>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { fileNameParts } from './graphemes'

const props = defineProps<{ name: string }>()
const parts = computed(() => fileNameParts(props.name))
const label = ref<HTMLElement | null>(null)
const interactiveParent = ref(false)
const tooltip = ref(false)
const tooltipElement = ref<HTMLElement | null>(null)
const position = ref({ left: '0px', top: '0px', maxWidth: '0px' })
let focusOwner: HTMLElement | null = null
// Page-level listeners exist only while a tooltip is shown; a long file list no longer runs
// one scroll handler per card on every scrolled frame.
function hide() {
  if (openTooltip === hide) openTooltip = null
  tooltip.value = false
  window.removeEventListener('scroll', hide, true); window.removeEventListener('resize', hide)
}
function show() {
  const element = label.value
  if (!element || !props.name) return
  // Only a shortened name needs the full-name tooltip, and only one tooltip is ever open.
  const start = element.querySelector<HTMLElement>('.file-name-start')
  if (!start || start.scrollWidth <= start.clientWidth) return
  if (openTooltip && openTooltip !== hide) openTooltip()
  openTooltip = hide
  const rect = element.getBoundingClientRect()
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - 160))
  position.value = { left: `${left}px`, top: `${Math.max(8, rect.bottom + 6)}px`,
    maxWidth: `${Math.max(0, window.innerWidth - left - 8)}px` }
  tooltip.value = true
  window.addEventListener('scroll', hide, true); window.addEventListener('resize', hide)
  const name = props.name
  void nextTick(() => {
    if (!tooltip.value || props.name !== name || !tooltipElement.value) return
    const height = tooltipElement.value.getBoundingClientRect().height
    position.value.top = `${Math.max(8, Math.min(rect.bottom + 6, window.innerHeight - height - 8))}px`
  })
}
function blur(event: FocusEvent) { if (!(event.relatedTarget instanceof Node) || !focusOwner?.contains(event.relatedTarget)) hide() }
function escape(event: KeyboardEvent) { if (event.key === 'Escape') hide() }
onMounted(() => {
  focusOwner = label.value?.parentElement?.closest<HTMLElement>('button,a[href],label,[tabindex]') || null
  interactiveParent.value = Boolean(focusOwner)
  focusOwner?.addEventListener('focusin', show)
  focusOwner?.addEventListener('focusout', blur)
  focusOwner?.addEventListener('keydown', escape)
})
watch(() => props.name, hide)
onBeforeUnmount(() => {
  hide(); focusOwner?.removeEventListener('focusin', show); focusOwner?.removeEventListener('focusout', blur)
  focusOwner?.removeEventListener('keydown', escape)
})
</script>

<template>
  <span ref="label" class="file-name-label" :title="name" :tabindex="interactiveParent ? undefined : 0"
    @focus="show" @blur="blur" @keydown="escape" @mouseenter="show" @mouseleave="hide">
    <span class="file-name-accessible">{{ name }}</span>
    <span class="file-name-parts" aria-hidden="true"><span v-if="parts.start" class="file-name-start">{{ parts.start }}</span><span class="file-name-end">{{ parts.end }}</span></span>
    <span v-if="tooltip" ref="tooltipElement" class="file-name-tooltip" aria-hidden="true" :style="position">{{ name }}</span>
  </span>
</template>

<style scoped>
.file-name-label { display: inline-block; vertical-align: bottom; min-width: 0; max-width: 100%; text-align: inherit; line-height: inherit; }
.file-name-parts { display: flex; max-width: 100%; min-width: 0; align-items: baseline; }
.file-name-start { flex: 0 1 auto; min-width: 1.5em; overflow: hidden; text-overflow: ellipsis; white-space: pre; }
.file-name-end { flex: 0 0 auto; min-width: 0; max-width: 100%; white-space: pre-wrap; overflow-wrap: anywhere; }
.file-name-start + .file-name-end { max-width: calc(100% - 1.5em); }
.file-name-accessible { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; user-select: none; }
.file-name-label:focus-visible { outline: none; border-radius: 3px; box-shadow: inset 0 0 0 2px var(--mra-accent); }
.file-name-tooltip { position: fixed; z-index: 1000; box-sizing: border-box; width: max-content; padding: 8px 12px; border-radius: 8px; background: var(--mra-surface, #fcfcfb); color: var(--mra-text, #262625); box-shadow: 0 6px 24px rgb(0 0 0 / 18%); white-space: pre-wrap; overflow-wrap: anywhere; font: 13px/1.5 var(--mra-font, sans-serif); font-weight: var(--mra-weight-body, 400); pointer-events: none; user-select: none; }
@media (forced-colors: active) { .file-name-label:focus-visible { outline: 2px solid Highlight; } .file-name-tooltip { outline: 1px solid CanvasText; } }
</style>
