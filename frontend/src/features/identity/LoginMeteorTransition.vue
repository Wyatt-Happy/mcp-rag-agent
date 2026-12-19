<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { SYMBOL_OUTLINES, SYMBOL_STROKES } from '../../ui/brandSymbol'

// After sign-in the dark login sky stays for a moment: a meteor enters from the left, its
// head traces the Star-Orbit Crystal Core emblem, the name surfaces, the mark glides to the welcome icon,
// and the dark clears outward from that icon like lifting mist.
const emit = defineEmits<{ finished: [] }>()
const scene = ref<HTMLElement | null>(null)
const night = ref<HTMLElement | null>(null)
const canvas = ref<HTMLCanvasElement | null>(null)
const mark = ref<HTMLElement | null>(null)
const word = ref<HTMLElement | null>(null)
const traces = ref<SVGPathElement[]>([])
const gradientId = `orbit-core-${Math.random().toString(36).slice(2, 8)}`

// Timeline, seconds.
const COMET = [0.1, 1.0], TRACE = [1.0, 3.1], WORD = [2.9, 3.9], GLIDE = [3.6, 4.5], MIST = [3.9, 5.9], END = 6.0
const TAIL_MS = 450

type Point = { x: number; y: number }
type Piece = { path: SVGPathElement; len: number; start: number; first: Point; last: Point }
let pieces: Piece[] = [], total = 0
let ctx: CanvasRenderingContext2D | null = null
let width = 0, height = 0
let frame = 0, started: number | null = null, lastFrame: number | null = null, finished = false
let trail: { x: number; y: number; born: number }[] = []
let target: DOMRect | null = null

const clamp = (v: number, a = 0, b = 1) => Math.max(a, Math.min(b, v))
const smooth = (v: number) => { const t = clamp(v); return t * t * (3 - 2 * t) }
const out = (v: number) => 1 - Math.pow(1 - clamp(v), 3)
const span = (t: number, [a, b]: number[]) => (t - a!) / (b! - a!)

function finish(reason = 'done') {
  if (finished) return
  finished = true; cancelAnimationFrame(frame); frame = 0
  window.removeEventListener('resize', size)
  // One line in the console says why the scene ended, for diagnosing a missing transition.
  if (reason !== 'done') console.info(`[登录转场] 未播放完：${reason}`)
  emit('finished')
}

function size() {
  width = window.innerWidth; height = window.innerHeight
  const ratio = Math.min(window.devicePixelRatio || 1, 2)
  if (canvas.value) { canvas.value.width = Math.round(width * ratio); canvas.value.height = Math.round(height * ratio) }
  ctx?.setTransform(ratio, 0, 0, ratio, 0, 0)
}

// Where the mark lands: the welcome icon of a new chat, otherwise the sidebar logo.
function landing() {
  const element = document.querySelector('[data-landing-mark]') || document.querySelector('.ws-logo-mark')
  const box = element?.getBoundingClientRect()
  return box && box.width > 0 ? box : null
}

// A point on the mark's strokes, in viewBox units, `f` of the way along all of them.
function strokePoint(f: number): Point {
  const distance = total * clamp(f)
  for (let i = 0; i < pieces.length; i++) {
    const piece = pieces[i]!
    if (i && distance < piece.start) {
      const prev = pieces[i - 1]!, k = clamp((distance - prev.start - prev.len) / (piece.start - prev.start - prev.len))
      return { x: prev.last.x + (piece.first.x - prev.last.x) * k, y: prev.last.y + (piece.first.y - prev.last.y) * k }
    }
    if (distance <= piece.start + piece.len) return piece.path.getPointAtLength(clamp(distance - piece.start, 0, piece.len))
  }
  return pieces.at(-1)!.last
}
function ink(f: number) {
  const distance = total * clamp(f)
  for (const piece of pieces) piece.path.style.strokeDashoffset = String(piece.len - clamp(distance - piece.start, 0, piece.len))
}
function toScreen(point: Point): Point {
  const box = mark.value!.getBoundingClientRect()
  return { x: box.left + point.x / 200 * box.width, y: box.top + point.y / 200 * box.height }
}
function cometPoint(p: number): Point {
  const end = toScreen(strokePoint(0)), start = { x: -60, y: height * 0.49 }
  const a = { x: width * 0.13, y: height * 0.49 }, b = { x: width * 0.34, y: end.y + 16 }, u = 1 - p
  return { x: u * u * u * start.x + 3 * u * u * p * a.x + 3 * u * p * p * b.x + p * p * p * end.x,
    y: u * u * u * start.y + 3 * u * u * p * a.y + 3 * u * p * p * b.y + p * p * p * end.y }
}

