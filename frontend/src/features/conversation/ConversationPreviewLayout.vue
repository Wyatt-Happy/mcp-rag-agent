<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps<{ open: boolean; contextKey: string | number; reduceMotion?: boolean; dismissOnOutside?: boolean }>()
const emit = defineEmits<{ dismiss: [] }>()
const layout = ref<HTMLElement | null>(null)
const chat = ref<HTMLElement | null>(null)
const preview = ref<HTMLElement | null>(null)
const separator = ref<HTMLElement | null>(null)
const previewEntry = ref<HTMLButtonElement | null>(null)
const width = ref(0)
const ratio = ref(50)
const collapsed = ref(false)
const dragging = ref(false)
const dismissArmed = ref(false)
const minimumPane = 320
const separatorWidth = 8
const dismissRatio = 82
const narrow = computed(() => width.value < minimumPane * 2 + separatorWidth)
const visible = computed(() => props.open && !collapsed.value)
const usableWidth = computed(() => Math.max(1, width.value - separatorWidth))
const minimumRatio = computed(() => Math.min(50, minimumPane / usableWidth.value * 100))
const maximumRatio = computed(() => 100 - minimumRatio.value)
const displayedRatio = computed(() => clampRatio(ratio.value))
const columns = computed(() => visible.value && !narrow.value
  ? `minmax(0, ${displayedRatio.value}fr) ${separatorWidth}px minmax(0, ${100 - displayedRatio.value}fr)`
  : 'minmax(0, 1fr)')
let lastExpandedRatio = 50
let returnFocus: HTMLElement | null = null
let observer: ResizeObserver | undefined
let alive = true
let generation = 0
let drag: {
  pointerId: number; startX: number; startRatio: number; previousRatio: number; previousCollapsed: boolean;
  candidate: number; target: HTMLElement; cursor: string; cursorPriority: string; selection: string; selectionPriority: string;
} | null = null

