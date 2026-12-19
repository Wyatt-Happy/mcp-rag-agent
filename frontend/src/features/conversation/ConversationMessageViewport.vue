<script setup lang="ts">
import { nextTick, onBeforeUnmount, onBeforeUpdate, onMounted, onUpdated, ref, watch } from 'vue'

const props = defineProps<{ contextKey: string | number; prependKey?: string | number | null; reduceMotion?: boolean; tailInset?: number }>()
const viewport = ref<HTMLElement | null>(null)
const content = ref<HTMLElement | null>(null)
const distance = ref(0)
const paused = ref(false)
// Following only holds while the reader sits within about one line of the bottom.
const FOLLOW_SLACK = 28
type Tick = { key: string; text: string; element: HTMLElement }
const ticks = ref<Tick[]>([])
const activeTick = ref<string | null>(null)
const hoveredTick = ref<string | null>(null)
let tickFrame: number | null = null
type Anchor = { element: HTMLElement; key: string | null; offset: number }
type Position = { height: number; client: number; top: number; distance: number; anchor: Anchor | null }
type Basis = { position: Position; follow: boolean }
type Prepend = { ticket: number; position: Position; automatic: boolean }
let alive = true, epoch = 0, mounted = false, initializing = true, sequence = 0
let previous: Position | null = null, basis: Basis | null = null, prepend: Prepend | null = null
let frame: number | null = null, settleTimer: ReturnType<typeof setTimeout> | undefined
let resizeObserver: ResizeObserver | null = null
let touchHeld = false, scrollbarPointer: number | null = null
const gestures = new Set<string>()
const heldKeys = new Set<string>()
const scrollKeys = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '])

function messageElements() {
  return content.value ? Array.from(content.value.querySelectorAll<HTMLElement>('[data-message-id], [data-message-key], .conversation-turn')) : []
}

function readPosition(): Position | null {
  const area = viewport.value
  if (!area) return null
  const edge = area.getBoundingClientRect().top + area.clientTop
  const element = messageElements().find(message => message.getBoundingClientRect().bottom > edge)
  return {
    height: area.scrollHeight, client: area.clientHeight, top: area.scrollTop,
    distance: Math.max(0, area.scrollHeight - area.clientHeight - area.scrollTop),
    anchor: element ? { element, key: element.dataset.messageId ?? element.dataset.messageKey ?? null, offset: element.getBoundingClientRect().top - edge } : null,
  }
}

function remember() {
  const position = readPosition()
  if (!position) return
  previous = position
  distance.value = position.distance
  scheduleTicks()
}

// One tick per user message; the active one is the last question scrolled past the top edge.
function scheduleTicks() {
  if (tickFrame !== null || !alive) return
  tickFrame = requestAnimationFrame(() => { tickFrame = null; if (alive) readTicks() })
}
function readTicks() {
  const area = viewport.value
  const questions = content.value ? Array.from(content.value.querySelectorAll<HTMLElement>('.conversation-turn > .conversation-question:first-of-type')) : []
  const next = questions.map((element, index) => {
    const turn = element.closest<HTMLElement>('.conversation-turn')
    return { key: turn?.dataset.messageId ?? turn?.dataset.messageKey ?? String(index), text: (element.textContent || '').trim(), element }
  })
  const same = next.length === ticks.value.length && next.every((tick, index) => tick.key === ticks.value[index].key && tick.text === ticks.value[index].text)
  if (!same) ticks.value = next
  else next.forEach((tick, index) => { ticks.value[index].element = tick.element })
  if (!area || !next.length) { activeTick.value = null; return }
  const edge = area.getBoundingClientRect().top + area.clientHeight * 0.35
  let active = next[0].key
  for (const tick of next) { if (tick.element.getBoundingClientRect().top <= edge) active = tick.key; else break }
  activeTick.value = active
}
function jumpToTick(tick: Tick) {
  const area = viewport.value
  if (!area || !tick.element.isConnected) return
  cancelFollow(); clearSettle(); basis = null; paused.value = true
  const top = area.scrollTop + tick.element.getBoundingClientRect().top - area.getBoundingClientRect().top - 16
  const behavior = props.reduceMotion || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
  if (typeof area.scrollTo === 'function') area.scrollTo({ top: Math.max(0, top), behavior })
  else area.scrollTop = Math.max(0, top)
}
function tickPreview(text: string) { return text.length > 90 ? `${text.slice(0, 90)}…` : text }

function cancelFollow() {
  if (frame !== null) cancelAnimationFrame(frame)
  frame = null
}