function paint(head: Point | null, now: number) {
  if (!ctx) return
  ctx.clearRect(0, 0, width, height)
  if (head) trail.push({ ...head, born: now })
  trail = trail.filter(point => now - point.born < TAIL_MS)
  ctx.globalCompositeOperation = 'lighter'; ctx.lineCap = 'round'; ctx.lineJoin = 'round'
  for (let i = 1; i < trail.length; i++) {
    const point = trail[i]!, prev = trail[i - 1]!, life = clamp(1 - (now - point.born) / TAIL_MS)
    ctx.beginPath(); ctx.moveTo(prev.x, prev.y); ctx.lineTo(point.x, point.y)
    ctx.strokeStyle = `rgba(125, 211, 252, ${0.78 * life * life})`; ctx.lineWidth = 0.6 + 3.4 * life
    ctx.stroke()
  }
  if (head) {
    const glow = ctx.createRadialGradient(head.x, head.y, 0, head.x, head.y, 26)
    glow.addColorStop(0, 'rgba(240, 249, 255, .96)'); glow.addColorStop(0.2, 'rgba(125, 211, 252, .62)'); glow.addColorStop(1, 'rgba(56, 189, 248, 0)')
    ctx.fillStyle = glow; ctx.beginPath(); ctx.arc(head.x, head.y, 26, 0, Math.PI * 2); ctx.fill()
  }
}

function draw(now: number) {
  try {
    frame = 0
    if (finished || !mark.value || !night.value || !word.value) return
    if (started === null) started = now
    // A busy page (the workspace mounting underneath) pauses the scene instead of skipping it.
    if (lastFrame !== null && now - lastFrame > 50) started += now - lastFrame - 16
    lastFrame = now
    const t = (now - started) / 1000
    if (t >= END) { finish(); return }
    if (document.hidden) { finish('页面被切到后台'); return }

    let head: Point | null = null
    if (t >= COMET[0]! && t < COMET[1]!) head = cometPoint(out(span(t, COMET)))
    const traced = clamp(span(t, TRACE))
    if (t >= TRACE[0]! && t < TRACE[1]!) head = toScreen(strokePoint(traced))
    mark.value.style.opacity = t >= TRACE[0]! ? '1' : '0'
    ink(traced)

    const wordIn = smooth(span(t, [WORD[0]!, WORD[0]! + 0.45])), wordOut = smooth(span(t, [WORD[1]! - 0.35, WORD[1]!]))
    word.value.style.opacity = String(wordIn * (1 - wordOut))
    word.value.style.transform = `translateY(${(1 - wordIn) * 8}px)`

    // Glide onto the landing icon, then hand over to it while the dark lifts.
    if (!target || t < GLIDE[0]!) target = landing()
    const glide = smooth(span(t, GLIDE))
    if (target) {
      const home = { x: width / 2, y: height * 0.42 }, base = mark.value.offsetWidth || 1
      const dx = target.left + target.width / 2 - home.x, dy = target.top + target.height / 2 - home.y
      const scale = 1 + (target.width / base - 1) * glide
      mark.value.style.transform = `translate(-50%, -50%) translate(${dx * glide}px, ${dy * glide}px) scale(${scale})`
    }
    const handover = smooth(span(t, [GLIDE[1]!, GLIDE[1]! + 0.8]))
    if (t >= GLIDE[1]!) mark.value.style.opacity = String(1 - handover)

    const mist = span(t, MIST)
    if (mist > 0) {
      const origin = target ? { x: target.left + target.width / 2, y: target.top + target.height / 2 } : { x: width / 2, y: height * 0.42 }
      const reach = Math.hypot(Math.max(origin.x, width - origin.x), Math.max(origin.y, height - origin.y))
      const feather = Math.max(width, height) * 0.42
      const radius = (reach + feather) * smooth(mist) ** 1.15
      night.value.style.setProperty('--mist-x', `${origin.x}px`)
      night.value.style.setProperty('--mist-y', `${origin.y}px`)
      night.value.style.setProperty('--mist-clear', `${Math.max(0, radius - feather)}px`)
      night.value.style.setProperty('--mist-dark', `${radius}px`)
      night.value.classList.add('lifting')
    }
    paint(head, now)
    frame = requestAnimationFrame(draw)
  } catch (error) { finish(`绘制出错 ${String(error)}`) }
}

