<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import InlineCitedAnswer from './InlineCitedAnswer.vue'

// Pace incoming text, but keep every visible character in the same Markdown tree.
// Separate animated siblings would move into an earlier paragraph when settled.
type Piece = { id: number; text: string; delay: number; born: number }
const props = defineProps<{ text: string; active: boolean; contextKey: string | number; reduceMotion?: boolean; citations?: Record<string, unknown>[]; historical?: boolean; initialVisibleChars?: number }>()
const emit = defineEmits<{ citation: [citation: Record<string, unknown>] }>()

const REVEAL_MS = 90           // one character's blur-to-focus time
const STEP_MS = 30             // stagger between neighbouring characters at the base pace
const CATCH_UP_MS = 1400       // a backlog never takes longer than this to drain
const FINISH_MS = 500          // after the stream ends, whatever is left drains this fast
const MAX_ANIMATED = 12        // only the current tail owns per-grapheme DOM nodes

// New streams can first mount after a whole network packet has arrived.
// Persisted/replayed text carries an explicit static prefix from its stream holder.
const initial = props.historical ? props.text : props.text.slice(0, props.initialVisibleChars || 0)
const prefix = ref(initial)
const pieces = shallowRef<Piece[]>([])
const visibleText = computed(() => prefix.value + pieces.value.map(piece => piece.text).join(''))
const revealPieces = computed(() => {
  let start = prefix.value.replace(/\r\n?/g, '\n').length
  return pieces.value.map(piece => {
    const length = piece.text.replace(/\r\n?/g, '\n').length
    const result = { id: piece.id, start, end: start + length, delay: piece.delay }
    start += length
    return result
  })
})
let queue: string[] = []
let target = props.text
let nextId = 0, frame = 0, lastTick = 0, budget = 0, mounted = false
let drainStarted = 0, drainUntil = 0
let media: MediaQueryList | null = null
const segmenter = typeof Intl !== 'undefined' && 'Segmenter' in Intl ? new Intl.Segmenter('zh', { granularity: 'grapheme' }) : null
const split = (text: string) => segmenter ? Array.from(segmenter.segment(text), part => part.segment) : Array.from(text)

function still() { return props.historical || props.reduceMotion || media?.matches || document.visibilityState !== 'visible' || !segmenter || props.text.length > 131072 }
function settle() {
  cancelAnimationFrame(frame); frame = 0; budget = 0
  queue = []; pieces.value = []; prefix.value = props.text; target = props.text
  drainStarted = drainUntil = lastTick = 0
}
function tick(now: number) {
  frame = 0
  if (!mounted) return
  if (still()) { settle(); return }
  if (!drainStarted) { drainStarted = now; drainUntil = now + (props.active ? CATCH_UP_MS : FINISH_MS) }
  if (now >= drainUntil) { settle(); return }
  const elapsed = lastTick ? Math.min(now - lastTick, 100) : 16
  lastTick = now
  // Base pace is one character per STEP_MS; a long backlog speeds up so it drains in time.
  const drain = Math.max(16, drainUntil - now)
  const perMs = Math.max(1 / STEP_MS, queue.length / drain)
  budget += elapsed * perMs
  const born: Piece[] = []
  let offset = 0
  for (const text of queue.splice(0, Math.floor(budget))) {
    budget -= 1
    born.push({ id: nextId++, text, delay: Math.round(offset), born: now })
    offset += STEP_MS
  }
  if (!queue.length) budget = 0
  // Characters whose reveal has finished leave the animated list in one batch.
  let live = pieces.value
  let done = 0
  while (done < live.length && now - live[done].born >= REVEAL_MS + live[done].delay) done++
  if (done) {
    prefix.value += live.slice(0, done).map(piece => piece.text).join('')
    live = live.slice(done)
  }
  if (born.length) live = live.concat(born)
  // Large network batches use a static older prefix, never thousands of spans.
  if (live.length > MAX_ANIMATED) {
    prefix.value += live.slice(0, -MAX_ANIMATED).map(piece => piece.text).join('')
    live = live.slice(-MAX_ANIMATED)
  }
  if (born.length > MAX_ANIMATED) live = live.map((piece, index) => ({ ...piece, delay: index * STEP_MS }))
  if (done || born.length) pieces.value = live
  if (queue.length || live.length) frame = requestAnimationFrame(tick)
  else lastTick = drainStarted = drainUntil = 0
}
function schedule() { if (!frame) { lastTick = 0; frame = requestAnimationFrame(tick) } }

watch(() => props.text, text => {
  if (text === target) return
  // Only an append can be paced; any rewrite (renumbered citations, a new answer) shows at once.
  if (!mounted || still() || !text.startsWith(target)) { settle(); return }
  // Never spread a network delta into a JS call's argument list.
  for (const part of split(text.slice(target.length))) queue.push(part)
  target = text
  schedule()
}, { flush: 'sync' })
// Coalesce parent prop changes before showing another scope's static snapshot.
watch(() => props.contextKey, settle, { flush: 'post' })
watch(() => props.reduceMotion, value => { if (value) settle() }, { flush: 'sync' })
watch(() => props.historical, value => { if (value) settle() }, { flush: 'sync' })
watch(() => props.initialVisibleChars, value => {
  if (value && value >= visibleText.value.length) settle()
}, { flush: 'post' })
watch(() => props.active, value => {
  if (!value && (queue.length || pieces.value.length)) {
    drainStarted = 0; drainUntil = 0
    // Existing tail delays must not hold completion/cancellation for a long batch.
    pieces.value = pieces.value.map(piece => ({ ...piece, delay: 0 }))
    schedule()
  }
}, { flush: 'sync' })
function visibilityChanged() { if (document.visibilityState !== 'visible') settle() }
function motionChanged() { if (media?.matches) settle() }
onMounted(() => {
  mounted = true
  media = typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-reduced-motion: reduce)') : null
  media?.addEventListener('change', motionChanged)
  document.addEventListener('visibilitychange', visibilityChanged)
  if (still()) { settle(); return }
  queue = split(props.text.slice(initial.length))
  if (queue.length) schedule()
})
onBeforeUnmount(() => {
  mounted = false; settle()
  media?.removeEventListener('change', motionChanged); document.removeEventListener('visibilitychange', visibilityChanged)
})
</script>

<template>
  <div class="streamed-answer-text" aria-live="off"><InlineCitedAnswer :text="visibleText" :reveal-pieces="revealPieces" :citations="citations || []" :historical="historical" :context-key="contextKey" @citation="citation => emit('citation', citation)" /></div>
</template>

<style scoped>
.streamed-answer-text { white-space: pre-wrap; overflow-wrap: anywhere; text-wrap: pretty; }
</style>