function currentFollow(position: Position) {
  return !paused.value && !gestures.size && !prepend && position.distance <= FOLLOW_SLACK
}

function beforeLayout() {
  if (initializing || basis) return
  const actual = readPosition()
  const position = actual && previous && (actual.height !== previous.height || actual.client !== previous.client) ? previous : actual
  if (position) basis = { position, follow: currentFollow(position) }
}

function restoreAnchor(position: Position) {
  const area = viewport.value
  if (!area) return
  let anchor = position.anchor?.element
  if (anchor && !content.value?.contains(anchor)) {
    const key = position.anchor?.key
    anchor = key === null ? undefined : messageElements().find(message => (message.dataset.messageId ?? message.dataset.messageKey) === key)
  }
  if (anchor && position.anchor) {
    const edge = area.getBoundingClientRect().top + area.clientTop
    area.scrollTop += anchor.getBoundingClientRect().top - edge - position.anchor.offset
  } else {
    area.scrollTop = position.top + area.scrollHeight - position.height
  }
}

function scheduleFollow() {
  if (frame !== null || gestures.size || paused.value || prepend || initializing) return
  const generation = epoch
  frame = requestAnimationFrame(() => {
    frame = null
    if (!alive || generation !== epoch || gestures.size || paused.value || prepend || initializing) return
    const area = viewport.value
    if (area) area.scrollTop = Math.max(0, area.scrollHeight - area.clientHeight)
    remember()
  })
}

function afterLayout() {
  if (!alive || initializing) return
  const area = viewport.value
  const before = basis ?? (previous ? { position: previous, follow: currentFollow(previous) } : null)
  basis = null
  if (!area || !before) { remember(); return }
  const changed = area.scrollHeight !== before.position.height || area.clientHeight !== before.position.client
  if (prepend) {
    // Keep the same visible message, including loading-label and image reflow.
    restoreAnchor(before.position)
    const position = readPosition()
    if (position) prepend.position = position
    if (prepend.automatic) prepend = null
  } else if (changed && before.follow) scheduleFollow()
  remember()
}

function layoutChanged() {
  // ResizeObserver/load runs after layout; previous is the last *pre-layout*
  // measurement, never a new bottom distance computed from the taller content.
  afterLayout()
}

function clearSettle() { clearTimeout(settleTimer); settleTimer = undefined }

function completeGesture() {
  clearSettle()
  if (touchHeld || scrollbarPointer !== null || heldKeys.size) return
  gestures.clear()
  basis = null
  remember()
  paused.value = distance.value > FOLLOW_SLACK
}

function settleGesture() {
  clearSettle()
  if (touchHeld || scrollbarPointer !== null || heldKeys.size) return
  const generation = epoch
  settleTimer = setTimeout(() => {
    settleTimer = undefined
    if (alive && generation === epoch) completeGesture()
  }, 180)
}

function beginGesture(kind: string) {
  cancelFollow(); clearSettle(); basis = null
  gestures.add(kind); paused.value = true
  const area = viewport.value
  if (area && typeof area.scrollTo === 'function') area.scrollTo({ top: area.scrollTop, behavior: 'auto' })
  remember()
}

function wheel() { beginGesture('wheel'); settleGesture() }
function touchStart() { touchHeld = true; beginGesture('touch') }
function touchEnd(event: TouchEvent) {
  if (!touchHeld && !gestures.has('touch')) return
  touchHeld = event.touches.length > 0
  settleGesture()
}

function pointerDown(event: PointerEvent) {
  const area = viewport.value
  if (!area || event.button !== 0 || event.pointerType === 'touch') return
  const box = area.getBoundingClientRect()
  const left = box.left + area.clientLeft, right = left + area.clientWidth
  const bottom = box.top + area.clientTop + area.clientHeight
  const gutter = event.clientX < left || event.clientX >= right || event.clientY >= bottom
  // Overlay scrollbars have no layout gutter. Their hit area targets the
  // scroll element rather than a message control.
  const overlay = event.target === area && (event.clientX >= box.right - 18 || event.clientX <= box.left + 18)
  if (!gutter && !overlay) return
  scrollbarPointer = event.pointerId
  beginGesture('scrollbar')
}

function pointerEnd(event: PointerEvent) {
  if (scrollbarPointer !== event.pointerId) return
  scrollbarPointer = null
  settleGesture()
}

function keyDown(event: KeyboardEvent) {
  if (!scrollKeys.has(event.key) || event.altKey || event.ctrlKey || event.metaKey) return
  const target = event.target
  if (target instanceof Element && (target.closest('input, textarea, select, [contenteditable="true"]')
      || event.key === ' ' && target.closest('button, a, summary'))) return
  heldKeys.add(event.key); beginGesture('keyboard')
}