onMounted(() => {
  try {
    if (document.hidden) { finish('页面在后台'); return }
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) { finish('系统开启了“减少动画”'); return }
    ctx = canvas.value?.getContext('2d') ?? null
    let length = 0
    pieces = traces.value.map((path, index) => {
      const len = path.getTotalLength(), first = path.getPointAtLength(0), last = path.getPointAtLength(len)
      if (index) { const prev = traces.value[index - 1]!, p = prev.getPointAtLength(prev.getTotalLength()); length += Math.hypot(first.x - p.x, first.y - p.y) }
      const piece = { path, len, start: length, first: { x: first.x, y: first.y }, last: { x: last.x, y: last.y } }
      length += len
      path.style.strokeDasharray = String(len); path.style.strokeDashoffset = String(len)
      return piece
    })
    total = length
    if (!pieces.length || !total) { finish('图标路径未就绪'); return }
    size()
    // A window resize only re-fits the canvas; it no longer cuts the scene short.
    window.addEventListener('resize', size)
    frame = requestAnimationFrame(draw)
  } catch (error) { finish(`启动出错 ${String(error)}`) }
})
onBeforeUnmount(() => { finished = true; cancelAnimationFrame(frame); window.removeEventListener('resize', size) })
</script>

<template>
  <div ref="scene" class="meteor-scene" aria-hidden="true" inert>
    <div ref="night" class="meteor-night"></div>
    <div ref="mark" class="meteor-mark">
      <svg viewBox="0 0 200 200">
        <defs>
          <linearGradient :id="`${gradientId}-gold`" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#e0f2fe" /><stop offset=".48" stop-color="#60a5fa" /><stop offset="1" stop-color="#38bdf8" /></linearGradient>
          <mask v-for="(stroke, index) in SYMBOL_STROKES" :id="`${gradientId}-${index}`" :key="index" maskUnits="userSpaceOnUse" x="0" y="0" width="200" height="200">
            <path ref="traces" :d="stroke.d" fill="none" stroke="white" stroke-width="25" stroke-linecap="round" />
          </mask>
        </defs>
        <path v-for="(d, index) in SYMBOL_OUTLINES" :key="index" :d="d" :fill="`url(#${gradientId}-gold)`" :mask="`url(#${gradientId}-${index})`" />
      </svg>
    </div>
    <div ref="word" class="meteor-word"><strong>MCP RAG Agent</strong><span>AGENTIC KNOWLEDGE WORKSPACE</span><small>每一次检索与编排，皆有迹可循。</small></div>
    <canvas ref="canvas" class="meteor-light"></canvas>
  </div>
</template>

<style scoped>
.meteor-scene { position: absolute; inset: 0; overflow: hidden; pointer-events: none; }
.meteor-night { position: absolute; inset: 0; background: radial-gradient(900px 520px at 50% 38%, rgb(56 189 248 / 12%), transparent 70%), #090b10; }
/* The dark lifts from the landing icon outward with a wide, soft edge — mist, not a wipe. */
.meteor-night.lifting {
  -webkit-mask-image: radial-gradient(circle at var(--mist-x) var(--mist-y), transparent var(--mist-clear), #000 var(--mist-dark));
  mask-image: radial-gradient(circle at var(--mist-x) var(--mist-y), transparent var(--mist-clear), #000 var(--mist-dark)); }
.meteor-mark { position: absolute; left: 50%; top: 42%; width: min(168px, 28vmin); aspect-ratio: 1; opacity: 0; transform: translate(-50%, -50%); transform-origin: 50% 50%; will-change: transform, opacity;
  filter: drop-shadow(0 0 22px rgb(96 165 250 / 38%)); }
.meteor-mark svg { display: block; width: 100%; height: 100%; overflow: visible; }
.meteor-word { position: absolute; left: 50%; top: calc(42% + min(84px, 14vmin) + 26px); display: grid; justify-items: center; gap: 8px; translate: -50% 0; opacity: 0; color: #f0f9ff; text-align: center; }
.meteor-word strong { font-size: 24px; font-weight: 500; letter-spacing: 3px; text-indent: 3px; white-space: nowrap; }
.meteor-word span { color: #7dd3fc; font-size: 10px; letter-spacing: 3px; white-space: nowrap; }
.meteor-word small { color: #94a3b8; font-size: 12px; letter-spacing: 2px; }
.meteor-light { position: absolute; inset: 0; width: 100%; height: 100%; }
</style>