function clampRatio(value: number) { return Math.max(minimumRatio.value, Math.min(maximumRatio.value, value)) }
function rememberFocus() {
  const active = document.activeElement
  if (active instanceof HTMLElement && chat.value?.contains(active)) returnFocus = active
}
function focusEntry() {
  const current = generation
  void nextTick(() => {
    if (!alive || generation !== current) return
    if (returnFocus?.isConnected && !returnFocus.closest('[hidden], [inert]')) returnFocus.focus({ preventScroll: true })
    else (previewEntry.value || chat.value)?.focus({ preventScroll: true })
  })
}
function hidePreview() {
  const active = document.activeElement
  const needsFocus = active instanceof Node && (preview.value?.contains(active) || active === separator.value)
  collapsed.value = true
  emit('dismiss')
  if (needsFocus) focusEntry()
}
function focusPreview() {
  const current = generation
  void nextTick(() => {
    if (!alive || generation !== current || !visible.value || !narrow.value) return
    const first = focusable()[0]
    ;(first || preview.value)?.focus({ preventScroll: true })
  })
}
function reopen() {
  if (!props.open) return
  rememberFocus()
  ratio.value = clampRatio(lastExpandedRatio)
  collapsed.value = false
  if (narrow.value) focusPreview()
}
function measure() {
  const next = layout.value?.getBoundingClientRect().width || 0
  if (drag && next !== width.value) finishDrag(false)
  width.value = next
}
function startDrag(event: PointerEvent) {
  if (!visible.value || narrow.value || drag || event.button !== 0) return
  const target = event.currentTarget
  if (!(target instanceof HTMLElement)) return
  event.preventDefault()
  rememberFocus()
  const style = document.documentElement.style
  drag = {
    pointerId: event.pointerId, startX: event.clientX, startRatio: displayedRatio.value,
    previousRatio: ratio.value, previousCollapsed: collapsed.value, candidate: displayedRatio.value, target,
    cursor: style.getPropertyValue('cursor'), cursorPriority: style.getPropertyPriority('cursor'),
    selection: style.getPropertyValue('user-select'), selectionPriority: style.getPropertyPriority('user-select'),
  }
  dragging.value = true
  style.setProperty('cursor', 'col-resize')
  style.setProperty('user-select', 'none')
  target.focus({ preventScroll: true })
  window.addEventListener('pointermove', moveDrag, true)
  window.addEventListener('pointerup', endDrag, true)
  window.addEventListener('pointercancel', cancelPointer, true)
  window.addEventListener('blur', cancelDrag)
  window.addEventListener('keydown', dragKey, true)
  try { target.setPointerCapture(event.pointerId) }
  catch { finishDrag(false) }
}
function moveDrag(event: PointerEvent) {
  if (!drag || drag.pointerId !== event.pointerId) return
  event.preventDefault()
  drag.candidate = Math.max(0, Math.min(100, drag.startRatio + (event.clientX - drag.startX) / usableWidth.value * 100))
  dismissArmed.value = drag.candidate > dismissRatio
  ratio.value = clampRatio(dismissArmed.value ? dismissRatio + (drag.candidate - dismissRatio) * .2 : drag.candidate)
}
function restoreStyle(name: string, value: string, priority: string) {
  if (value) document.documentElement.style.setProperty(name, value, priority)
  else document.documentElement.style.removeProperty(name)
}
function finishDrag(commit: boolean) {
  const previous = drag
  if (!previous) return
  drag = null
  dragging.value = false
  dismissArmed.value = false
  window.removeEventListener('pointermove', moveDrag, true)
  window.removeEventListener('pointerup', endDrag, true)
  window.removeEventListener('pointercancel', cancelPointer, true)
  window.removeEventListener('blur', cancelDrag)
  window.removeEventListener('keydown', dragKey, true)
  restoreStyle('cursor', previous.cursor, previous.cursorPriority)
  restoreStyle('user-select', previous.selection, previous.selectionPriority)
  try { if (previous.target.hasPointerCapture(previous.pointerId)) previous.target.releasePointerCapture(previous.pointerId) }
  catch { /* A detached separator has already lost capture. */ }
  if (!commit) {
    ratio.value = previous.previousRatio
    collapsed.value = previous.previousCollapsed
  } else if (previous.candidate > dismissRatio) hidePreview()
  else {
    ratio.value = clampRatio(previous.candidate)
    lastExpandedRatio = ratio.value
  }
}
function endDrag(event: PointerEvent) {
  if (!drag || drag.pointerId !== event.pointerId) return
  moveDrag(event)
  finishDrag(true)
}
function cancelPointer(event: PointerEvent) { if (drag?.pointerId === event.pointerId) finishDrag(false) }
function cancelDrag() { finishDrag(false) }
function lostCapture(event: PointerEvent) { if (drag?.pointerId === event.pointerId) finishDrag(false) }
function dragKey(event: KeyboardEvent) {
  if (!drag || event.key !== 'Escape') return
  event.preventDefault()
  event.stopImmediatePropagation()
  finishDrag(false)
}
function resetRatio() {
  if (drag) finishDrag(false)
  ratio.value = 50
  lastExpandedRatio = 50
}
function separatorKey(event: KeyboardEvent) {
  if (drag || !visible.value || narrow.value) return
  if (event.key === 'Enter') { event.preventDefault(); hidePreview(); return }
  let next: number
  if (event.key === 'ArrowLeft') next = displayedRatio.value - 2
  else if (event.key === 'ArrowRight') next = displayedRatio.value + 2
  else if (event.key === 'Home') next = minimumRatio.value
  else if (event.key === 'End') next = maximumRatio.value
  else return
  event.preventDefault()
  ratio.value = clampRatio(next)
  lastExpandedRatio = ratio.value
}
function focusable() {
  return Array.from(preview.value?.querySelectorAll<HTMLElement>('button, a[href], input, select, textarea, iframe, [tabindex]') || [])
    .filter(element => element.tabIndex >= 0 && !element.matches(':disabled') && !element.closest('[hidden], [inert]'))
}
function drawerKey(event: KeyboardEvent) {
  if (!visible.value || drag) return
  if (narrow.value && event.key === 'Tab') {
    const elements = focusable()
    const first = elements[0], last = elements[elements.length - 1]
    if (!first) { event.preventDefault(); preview.value?.focus({ preventScroll: true }) }
    else if (event.shiftKey && (document.activeElement === first || document.activeElement === preview.value)) {
      event.preventDefault(); last.focus({ preventScroll: true })
    } else if (!event.shiftKey && (document.activeElement === last || document.activeElement === preview.value)) {
      event.preventDefault(); first.focus({ preventScroll: true })
    }
  }
}
function dismissKey(event: KeyboardEvent) {
  if (!alive || !visible.value || drag || event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return
  // Bubble after the existing menus/dialogs, even when focus stayed on the
  // opening card. Another visible modal owns Escape until it is dismissed.
  if (Array.from(document.querySelectorAll<HTMLElement>('dialog[open], [aria-modal="true"]'))
    .some(element => element !== preview.value && element.getClientRects().length > 0
      && (element.matches('dialog[open]') || !element.closest('[hidden], [inert]')))) return
  event.preventDefault()
  hidePreview()
}
function outsidePreview(event: PointerEvent) {
  if (!props.dismissOnOutside || !visible.value || drag || !(event.target instanceof Node)
      || preview.value?.contains(event.target) || separator.value?.contains(event.target)
      || event.target instanceof Element && event.target.closest('dialog[open]')) return
  hidePreview()
}
function drawerFocus(event: FocusEvent) {
  if (!visible.value || !narrow.value || drag || !(event.target instanceof Node) || preview.value?.contains(event.target)) return
  focusPreview()
}
watch(() => props.open, value => {
  generation++
  finishDrag(false)
  if (value) { rememberFocus(); collapsed.value = false; ratio.value = clampRatio(lastExpandedRatio); focusPreview() }
  else {
    const active = document.activeElement
    const needsFocus = active instanceof Node && (preview.value?.contains(active) || active === separator.value)
    collapsed.value = false
    if (needsFocus) focusEntry()
  }
}, { flush: 'sync' })
watch(() => props.contextKey, () => {
  generation++
  finishDrag(false)
  ratio.value = 50; lastExpandedRatio = 50; collapsed.value = false; returnFocus = null
  if (props.open) { rememberFocus(); focusPreview() }
}, { flush: 'sync' })
watch(narrow, value => {
  finishDrag(false)
  if (value && visible.value) { rememberFocus(); focusPreview() }
})
onMounted(() => {
  measure()
  if (typeof ResizeObserver !== 'undefined' && layout.value) { observer = new ResizeObserver(measure); observer.observe(layout.value) }
  window.addEventListener('resize', measure)
  window.addEventListener('keydown', dismissKey)
  document.addEventListener('focusin', drawerFocus)
  document.addEventListener('pointerdown', outsidePreview)
  if (props.open) { rememberFocus(); focusPreview() }
})
onBeforeUnmount(() => {
  alive = false; generation++; finishDrag(false); observer?.disconnect()
  window.removeEventListener('resize', measure)
  window.removeEventListener('keydown', dismissKey)
  document.removeEventListener('focusin', drawerFocus)
  document.removeEventListener('pointerdown', outsidePreview)
  returnFocus = null
})
defineExpose({ reopen })
</script>

<template>
  <div ref="layout" class="conversation-preview-layout" :class="{ 'preview-layout-dragging': dragging, 'preview-layout-narrow': narrow, 'preview-dismiss-armed': dismissArmed }"
    :data-reduced-motion="reduceMotion || undefined" :style="{ gridTemplateColumns: columns }">
    <div ref="chat" class="conversation-preview-chat" tabindex="-1" :inert="visible && narrow || undefined" :aria-hidden="visible && narrow || undefined">
      <button v-if="open && collapsed" ref="previewEntry" type="button" class="conversation-preview-reopen" @click="reopen">重新打开证据预览</button>
      <slot />
    </div>
    <div v-if="visible && !narrow" ref="separator" class="conversation-preview-separator" role="separator" tabindex="0"
      aria-label="调整对话与证据预览宽度" aria-orientation="vertical" :aria-valuemin="Math.round(minimumRatio)"
      :aria-valuemax="Math.round(maximumRatio)" :aria-valuenow="Math.round(displayedRatio)" :aria-valuetext="`对话占 ${Math.round(displayedRatio)}%`"
      aria-keyshortcuts="ArrowLeft ArrowRight Home End Enter" title="左右键调整，Home/End到边界，Enter收起预览；双击恢复均分"
      @pointerdown="startDrag" @lostpointercapture="lostCapture" @keydown="separatorKey" @dblclick="resetRatio" />
    <div v-if="visible && narrow" class="conversation-preview-backdrop" aria-hidden="true" @pointerdown.self="hidePreview" />
    <section v-show="visible" ref="preview" class="conversation-preview-pane" tabindex="-1" :inert="!visible || undefined"
      :aria-hidden="!visible || undefined" :role="narrow ? 'dialog' : 'region'" :aria-modal="visible && narrow || undefined"
      aria-label="证据预览" @keydown="drawerKey">
      <slot name="preview" />
    </section>
    <div v-if="dragging" class="conversation-preview-drag-shield" aria-hidden="true" />
    <span v-if="dismissArmed" class="conversation-preview-dismiss-hint" role="status">松手收起预览</span>
  </div>
</template>

<style scoped>
.conversation-preview-layout { position: relative; display: grid; grid-template-rows: minmax(0, 1fr); flex: 1; min-height: 0; min-width: 0; overflow: hidden; transition: grid-template-columns 260ms var(--ease); }
.conversation-preview-chat { position: relative; grid-area: 1 / 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; overflow: hidden; }
.conversation-preview-pane { grid-area: 1 / 3; position: relative; min-width: 0; min-height: 0; overflow: auto; padding: 16px; border-radius: 16px; background: var(--mra-surface); box-shadow: inset 0 0 0 1px var(--mra-border); overscroll-behavior: contain; transition: opacity 180ms ease-out, scale 200ms var(--ease); }
.preview-dismiss-armed .conversation-preview-pane { opacity: .45; scale: .985; }
.conversation-preview-dismiss-hint { grid-area: 1 / 3; z-index: 6; place-self: center start; margin-inline-start: 12px; padding: 5px 10px; border-radius: 999px; background: var(--text); color: var(--surface); box-shadow: var(--mra-shadow-popover); white-space: nowrap; font-size: 12px; pointer-events: none; }
.conversation-preview-pane :deep(.preview-drawer) { position: static; inset: auto; width: auto; max-width: none; height: auto; max-height: none; margin: 0; border: 0; padding: 0; background: transparent; box-shadow: none; }
.conversation-preview-separator { grid-area: 1 / 2; cursor: col-resize; touch-action: none; position: relative; min-width: 8px; }
.conversation-preview-separator::after { content: ''; position: absolute; inset: 12px 2px; border-radius: 4px; background: transparent; }
.conversation-preview-separator:hover::after, .conversation-preview-separator:focus-visible::after { background: var(--mra-focus); }
.conversation-preview-separator:focus-visible { outline: none; box-shadow: inset 0 0 0 2px var(--mra-accent); }
.conversation-preview-reopen { flex: 0 0 auto; align-self: flex-end; margin: 0 0 8px; background: var(--mra-surface); color: var(--mra-text); border: 0; border-radius: 8px; }
.conversation-preview-reopen:hover { background: var(--mra-surface-raised); }
.conversation-preview-reopen:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
.conversation-preview-drag-shield { grid-area: 1 / 3; z-index: 5; background: transparent; cursor: col-resize; touch-action: none; }
.preview-layout-dragging { transition: none; user-select: none; }
.preview-layout-dragging .conversation-preview-pane { overflow: hidden; }
.conversation-preview-backdrop { position: fixed; inset: 0; z-index: 30; background: var(--workspace-backdrop); }
.preview-layout-narrow .conversation-preview-pane { grid-area: auto; position: fixed; z-index: 31; inset: max(8px, env(safe-area-inset-top)) max(8px, env(safe-area-inset-right)) max(8px, env(safe-area-inset-bottom)) auto; width: min(38rem, calc(100vw - 16px)); max-height: calc(100dvh - 16px); box-shadow: 0 12px 48px rgb(20 20 18 / 18%), inset 0 0 0 1px var(--mra-border); }
@media (prefers-reduced-motion: no-preference) {
  .preview-layout-narrow:not([data-reduced-motion="true"]) .conversation-preview-pane:not([inert]) { animation: workspace-drawer-in 320ms var(--ease); }
}
.conversation-preview-layout[data-reduced-motion="true"],
.conversation-preview-layout[data-reduced-motion="true"] .conversation-preview-pane { transition: none; animation: none; scale: none; }
@media (prefers-reduced-motion: reduce) { .conversation-preview-layout, .conversation-preview-pane { transition: none; animation: none; scale: none; } }
@media (forced-colors: active) { .conversation-preview-separator:focus-visible, .conversation-preview-reopen:focus-visible { outline: 2px solid Highlight; } .conversation-preview-pane { outline: 1px solid CanvasText; } }
</style>