function keyUp(event: KeyboardEvent) {
  if (!heldKeys.delete(event.key)) return
  settleGesture()
}

function scrolled() {
  const area = viewport.value
  if (!gestures.size && area && previous
      && (area.scrollHeight !== previous.height || area.clientHeight !== previous.client)) afterLayout()
  remember()
  if (!gestures.size) return // A programmatic scroll never pauses following.
  paused.value = true; cancelFollow(); basis = null
  if (prepend && previous) prepend.position = previous
  settleGesture()
}

function scrollEnded() {
  if (gestures.size) completeGesture()
  else scrolled()
}

function blur() {
  touchHeld = false; scrollbarPointer = null; heldKeys.clear()
  if (gestures.size) completeGesture()
}

function jumpToLatest() {
  if (touchHeld || scrollbarPointer !== null || heldKeys.size) return
  clearSettle(); gestures.clear(); cancelFollow(); basis = null
  prepend = null; paused.value = false
  const area = viewport.value
  if (area) {
    const top = Math.max(0, area.scrollHeight - area.clientHeight)
    // Immediate placement also prevents a growing stream from outrunning a
    // smooth scroll's old destination. Reduced motion needs no special timer.
    if (typeof area.scrollTo === 'function') area.scrollTo({ top, behavior: 'auto' })
    else area.scrollTop = top
  }
  remember()
}

function beginPrepend(): number {
  cancelFollow(); basis = null
  const ticket = ++sequence, position = readPosition()
  if (position) prepend = { ticket, position, automatic: false }
  return ticket
}

async function finishPrepend(ticket: number) {
  const generation = epoch
  await nextTick()
  if (!alive || generation !== epoch || prepend?.ticket !== ticket) return
  restoreAnchor(prepend.position)
  prepend = null; basis = null; remember()
}

function observe(generation: number) {
  resizeObserver?.disconnect(); resizeObserver = null
  if (typeof ResizeObserver === 'undefined') return
  resizeObserver = new ResizeObserver(() => {
    if (alive && generation === epoch) layoutChanged()
  })
  if (viewport.value) resizeObserver.observe(viewport.value)
  if (content.value) resizeObserver.observe(content.value)
}

async function resetContext() {
  const generation = ++epoch
  initializing = true; cancelFollow(); clearSettle(); resizeObserver?.disconnect()
  basis = null; previous = null; prepend = null; gestures.clear(); heldKeys.clear()
  touchHeld = false; scrollbarPointer = null; paused.value = false; distance.value = 0
  await nextTick()
  if (!alive || !mounted || generation !== epoch) return
  const area = viewport.value
  if (area) area.scrollTop = Math.max(0, area.scrollHeight - area.clientHeight)
  remember(); initializing = false; observe(generation)
}

watch(() => props.contextKey, resetContext, { flush: 'sync' })
watch(() => props.prependKey, (next, old) => {
  if (next === old || initializing || prepend) return
  const position = readPosition()
  if (position) {
    cancelFollow(); basis = null
    prepend = { ticket: ++sequence, position, automatic: true }
  }
}, { flush: 'pre' })
onBeforeUpdate(beforeLayout)
onUpdated(afterLayout)
onMounted(() => {
  mounted = true
  window.addEventListener('pointerup', pointerEnd)
  window.addEventListener('pointercancel', pointerEnd)
  window.addEventListener('touchend', touchEnd, { passive: true })
  window.addEventListener('touchcancel', touchEnd, { passive: true })
  window.addEventListener('keyup', keyUp)
  window.addEventListener('blur', blur)
  void resetContext()
})
onBeforeUnmount(() => {
  alive = false; epoch++; cancelFollow(); clearSettle(); resizeObserver?.disconnect()
  if (tickFrame !== null) cancelAnimationFrame(tickFrame)
  window.removeEventListener('pointerup', pointerEnd)
  window.removeEventListener('pointercancel', pointerEnd)
  window.removeEventListener('touchend', touchEnd)
  window.removeEventListener('touchcancel', touchEnd)
  window.removeEventListener('keyup', keyUp)
  window.removeEventListener('blur', blur)
  gestures.clear(); heldKeys.clear(); basis = null; previous = null; prepend = null
})
defineExpose({ beginPrepend, finishPrepend, jumpToLatest })
</script>

<template>
  <section class="conversation-message-viewport">
    <div ref="viewport" class="conversation-message-scroll" tabindex="0" role="region" aria-label="对话内容"
      @scroll.passive="scrolled" @scrollend="scrollEnded" @wheel.passive="wheel" @touchstart.passive="touchStart"
      @pointerdown="pointerDown" @keydown="keyDown" @load.capture="layoutChanged">
      <div ref="content" class="conversation-message-content"><slot /><div v-if="tailInset && tailInset > 0" class="conversation-overlay-tail" :style="{ height: `${tailInset}px` }" aria-hidden="true"></div></div>
    </div>
    <nav v-if="ticks.length > 1" class="conversation-ticks" aria-label="提问导航" @mouseleave="hoveredTick = null">
      <button v-for="tick in ticks" :key="tick.key" type="button" class="conversation-tick" :class="{ active: tick.key === activeTick }"
        :aria-label="`跳到提问：${tickPreview(tick.text)}`" :aria-current="tick.key === activeTick ? 'true' : undefined"
        @mouseenter="hoveredTick = tick.key" @focus="hoveredTick = tick.key" @blur="hoveredTick = null" @click="jumpToTick(tick)">
        <span class="conversation-tick-line" aria-hidden="true"></span>
        <span v-if="hoveredTick === tick.key" class="conversation-tick-preview" aria-hidden="true">{{ tickPreview(tick.text) }}</span>
      </button>
    </nav>
    <button v-if="distance > 120" type="button" class="conversation-jump-latest" @click="jumpToLatest">跳至最新</button>
  </section>
</template>

<style scoped>
.conversation-message-viewport { position: relative; display: flex; flex: 1; min-height: 0; min-width: 0; }
.conversation-message-scroll { flex: 1; min-height: 0; min-width: 0; overflow: auto; overflow-anchor: none; overscroll-behavior: contain; scrollbar-width: none; }
.conversation-message-scroll::-webkit-scrollbar { display: none; }
.conversation-message-content { min-height: 100%; display: flow-root; }
.conversation-jump-latest { position: absolute; inset-inline-end: 1.5rem; bottom: 1rem; z-index: 2; min-height: 0; padding: 6px 14px; border: 1px solid var(--border); border-radius: 999px; background: var(--surface); color: var(--text); font-size: 12.5px; font-weight: 500; box-shadow: 0 4px 16px rgb(15 23 42 / 9%), 0 1px 3px rgb(15 23 42 / 4%); cursor: pointer; transition: background-color 160ms ease, transform 160ms var(--ease, ease), box-shadow 160ms ease; }
.conversation-jump-latest:hover { background: var(--surface2); transform: translateY(-1px); box-shadow: 0 6px 20px rgb(15 23 42 / 12%); }
.conversation-ticks { position: absolute; inset-inline-start: 10px; top: 50%; z-index: 3; display: flex; flex-direction: column; gap: 2px; max-height: calc(100% - 48px); overflow: hidden; transform: translateY(-50%); opacity: .52; transition: opacity 200ms ease; }
.conversation-ticks:hover, .conversation-ticks:focus-within { opacity: 1; }
.conversation-tick { position: relative; display: flex; align-items: center; width: 28px; height: 12px; min-height: 0; padding: 0; border: 0; background: none; cursor: pointer; }
.conversation-tick-line { display: block; width: 12px; height: 2px; border-radius: 2px; background: color-mix(in srgb, var(--muted, #687586) 45%, transparent); transition: width .32s var(--ease, ease), background-color .32s var(--ease, ease); }
.conversation-tick:hover .conversation-tick-line, .conversation-tick:focus-visible .conversation-tick-line { width: 18px; background: var(--muted, #687586); }
.conversation-tick.active .conversation-tick-line { width: 20px; background: var(--primary, #3d5668); }
.conversation-tick:focus-visible { outline: none; }
.conversation-tick-preview { position: absolute; inset-inline-start: 30px; top: 50%; width: max-content; max-width: 280px; padding: 8px 12px; border: 1px solid var(--border, #e7ebf0); border-radius: 10px; background: var(--surface, #fff); color: var(--text, #27333e);
  font-size: 12px; line-height: 1.55; text-align: left; white-space: normal; box-shadow: 0 8px 24px rgb(23 32 42 / 12%); transform: translateY(-50%); pointer-events: none; animation: tick-preview-in .2s var(--ease, ease) both; }
@keyframes tick-preview-in { from { opacity: 0; transform: translate(-4px, -50%); } to { opacity: 1; transform: translate(0, -50%); } }
@media (prefers-reduced-motion: reduce) { .conversation-tick-preview { animation: none; } }
@media (max-width: 720px) { .conversation-ticks { display: none; } }
.conversation-jump-latest:focus-visible { outline: 2px solid var(--green); outline-offset: 3px; }
</style>
