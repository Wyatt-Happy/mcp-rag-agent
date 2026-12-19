<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { splitGraphemes } from '../documents/graphemes'
import { canPreview, graphRelationLabels, locatorLabel } from './workspaceGraph.ts'
import type { GraphEdge, GraphEvidence } from './workspaceGraph.ts'
import { useKnowledgeGraph } from './useKnowledgeGraph.ts'
import {
  buildSphereNodes,
  identityQuat,
  multiplyQuat,
  nodeLocalPosition,
  normalizeVec,
  project3D,
  quatAlignToFront,
  quatFromAxisAngle,
  rotateVecByQuat,
  sampleSphereArc,
  screenDeltaToLocal3D,
  slerpQuat,
  stepNodeSprings,
} from './sphereLayout.ts'
import type { ProjectedPoint, Quat, SphereNodeState, Vec3 } from './sphereLayout.ts'
import UiIcon from '../../ui/UiIcon.vue'

const props = defineProps<{ ownerId: number; reduceMotion?: boolean }>()
const emit = defineEmits<{ preview: [versionId: number, locator: Record<string, unknown>]; identityExpired: [] }>()

const BOX = { width: 1200, height: 760 }
const POLL_MS = 60_000
const MIN_ZOOM = 0.55
const MAX_ZOOM = 2.2
const IDLE_RESUME_MS = 2200
const FOV = 3.15

const typeLabels: Record<string, string> = {
  project: '项目', pipeline: '工作流', station: '节点', equipment: '组件', term: '术语', standard: '规范', clause: '条目',
}
const stateMessages: Record<string, string> = {
  unavailable: '图谱暂不可用，访问权限可能已变化。', malformed: '读取响应格式异常，请重试。',
  network: '网络读取失败，请检查连接后重试。', failed: '服务读取失败，请稍后重试。',
}

// Default tilted orientation showing rich 3D depth immediately on open
function defaultOrientation(): Quat {
  return multiplyQuat(quatFromAxisAngle(1, 0, 0, 0.24), quatFromAxisAngle(0, 1, 0, -0.34))
}

// Precomputed 3D sphere graticule polylines (unit sphere)
const MERIDIANS: Vec3[][] = Array.from({ length: 6 }, (_, mIdx) => {
  const lon = (mIdx / 6) * Math.PI
  const pts: Vec3[] = []
  const steps = 64
  for (let i = 0; i <= steps; i++) {
    const t = (i / steps) * Math.PI * 2
    pts.push({ x: Math.cos(t) * Math.cos(lon), y: Math.sin(t), z: Math.cos(t) * Math.sin(lon) })
  }
  return pts
})
const LATITUDES: Array<{ lat: number; pts: Vec3[]; equator: boolean }> = [-60, -30, 0, 30, 60].map(deg => {
  const rad = (deg * Math.PI) / 180
  const y = Math.sin(rad)
  const r = Math.cos(rad)
  const pts: Vec3[] = []
  const steps = 64
  for (let i = 0; i <= steps; i++) {
    const t = (i / steps) * Math.PI * 2
    pts.push({ x: Math.cos(t) * r, y, z: Math.sin(t) * r })
  }
  return { lat: deg, pts, equator: deg === 0 }
})

// Subtle parallax dust stars (normalized positions)
const STAR_DUST = Array.from({ length: 38 }, (_, i) => {
  const s1 = Math.sin(i * 12.9898) * 43758.5453
  const s2 = Math.sin(i * 78.233 + 1.7) * 43758.5453
  const s3 = Math.sin(i * 39.425 + 4.2) * 43758.5453
  return {
    x: s1 - Math.floor(s1),
    y: s2 - Math.floor(s2),
    r: 0.7 + (s3 - Math.floor(s3)) * 1.4,
    phase: (i * 0.73) % (Math.PI * 2),
  }
})

// Decorative 3D wireframe sphere skeleton while loading
const SKELETON_ORBITS = [0, 0.35, -0.35, 0.75, -0.75]

type ThemeColors = {
  dark: boolean
  primary: string
  brand: string
  text: string
  muted: string
  surface: string
  bg: string
  nodePalette: Record<string, string>
}

function parseColorRgb(input: string): [number, number, number] {
  const str = (input || '').trim()
  if (str.startsWith('#')) {
    const hex = str.slice(1)
    if (hex.length === 3) {
      return [parseInt(hex[0]! + hex[0]!, 16), parseInt(hex[1]! + hex[1]!, 16), parseInt(hex[2]! + hex[2]!, 16)]
    }
    if (hex.length >= 6) {
      return [parseInt(hex.slice(0, 2), 16), parseInt(hex.slice(2, 4), 16), parseInt(hex.slice(4, 6), 16)]
    }
  }
  const m = str.match(/rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/i)
  if (m) return [Number(m[1]), Number(m[2]), Number(m[3])]
  return [0, 113, 227]
}
function rgba(rgb: [number, number, number], alpha: number) {
  return `rgba(${Math.round(rgb[0])}, ${Math.round(rgb[1])}, ${Math.round(rgb[2])}, ${Math.max(0, Math.min(1, alpha)).toFixed(3)})`
}
function mixRgb(a: [number, number, number], b: [number, number, number], t: number): [number, number, number] {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
}

const work = useKnowledgeGraph(BOX, { ownerId: () => props.ownerId, enableCache: true })
const { graph, state, revalidating, entering } = work

const selectedNode = ref<number | null>(null)
const selectedEdge = ref<number | null>(null)
const hoveredNode = ref<number | null>(null)
const hoveredEdge = ref<number | null>(null)
const typeFilter = ref<string>('')
const filter = ref('')
const fullscreen = ref(false)
const directoryOpen = ref(false)
const autoRotate = ref(true)
const canvas = ref<HTMLCanvasElement | null>(null)
const stage = ref<HTMLElement | null>(null)
const zoom = ref(1)
const cursorMode = ref<'grab' | 'grabbing' | 'pointer'>('grab')

// Internal 3D simulation state (non-reactive for 60fps zero-overhead rendering)
let sphereNodes = new Map<number, SphereNodeState>()
let orientation: Quat = defaultOrientation()
let velX = 0 // yaw angular velocity (rad/s)
let velY = 0 // pitch angular velocity (rad/s)
let autoSpinBlend = 1
let lastInteractionAt = 0
let targetZoom = 1
let focusAnim: { start: Quat; end: Quat; startedAt: number; duration: number } | null = null
let resetZoomAnim: { start: number; end: number; startedAt: number; duration: number } | null = null

let lastProjectedNodes = new Map<number, { pt: ProjectedPoint; radius: number; id: number }>()
let lastProjectedEdges: Array<{ id: number; pts: ProjectedPoint[]; midZ: number }> = []
let hitNeighbors: Array<{ id: number; weight: number }> = []

let raf = 0
let poll = 0
let mounted = false
let lastFrameTs = 0
let animClock = 0
let viewportW = 800
let viewportH = 600
let dpr = 1
let ctx: CanvasRenderingContext2D | null = null
let resizeObserver: ResizeObserver | null = null
let themeObserver: MutationObserver | null = null
let themeColors: ThemeColors = {
  dark: false,
  primary: '#0071e3',
  brand: '#0071e3',
  text: '#0f172a',
  muted: '#64748b',
  surface: '#ffffff',
  bg: '#f5f8fc',
  nodePalette: {
    project: '#6b63b8', pipeline: '#1f8a96', station: '#1f8a96',
    equipment: '#6b63b8', term: '#0284c7', standard: '#198258', clause: '#198258',
  },
}

let orbitDrag: { pointer: number; lastX: number; lastY: number; startX: number; startY: number; lastT: number; moved: boolean } | null = null
let nodeDrag: {
  id: number
  pointer: number
  startX: number
  startY: number
  lastX: number
  lastY: number
  moved: boolean
} | null = null

const motion = computed(() => !props.reduceMotion && (typeof window === 'undefined' || !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches))
const edgePairs = computed<Array<[number, number]>>(() => (graph.value?.edges || []).map(e => [e.subject_id, e.object_id]))
const names = computed(() => new Map((graph.value?.nodes || []).map(n => [n.id, n.name])))
const typeCounts = computed(() => {
  const counts = new Map<string, number>()
  for (const item of graph.value?.nodes || []) counts.set(item.type, (counts.get(item.type) || 0) + 1)
  return [...counts.entries()].map(([type, count]) => ({ type, label: typeLabels[type] || type, count }))
    .sort((a, b) => b.count - a.count)
})
const focusId = computed(() => hoveredNode.value ?? selectedNode.value)
const nearIds = computed(() => {
  const id = focusId.value
  if (id === null) return null
  const set = new Set<number>([id])
  for (const item of graph.value?.edges || []) {
    if (item.subject_id === id) set.add(item.object_id)
    else if (item.object_id === id) set.add(item.subject_id)
  }
  return set
})
const matches = computed(() => {
  const term = filter.value.trim().toLocaleLowerCase()
  const activeType = typeFilter.value
  if (!term && !activeType) return null
  return new Set((graph.value?.nodes || []).filter(item => {
    if (activeType && item.type !== activeType) return false
    if (!term) return true
    return item.name.toLocaleLowerCase().includes(term)
      || item.aliases.some(alias => alias.name.toLocaleLowerCase().includes(term))
  }).map(item => item.id))
})
const node = computed(() => graph.value?.nodes.find(item => item.id === selectedNode.value) || null)
const nodeEdges = computed(() => (graph.value?.edges || []).filter(edge =>
  edge.subject_id === selectedNode.value || edge.object_id === selectedNode.value))
const edge = computed(() => graph.value?.edges.find(item => item.id === selectedEdge.value) || null)
const sideOpen = computed(() => directoryOpen.value || node.value !== null || edge.value !== null)
const labels = computed(() => new Map((graph.value?.nodes || []).map(item => {
  const parts = splitGraphemes(item.name)
  return [item.id, parts && parts.length > 11 ? `${parts.slice(0, 10).join('')}…` : item.name]
})))

function readTheme() {
  if (typeof document === 'undefined' || typeof getComputedStyle !== 'function') return
  const root = document.documentElement
  const cs = getComputedStyle(root)
  const dark = root.dataset.mraAppearance === 'dark'
  themeColors = {
    dark,
    primary: cs.getPropertyValue('--primary').trim() || (dark ? '#4da3ff' : '#0071e3'),
    brand: cs.getPropertyValue('--mra-brand').trim() || (dark ? '#4da3ff' : '#0071e3'),
    text: cs.getPropertyValue('--text').trim() || (dark ? '#f1f5f9' : '#0f172a'),
    muted: cs.getPropertyValue('--muted').trim() || (dark ? '#94a3b8' : '#64748b'),
    surface: cs.getPropertyValue('--surface').trim() || (dark ? '#101624' : '#ffffff'),
    bg: cs.getPropertyValue('--bg').trim() || (dark ? '#070b14' : '#f5f8fc'),
    nodePalette: dark
      ? { project: '#a5b4fc', pipeline: '#38bdf8', station: '#22d3ee', equipment: '#c4b5fd', term: '#60a5fa', standard: '#34d399', clause: '#2dd4bf' }
      : { project: '#6366f1', pipeline: '#0ea5e9', station: '#06b6d4', equipment: '#8b5cf6', term: '#0071e3', standard: '#10b981', clause: '#14b8a6' },
  }
}

function syncSphereGeometry(preserveExisting = true) {
  const nodes = graph.value?.nodes || []
  const ids = nodes.map(n => n.id)
  sphereNodes = buildSphereNodes(ids, edgePairs.value, preserveExisting ? sphereNodes : undefined)
}

function currentSphereRadius() {
  // Generous balanced sphere radius accounting for top HUD & drawer clearance
  const base = Math.min(viewportW * 0.31, viewportH * 0.355)
  const minR = viewportW < 520 ? 112 : 148
  const maxR = fullscreen.value ? 340 : 280
  return Math.max(minR, Math.min(maxR, base)) * zoom.value
}
function sphereCenter() {
  // Subtle shift left when right drawer is open on desktop
  const shiftX = sideOpen.value && viewportW > 860 ? -Math.min(130, viewportW * 0.1) : 0
  return { cx: viewportW / 2 + shiftX, cy: viewportH / 2 + (viewportW < 720 ? -8 : 8) }
}

function syncCanvasSize() {
  const el = canvas.value
  const host = stage.value
  if (!el || !host) return
  const rect = host.getBoundingClientRect()
  viewportW = Math.max(240, rect.width || 800)
  viewportH = Math.max(240, rect.height || 520)
  dpr = Math.min(typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1, 2)
  el.width = Math.round(viewportW * dpr)
  el.height = Math.round(viewportH * dpr)
  el.style.width = '100%'
  el.style.height = '100%'
  ctx = el.getContext?.('2d') || null
}

function isNodeDim(id: number) {
  if (matches.value !== null && !matches.value.has(id)) return true
  if (nearIds.value !== null && !nearIds.value.has(id)) return true
  return false
}
function isEdgeNear(item: GraphEdge) {
  const id = focusId.value
  return id !== null && (item.subject_id === id || item.object_id === id)
}
function isEdgeDim(item: GraphEdge) {
  if (focusId.value !== null && !isEdgeNear(item) && selectedEdge.value !== item.id && hoveredEdge.value !== item.id) return true
  if (matches.value !== null && !matches.value.has(item.subject_id) && !matches.value.has(item.object_id)) return true
  return false
}

function drawGraticuleHalf(
  c: CanvasRenderingContext2D,
  front: boolean,
  R: number,
  cx: number,
  cy: number,
  primaryRgb: [number, number, number],
  mutedRgb: [number, number, number],
  dark: boolean,
) {
  c.save()
  c.lineCap = 'round'
  if (!front) c.setLineDash([4, 6])

  const drawCurve = (pts: Vec3[], highlight: boolean) => {
    let drawing = false
    c.beginPath()
    for (let i = 0; i < pts.length; i++) {
      const world = rotateVecByQuat(pts[i]!, orientation)
      const keep = front ? world.z >= -0.02 : world.z < 0.02
      if (!keep) {
        drawing = false
        continue
      }
      const p = project3D(world, R, cx, cy, FOV)
      if (!drawing) {
        c.moveTo(p.sx, p.sy)
        drawing = true
      } else {
        c.lineTo(p.sx, p.sy)
      }
    }
    if (front) {
      c.lineWidth = highlight ? 1.05 : 0.78
      c.strokeStyle = highlight
        ? rgba(primaryRgb, dark ? 0.28 : 0.21)
        : rgba(mixRgb(mutedRgb, primaryRgb, 0.45), dark ? 0.16 : 0.12)
    } else {
      c.lineWidth = highlight ? 0.72 : 0.6
      c.strokeStyle = rgba(mutedRgb, dark ? (highlight ? 0.12 : 0.08) : (highlight ? 0.11 : 0.075))
    }
    c.stroke()
  }

  for (let i = 0; i < MERIDIANS.length; i++) {
    drawCurve(MERIDIANS[i]!, i === 0 || i === 3)
  }
  for (const lat of LATITUDES) {
    drawCurve(lat.pts, lat.equator)
  }
  c.restore()
}

function drawRoundedRect(c: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  c.beginPath()
  c.moveTo(x + r, y)
  c.lineTo(x + w - r, y)
  c.quadraticCurveTo(x + w, y, x + w, y + r)
  c.lineTo(x + w, y + h - r)
  c.quadraticCurveTo(x + w, y + h, x + w - r, y + h)
  c.lineTo(x + r, y + h)
  c.quadraticCurveTo(x, y + h, x, y + h - r)
  c.lineTo(x, y + r)
  c.quadraticCurveTo(x, y, x + r, y)
  c.closePath()
}

function renderFrame() {
  const c = ctx
  const currentGraph = graph.value
  if (!c || !currentGraph) return

  c.save()
  c.setTransform(dpr, 0, 0, dpr, 0, 0)
  c.clearRect(0, 0, viewportW, viewportH)

  const { dark } = themeColors
  const primaryRgb = parseColorRgb(themeColors.primary)
  const textRgb = parseColorRgb(themeColors.text)
  const mutedRgb = parseColorRgb(themeColors.muted)
  const surfaceRgb = parseColorRgb(themeColors.surface)
  const bgRgb = parseColorRgb(themeColors.bg)
  const white: [number, number, number] = [255, 255, 255]

  const R = currentSphereRadius()
  const { cx, cy } = sphereCenter()

  // Layer 1: subtle parallax dust stars reacting to sphere orientation
  const driftVec = rotateVecByQuat({ x: 0, y: 0, z: 1 }, orientation)
  for (let i = 0; i < STAR_DUST.length; i++) {
    const s = STAR_DUST[i]!
    const px = ((s.x * viewportW + driftVec.x * 26) % viewportW + viewportW) % viewportW
    const py = ((s.y * viewportH - driftVec.y * 22) % viewportH + viewportH) % viewportH
    const twinkle = motion.value ? 0.55 + 0.45 * Math.sin(animClock * 1.4 + s.phase) : 0.72
    c.beginPath()
    c.arc(px, py, s.r, 0, Math.PI * 2)
    c.fillStyle = rgba(mixRgb(mutedRgb, primaryRgb, 0.55), (dark ? 0.24 : 0.16) * twinkle)
    c.fill()
  }

  // Layer 2: ambient volumetric aura behind sphere
  const auraGrad = c.createRadialGradient(cx, cy, R * 0.2, cx, cy, R * 1.65)
  auraGrad.addColorStop(0, rgba(primaryRgb, dark ? 0.16 : 0.085))
  auraGrad.addColorStop(0.55, rgba(primaryRgb, dark ? 0.055 : 0.032))
  auraGrad.addColorStop(1, rgba(primaryRgb, 0))
  c.fillStyle = auraGrad
  c.beginPath()
  c.arc(cx, cy, R * 1.65, 0, Math.PI * 2)
  c.fill()

  // Layer 3: back hemisphere 3D graticule (z < 0)
  drawGraticuleHalf(c, false, R, cx, cy, primaryRgb, mutedRgb, dark)

  // Layer 4: translucent 3D glass sphere body shading + rim Fresnel glow
  const rimGrad = c.createRadialGradient(cx - R * 0.32, cy - R * 0.34, R * 0.06, cx, cy, R * 1.03)
  if (dark) {
    rimGrad.addColorStop(0, rgba(mixRgb(primaryRgb, white, 0.55), 0.11))
    rimGrad.addColorStop(0.45, rgba(primaryRgb, 0.035))
    rimGrad.addColorStop(0.84, rgba(primaryRgb, 0.06))
    rimGrad.addColorStop(1, rgba(mixRgb(primaryRgb, white, 0.3), 0.24))
  } else {
    rimGrad.addColorStop(0, rgba(white, 0.52))
    rimGrad.addColorStop(0.48, rgba(mixRgb(primaryRgb, white, 0.72), 0.09))
    rimGrad.addColorStop(0.86, rgba(primaryRgb, 0.06))
    rimGrad.addColorStop(1, rgba(primaryRgb, 0.2))
  }
  c.beginPath()
  c.arc(cx, cy, R * 1.02, 0, Math.PI * 2)
  c.fillStyle = rimGrad
  c.fill()

  // Crisp subtle spherical rim arc highlight
  c.beginPath()
  c.arc(cx, cy, R * 1.02, 0, Math.PI * 2)
  c.lineWidth = 1.15
  c.strokeStyle = rgba(mixRgb(primaryRgb, white, dark ? 0.25 : 0.18), dark ? 0.28 : 0.24)
  c.stroke()

  // Layer 5: front hemisphere 3D graticule (z >= 0)
  drawGraticuleHalf(c, true, R, cx, cy, primaryRgb, mutedRgb, dark)

  // Pre-project all nodes, local positions & types
  const worldMap = new Map<number, { local: Vec3; world: Vec3; pt: ProjectedPoint; state: SphereNodeState; type: string }>()
  for (const item of currentGraph.nodes) {
    const st = sphereNodes.get(item.id)
    if (!st) continue
    const local = nodeLocalPosition(st)
    const world = rotateVecByQuat(local, orientation)
    const pt = project3D(world, R, cx, cy, FOV)
    worldMap.set(item.id, { local, world, pt, state: st, type: item.type })
  }

  // Layer 6: 3D curved great-circle fiber arcs sorted back-to-front + dual-color gradient & comet pulses
  const edgeEntries = currentGraph.edges
    .map(edgeItem => {
      const a = worldMap.get(edgeItem.subject_id)
      const b = worldMap.get(edgeItem.object_id)
      if (!a || !b) return null
      const pts3 = sampleSphereArc(a.local, b.local, 16, 1.045)
      const pts = pts3.map(p => project3D(rotateVecByQuat(p, orientation), R, cx, cy, FOV))
      const midZ = pts[Math.floor(pts.length / 2)]!.z
      return { edgeItem, pts, midZ, typeA: a.type, typeB: b.type }
    })
    .filter((entry): entry is NonNullable<typeof entry> => entry !== null)
    .sort((a, b) => a.midZ - b.midZ)

  lastProjectedEdges = []
  const activeEdgeLabels: Array<{ edgeItem: GraphEdge; x: number; y: number }> = []

  for (const { edgeItem, pts, midZ, typeA, typeB } of edgeEntries) {
    const highlighted = isEdgeNear(edgeItem) || selectedEdge.value === edgeItem.id || hoveredEdge.value === edgeItem.id
    const dim = isEdgeDim(edgeItem)
    const depth = Math.max(0, Math.min(1, (midZ + 1.05) / 2.1))
    const baseAlpha = highlighted ? 0.92 : dim ? 0.075 : 0.16 + depth * 0.42
    const strokeWidth = highlighted ? 2.0 : 0.72 + depth * 0.85

    const rgbA = parseColorRgb(themeColors.nodePalette[typeA] || themeColors.primary)
    const rgbB = parseColorRgb(themeColors.nodePalette[typeB] || themeColors.primary)
    const gradA = highlighted ? mixRgb(rgbA, primaryRgb, 0.35) : mixRgb(mutedRgb, rgbA, 0.42 + depth * 0.34)
    const gradB = highlighted ? mixRgb(rgbB, primaryRgb, 0.35) : mixRgb(mutedRgb, rgbB, 0.42 + depth * 0.34)
    const pStart = pts[0]!
    const pEnd = pts[pts.length - 1]!
    const edgeGrad = c.createLinearGradient(pStart.sx, pStart.sy, pEnd.sx, pEnd.sy)
    edgeGrad.addColorStop(0, rgba(gradA, baseAlpha))
    edgeGrad.addColorStop(1, rgba(gradB, baseAlpha))

    c.beginPath()
    c.moveTo(pStart.sx, pStart.sy)
    for (let i = 1; i < pts.length; i++) c.lineTo(pts[i]!.sx, pts[i]!.sy)
    c.lineWidth = strokeWidth
    c.lineCap = 'round'
    c.strokeStyle = edgeGrad
    c.stroke()

    lastProjectedEdges.push({ id: edgeItem.id, pts, midZ })

    // Travelling fiber-optic light pulse with subtle fading comet tail
    if (motion.value && !dim && (highlighted || depth > 0.28)) {
      const speed = highlighted ? 0.54 : 0.22
      const basePhase = (animClock * speed + edgeItem.id * 0.37) % 1
      const tailSteps = highlighted ? [0, -0.045, -0.09] : [0, -0.04, -0.075]
      for (let tIdx = tailSteps.length - 1; tIdx >= 0; tIdx--) {
        const ph = (basePhase + tailSteps[tIdx]! + 1) % 1
        const fIdx = ph * (pts.length - 1)
        const idx0 = Math.floor(fIdx)
        const idx1 = Math.min(pts.length - 1, idx0 + 1)
        const frac = fIdx - idx0
        const lx = pts[idx0]!.sx + (pts[idx1]!.sx - pts[idx0]!.sx) * frac
        const ly = pts[idx0]!.sy + (pts[idx1]!.sy - pts[idx0]!.sy) * frac
        const lz = pts[idx0]!.z + (pts[idx1]!.z - pts[idx0]!.z) * frac
        const pDepth = Math.max(0, Math.min(1, (lz + 1.05) / 2.1))
        const tailRgb = mixRgb(rgbA, rgbB, ph)
        const falloff = tIdx === 0 ? 1 : tIdx === 1 ? 0.55 : 0.28
        const pr = (highlighted ? 2.6 : 1.55 + pDepth * 0.85) * (tIdx === 0 ? 1 : tIdx === 1 ? 0.72 : 0.48)

        if (tIdx === 0) {
          const glow = c.createRadialGradient(lx, ly, 0, lx, ly, pr * 2.8)
          glow.addColorStop(0, rgba(mixRgb(tailRgb, white, dark ? 0.65 : 0.38), highlighted ? 0.92 : 0.66 * pDepth))
          glow.addColorStop(0.45, rgba(tailRgb, highlighted ? 0.42 : 0.22 * pDepth))
          glow.addColorStop(1, rgba(tailRgb, 0))
          c.fillStyle = glow
          c.beginPath()
          c.arc(lx, ly, pr * 2.8, 0, Math.PI * 2)
          c.fill()
        }

        c.fillStyle = rgba(mixRgb(tailRgb, white, tIdx === 0 ? (dark ? 0.88 : 0.72) : 0.32), (highlighted ? 0.92 : 0.74 * pDepth) * falloff)
        c.beginPath()
        c.arc(lx, ly, Math.max(0.8, pr * 0.62), 0, Math.PI * 2)
        c.fill()
      }
    }

    if (highlighted && midZ > -0.75) {
      const midPt = pts[Math.floor(pts.length / 2)]!
      activeEdgeLabels.push({ edgeItem, x: midPt.sx, y: midPt.sy })
    }
  }

  // Layer 7: Apple / Stripe-style 3-layer optical crystal star nodes sorted back-to-front
  const nodeEntries = currentGraph.nodes
    .map(item => {
      const w = worldMap.get(item.id)
      return w ? { item, ...w } : null
    })
    .filter((entry): entry is NonNullable<typeof entry> => entry !== null)
    .sort((a, b) => a.world.z - b.world.z)

  lastProjectedNodes = new Map()
  const labelQueue: Array<{
    text: string
    x: number
    y: number
    alpha: number
    priority: number
    fontSize: number
    color: [number, number, number]
    selected: boolean
  }> = []

  for (const { item, pt, state: st } of nodeEntries) {
    const baseRgb = parseColorRgb(themeColors.nodePalette[item.type] || themeColors.primary)
    const isSelected = selectedNode.value === item.id
    const isHovered = hoveredNode.value === item.id
    const isDragged = nodeDrag?.id === item.id
    const isFocus = isSelected || isHovered || isDragged
    const dim = isNodeDim(item.id)
    const isEntering = entering.value.has(item.id)
    const isHub = st.degree >= 3

    const depthAlpha = dim ? 0.14 : isFocus ? 1 : 0.28 + pt.depth * 0.72
    const coreR = Math.max(2.2, (2.4 + 3.4 * pt.depth) * (0.88 + (st.radiusScale - 0.92) * 0.55) * pt.scale * (isFocus ? 1.28 : 1))
    const showGlassRing = pt.depth > 0.34 || isFocus
    const ringR = showGlassRing ? coreR + (isFocus ? 5.2 : 3.6) * pt.scale : coreR
    lastProjectedNodes.set(item.id, { pt, radius: ringR + 2, id: item.id })

    // Expanding soft ripple for selected/focused node
    if (isFocus && motion.value) {
      const pulse = (animClock * 0.85) % 1
      c.beginPath()
      c.arc(pt.sx, pt.sy, ringR + 3 + pulse * 16, 0, Math.PI * 2)
      c.lineWidth = 1.25
      c.strokeStyle = rgba(baseRgb, (1 - pulse) * 0.62)
      c.stroke()
    } else if (isEntering && motion.value) {
      c.beginPath()
      c.arc(pt.sx, pt.sy, ringR + 5, 0, Math.PI * 2)
      c.lineWidth = 1
      c.strokeStyle = rgba(baseRgb, 0.42)
      c.stroke()
    }

    // 1. Pure soft outer aura (zero muddy dark edges)
    const auraR = coreR * (isFocus ? 3.8 : 2.6)
    const aura = c.createRadialGradient(pt.sx, pt.sy, coreR * 0.18, pt.sx, pt.sy, auraR)
    aura.addColorStop(0, rgba(baseRgb, depthAlpha * (isFocus ? (dark ? 0.5 : 0.32) : (dark ? 0.38 : 0.22))))
    aura.addColorStop(0.5, rgba(baseRgb, depthAlpha * (dark ? 0.14 : 0.08)))
    aura.addColorStop(1, rgba(baseRgb, 0))
    c.fillStyle = aura
    c.beginPath()
    c.arc(pt.sx, pt.sy, auraR, 0, Math.PI * 2)
    c.fill()

    // 2. Frosted liquid-glass cradle ring (foreground / focused nodes)
    if (showGlassRing) {
      c.beginPath()
      c.arc(pt.sx, pt.sy, ringR, 0, Math.PI * 2)
      c.fillStyle = dark
        ? `rgba(12, 19, 34, ${(0.56 * depthAlpha).toFixed(3)})`
        : `rgba(255, 255, 255, ${(0.72 * depthAlpha).toFixed(3)})`
      c.fill()
      c.lineWidth = isFocus ? 1.5 : 1.05
      c.strokeStyle = rgba(isFocus ? mixRgb(baseRgb, white, dark ? 0.25 : 0.05) : baseRgb, depthAlpha * (isFocus ? 0.92 : dark ? 0.62 : 0.55))
      c.stroke()

      // Rotating dual-arc star-orbit reticle for hubs or focused nodes
      if ((isHub && pt.depth > 0.48 && !dim) || isFocus) {
        const orbitR = ringR + 3.8 * pt.scale
        const arcSpan = (110 * Math.PI) / 180
        const rot = (motion.value ? animClock * 0.45 : 0) + item.id * 0.6
        c.save()
        c.lineWidth = 0.9
        c.lineCap = 'round'
        c.strokeStyle = rgba(mixRgb(baseRgb, white, dark ? 0.32 : 0.08), depthAlpha * (isFocus ? 0.78 : 0.42))
        c.beginPath()
        c.arc(pt.sx, pt.sy, orbitR, rot, rot + arcSpan)
        c.stroke()
        c.beginPath()
        c.arc(pt.sx, pt.sy, orbitR, rot + Math.PI, rot + Math.PI + arcSpan)
        c.stroke()
        c.restore()
      }
    }

    // 3. Luminous gemstone crystal core + tiny pinpoint white glint
    const coreGrad = c.createRadialGradient(pt.sx, pt.sy, 0, pt.sx, pt.sy, coreR)
    coreGrad.addColorStop(0, rgba(mixRgb(baseRgb, white, dark ? 0.72 : 0.48), depthAlpha))
    coreGrad.addColorStop(1, rgba(baseRgb, depthAlpha))
    c.beginPath()
    c.arc(pt.sx, pt.sy, coreR, 0, Math.PI * 2)
    c.fillStyle = coreGrad
    c.fill()

    if (pt.depth > 0.36 || isFocus) {
      c.beginPath()
      c.arc(pt.sx, pt.sy, Math.max(0.9, coreR * 0.32), 0, Math.PI * 2)
      c.fillStyle = rgba(white, depthAlpha * (dark ? 0.96 : 0.9))
      c.fill()
    }

    // Queue floating frosted micro-capsule labels for crisp foreground / focused nodes
    const labelText = labels.value.get(item.id) || item.name
    if (isFocus || matches.value?.has(item.id) || (pt.depth > 0.46 && !dim)) {
      const priority = isSelected ? 4 : isHovered || isDragged ? 3.5 : matches.value?.has(item.id) ? 3 : 1 + pt.depth
      const fontSize = isFocus ? 12 : 11
      labelQueue.push({
        text: labelText,
        x: pt.sx,
        y: pt.sy + ringR + 13,
        alpha: isFocus ? 1 : Math.min(0.96, 0.42 + (pt.depth - 0.42) * 0.95),
        priority,
        fontSize,
        color: baseRgb,
        selected: isFocus,
      })
    }
  }

  // Layer 8: highlighted edge predicate mini-capsules
  c.save()
  c.font = `600 10px -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif`
  c.textAlign = 'center'
  c.textBaseline = 'middle'
  for (const { edgeItem, x, y } of activeEdgeLabels) {
    const label = graphRelationLabels[edgeItem.predicate]
    const w = c.measureText(label).width + 14
    const h = 19
    drawRoundedRect(c, x - w / 2, y - h / 2, w, h, 9.5)
    c.fillStyle = rgba(surfaceRgb, dark ? 0.86 : 0.9)
    c.fill()
    c.lineWidth = 0.9
    c.strokeStyle = rgba(primaryRgb, 0.48)
    c.stroke()
    c.fillStyle = rgba(textRgb, 0.95)
    c.fillText(label, x, y + 0.5)
  }
  c.restore()

  // Layer 9: collision-aware floating frosted micro-capsule labels with mini color dots
  labelQueue.sort((a, b) => b.priority - a.priority)
  const placed: Array<{ l: number; r: number; t: number; b: number }> = []
  c.save()
  c.textAlign = 'left'
  c.textBaseline = 'middle'
  for (const lbl of labelQueue) {
    c.font = `${lbl.selected ? 600 : 500} ${lbl.fontSize}px -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif`
    const dotR = lbl.selected ? 2.8 : 2.25
    const dotGap = 6
    const padX = lbl.selected ? 9 : 8
    const textW = c.measureText(lbl.text).width
    const w = padX * 2 + dotR * 2 + dotGap + textW
    const h = lbl.selected ? 23 : 20
    const box = { l: lbl.x - w / 2, r: lbl.x + w / 2, t: lbl.y - h / 2, b: lbl.y + h / 2 }
    if (!lbl.selected && placed.some(p => !(box.r + 3 < p.l || box.l - 3 > p.r || box.b + 2 < p.t || box.t - 2 > p.b))) {
      continue
    }
    placed.push(box)
    c.save()
    c.globalAlpha = lbl.alpha
    if (lbl.selected) {
      c.shadowColor = dark ? 'rgba(0, 0, 0, 0.45)' : 'rgba(15, 23, 42, 0.14)'
      c.shadowBlur = 12
      c.shadowOffsetY = 3
    }
    drawRoundedRect(c, box.l, box.t, w, h, h / 2)
    c.fillStyle = lbl.selected
      ? (dark ? 'rgba(15, 23, 42, 0.88)' : 'rgba(255, 255, 255, 0.94)')
      : (dark ? 'rgba(15, 23, 42, 0.72)' : 'rgba(255, 255, 255, 0.78)')
    c.fill()
    c.shadowColor = 'transparent'
    c.shadowBlur = 0
    c.shadowOffsetY = 0
    c.lineWidth = lbl.selected ? 1.2 : 0.75
    c.strokeStyle = lbl.selected
      ? rgba(lbl.color, 0.72)
      : (dark ? 'rgba(186, 214, 255, 0.18)' : 'rgba(15, 23, 42, 0.1)')
    c.stroke()

    // Mini type color indicator dot
    const dotCx = box.l + padX + dotR
    c.beginPath()
    c.arc(dotCx, lbl.y, dotR, 0, Math.PI * 2)
    c.fillStyle = rgba(lbl.color, 0.95)
    c.fill()

    // Crisp label text
    c.fillStyle = rgba(textRgb, lbl.selected ? 0.99 : 0.92)
    c.fillText(lbl.text, dotCx + dotR + dotGap, lbl.y + 0.5)
    c.restore()
  }
  c.restore()

  c.restore()
}

function startLoop() {
  if (typeof requestAnimationFrame !== 'function' || raf) return
  lastFrameTs = 0
  const tick = (ts: number) => {
    raf = 0
    if (!mounted) return
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
    const dt = lastFrameTs ? Math.min(0.05, Math.max(0.001, (ts - lastFrameTs) / 1000)) : 0.016
    lastFrameTs = ts
    animClock += dt

    // Smooth zoom interpolation
    if (Math.abs(targetZoom - zoom.value) > 0.001) {
      zoom.value += (targetZoom - zoom.value) * Math.min(1, dt * 11)
    }
    if (resetZoomAnim) {
      const p = Math.min(1, (ts - resetZoomAnim.startedAt) / resetZoomAnim.duration)
      const ease = 1 - (1 - p) ** 3
      zoom.value = resetZoomAnim.start + (resetZoomAnim.end - resetZoomAnim.start) * ease
      targetZoom = zoom.value
      if (p >= 1) resetZoomAnim = null
    }

    // Focus slerp animation takes priority over inertia & auto-rotate
    if (focusAnim) {
      const p = Math.min(1, (ts - focusAnim.startedAt) / focusAnim.duration)
      const ease = 1 - (1 - p) ** 3
      orientation = slerpQuat(focusAnim.start, focusAnim.end, ease)
      if (p >= 1) focusAnim = null
    } else if (!orbitDrag && !nodeDrag) {
      // Inertia damping
      const speed = Math.hypot(velX, velY)
      if (speed > 0.003) {
        const qY = quatFromAxisAngle(0, 1, 0, velX * dt)
        const qX = quatFromAxisAngle(1, 0, 0, velY * dt)
        orientation = multiplyQuat(multiplyQuat(qX, qY), orientation)
        const decay = Math.pow(0.055, dt) // smooth Apple-like deceleration
        velX *= decay
        velY *= decay
      } else {
        velX = 0
        velY = 0
      }

      // Gentle auto-rotation resumes smoothly after idle pause
      const idle = ts - lastInteractionAt
      const wantAuto = motion.value && autoRotate.value && idle > IDLE_RESUME_MS && selectedNode.value === null
      const targetBlend = wantAuto ? 1 : 0
      autoSpinBlend += (targetBlend - autoSpinBlend) * Math.min(1, dt * 2.2)
      if (autoSpinBlend > 0.01) {
        const qSpinY = quatFromAxisAngle(0, 1, 0, 0.2 * autoSpinBlend * dt)
        const qSpinX = quatFromAxisAngle(1, 0, 0, Math.sin(animClock * 0.45) * 0.032 * autoSpinBlend * dt)
        orientation = multiplyQuat(multiplyQuat(qSpinX, qSpinY), orientation)
      }
    }

    // Spring relaxation for pulled nodes
    stepNodeSprings(sphereNodes.values(), nodeDrag ? nodeDrag.id : null, dt)

    renderFrame()
    raf = requestAnimationFrame(tick)
  }
  raf = requestAnimationFrame(tick)
}

function stopLoop() {
  if (raf && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(raf)
  }
  raf = 0
}

function kickFrame() {
  if (!mounted || !graph.value) return
  if (motion.value) {
    startLoop()
  } else {
    // Still render immediately when reduced-motion is enabled
    renderFrame()
  }
}

function canvasCoords(event: PointerEvent | WheelEvent) {
  const rect = canvas.value!.getBoundingClientRect()
  return { x: event.clientX - rect.left, y: event.clientY - rect.top }
}

function hitTestNode(x: number, y: number): number | null {
  let bestId: number | null = null
  let bestZ = -Infinity
  for (const [id, info] of lastProjectedNodes) {
    const hitR = Math.max(18, info.radius + 7)
    if (Math.hypot(x - info.pt.sx, y - info.pt.sy) <= hitR && info.pt.z > bestZ) {
      bestZ = info.pt.z
      bestId = id
    }
  }
  return bestId
}

function distToSegment(px: number, py: number, ax: number, ay: number, bx: number, by: number) {
  const vx = bx - ax, vy = by - ay
  const lenSq = vx * vx + vy * vy
  if (lenSq < 1e-4) return Math.hypot(px - ax, py - ay)
  const t = Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / lenSq))
  return Math.hypot(px - (ax + t * vx), py - (ay + t * vy))
}

function hitTestEdge(x: number, y: number): number | null {
  let bestId: number | null = null
  let bestZ = -Infinity
  for (const item of lastProjectedEdges) {
    if (item.midZ < -0.6) continue
    for (let i = 0; i < item.pts.length - 1; i++) {
      const a = item.pts[i]!, b = item.pts[i + 1]!
      if (distToSegment(x, y, a.sx, a.sy, b.sx, b.sy) < 9 && item.midZ > bestZ) {
        bestZ = item.midZ
        bestId = item.id
      }
    }
  }
  return bestId
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0 || !canvas.value || !graph.value) return
  const pos = canvasCoords(event)
  const now = performance.now()
  lastInteractionAt = now
  focusAnim = null
  resetZoomAnim = null

  const hitNodeId = hitTestNode(pos.x, pos.y)
  if (hitNodeId !== null) {
    // Capture direct neighbors for soft elastic follow while dragging node
    hitNeighbors = []
    for (const e of graph.value.edges) {
      if (e.subject_id === hitNodeId && e.object_id !== hitNodeId) hitNeighbors.push({ id: e.object_id, weight: 0.24 })
      else if (e.object_id === hitNodeId && e.subject_id !== hitNodeId) hitNeighbors.push({ id: e.subject_id, weight: 0.24 })
    }
    nodeDrag = {
      id: hitNodeId,
      pointer: event.pointerId,
      startX: pos.x,
      startY: pos.y,
      lastX: pos.x,
      lastY: pos.y,
      moved: false,
    }
    cursorMode.value = 'grabbing'
    canvas.value.setPointerCapture?.(event.pointerId)
    kickFrame()
    return
  }

  orbitDrag = {
    pointer: event.pointerId,
    lastX: pos.x,
    lastY: pos.y,
    startX: pos.x,
    startY: pos.y,
    lastT: now,
    moved: false,
  }
  velX = 0
  velY = 0
  cursorMode.value = 'grabbing'
  canvas.value.setPointerCapture?.(event.pointerId)
  kickFrame()
}

function onPointerMove(event: PointerEvent) {
  if (!canvas.value || !graph.value) return
  const pos = canvasCoords(event)
  const now = performance.now()

  if (nodeDrag && nodeDrag.pointer === event.pointerId) {
    const dx = pos.x - nodeDrag.lastX
    const dy = pos.y - nodeDrag.lastY
    nodeDrag.lastX = pos.x
    nodeDrag.lastY = pos.y
    if (Math.hypot(pos.x - nodeDrag.startX, pos.y - nodeDrag.startY) > 4) {
      nodeDrag.moved = true
    }
    const delta3 = screenDeltaToLocal3D(dx, dy, currentSphereRadius(), orientation)
    const st = sphereNodes.get(nodeDrag.id)
    if (st) {
      st.ox += delta3.x
      st.oy += delta3.y
      st.oz += delta3.z
      // Clamp pulled node gently to 1.35R elastic tension
      const len = Math.hypot(st.bx + st.ox, st.by + st.oy, st.bz + st.oz)
      if (len > 1.35) {
        const k = 1.35 / len
        st.ox = (st.bx + st.ox) * k - st.bx
        st.oy = (st.by + st.oy) * k - st.by
        st.oz = (st.bz + st.oz) * k - st.bz
      }
      st.vx = 0; st.vy = 0; st.vz = 0
    }
    for (const nb of hitNeighbors) {
      const nst = sphereNodes.get(nb.id)
      if (nst) {
        nst.ox += delta3.x * nb.weight
        nst.oy += delta3.y * nb.weight
        nst.oz += delta3.z * nb.weight
      }
    }
    lastInteractionAt = now
    if (!motion.value) renderFrame()
    return
  }

  if (orbitDrag && orbitDrag.pointer === event.pointerId) {
    const dx = pos.x - orbitDrag.lastX
    const dy = pos.y - orbitDrag.lastY
    const dtSec = Math.max(0.008, (now - orbitDrag.lastT) / 1000)
    orbitDrag.lastX = pos.x
    orbitDrag.lastY = pos.y
    orbitDrag.lastT = now
    if (Math.hypot(pos.x - orbitDrag.startX, pos.y - orbitDrag.startY) > 4) {
      orbitDrag.moved = true
    }
    const R = Math.max(110, currentSphereRadius())
    const yaw = (dx / R) * 1.45
    const pitch = (dy / R) * 1.45
    const qY = quatFromAxisAngle(0, 1, 0, yaw)
    const qX = quatFromAxisAngle(1, 0, 0, pitch)
    orientation = multiplyQuat(multiplyQuat(qX, qY), orientation)
    velX = Math.max(-4.5, Math.min(4.5, yaw / dtSec))
    velY = Math.max(-4.5, Math.min(4.5, pitch / dtSec))
    lastInteractionAt = now
    if (!motion.value) renderFrame()
    return
  }

  // Hover detection
  const nodeHit = hitTestNode(pos.x, pos.y)
  if (nodeHit !== hoveredNode.value) hoveredNode.value = nodeHit
  if (nodeHit === null) {
    const edgeHit = hitTestEdge(pos.x, pos.y)
    if (edgeHit !== hoveredEdge.value) hoveredEdge.value = edgeHit
    cursorMode.value = edgeHit !== null ? 'pointer' : 'grab'
  } else {
    hoveredEdge.value = null
    cursorMode.value = 'pointer'
  }
  if (!motion.value) renderFrame()
}

function onPointerUp(event: PointerEvent) {
  const pos = canvas.value ? canvasCoords(event) : { x: 0, y: 0 }
  if (nodeDrag && nodeDrag.pointer === event.pointerId) {
    const st = sphereNodes.get(nodeDrag.id)
    if (!nodeDrag.moved) {
      choose(nodeDrag.id, true)
    } else if (st) {
      // Re-anchor pulled node onto its new direction on the unit sphere so it springs back smoothly
      const current = { x: st.bx + st.ox, y: st.by + st.oy, z: st.bz + st.oz }
      const newUnit = normalizeVec(current)
      st.ox = current.x - newUnit.x
      st.oy = current.y - newUnit.y
      st.oz = current.z - newUnit.z
      st.bx = newUnit.x
      st.by = newUnit.y
      st.bz = newUnit.z
    }
    hitNeighbors = []
    nodeDrag = null
    cursorMode.value = 'grab'
    lastInteractionAt = performance.now()
    kickFrame()
    return
  }

  if (orbitDrag && orbitDrag.pointer === event.pointerId) {
    if (!orbitDrag.moved) {
      const edgeHit = hitTestEdge(pos.x, pos.y)
      if (edgeHit !== null) {
        chooseEdge(edgeHit)
      } else if (selectedNode.value !== null || selectedEdge.value !== null) {
        selectedNode.value = null
        selectedEdge.value = null
      }
    }
    orbitDrag = null
    cursorMode.value = 'grab'
    lastInteractionAt = performance.now()
    kickFrame()
  }
}

function onPointerLeave() {
  if (!orbitDrag && !nodeDrag) {
    hoveredNode.value = null
    hoveredEdge.value = null
    cursorMode.value = 'grab'
    if (!motion.value) renderFrame()
  }
}

function onWheel(event: WheelEvent) {
  event.preventDefault()
  if (event.deltaY === 0) return
  resetZoomAnim = null
  const factor = event.deltaY < 0 ? 1.1 : 1 / 1.1
  targetZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, targetZoom * factor))
  if (!motion.value) zoom.value = targetZoom
  lastInteractionAt = performance.now()
  kickFrame()
}

function changeZoom(direction: 1 | -1) {
  resetZoomAnim = null
  targetZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, targetZoom * (direction > 0 ? 1.18 : 1 / 1.18)))
  if (!motion.value) zoom.value = targetZoom
  kickFrame()
}

function resetView() {
  const now = performance.now()
  lastInteractionAt = now - IDLE_RESUME_MS
  velX = 0
  velY = 0
  if (motion.value) {
    focusAnim = { start: orientation, end: defaultOrientation(), startedAt: now, duration: 540 }
    resetZoomAnim = { start: zoom.value, end: 1, startedAt: now, duration: 480 }
  } else {
    orientation = defaultOrientation()
    zoom.value = 1
    targetZoom = 1
  }
  kickFrame()
}

function focusOnNode(id: number) {
  const st = sphereNodes.get(id)
  if (!st) return
  const targetQ = quatAlignToFront({ x: st.bx, y: st.by, z: st.bz })
  velX = 0
  velY = 0
  lastInteractionAt = performance.now()
  if (motion.value) {
    focusAnim = { start: orientation, end: targetQ, startedAt: performance.now(), duration: 520 }
    if (targetZoom < 1.08) targetZoom = 1.08
  } else {
    orientation = targetQ
    renderFrame()
  }
  kickFrame()
}

function toggleAutoRotate() {
  autoRotate.value = !autoRotate.value
  if (autoRotate.value) lastInteractionAt = performance.now() - IDLE_RESUME_MS
  kickFrame()
}

function choose(id: number, center = false) {
  selectedNode.value = id
  selectedEdge.value = null
  if (center) focusOnNode(id)
  else kickFrame()
}
function chooseEdge(id: number) {
  selectedEdge.value = id
  selectedNode.value = null
  kickFrame()
}
function closeSide() {
  selectedNode.value = null
  selectedEdge.value = null
  directoryOpen.value = false
  lastInteractionAt = performance.now()
  kickFrame()
}
function toggleFullscreen() {
  fullscreen.value = !fullscreen.value
  void nextTick(() => {
    syncCanvasSize()
    kickFrame()
  })
}
function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && fullscreen.value) {
    event.preventDefault()
    fullscreen.value = false
    void nextTick(() => { syncCanvasSize(); kickFrame() })
  } else if (event.key === 'Escape' && sideOpen.value) {
    closeSide()
  }
}
function toggleTypeFilter(type: string) {
  typeFilter.value = typeFilter.value === type ? '' : type
  kickFrame()
}
function open(evidence: GraphEvidence) { if (canPreview(evidence)) emit('preview', evidence.version_id, { ...evidence.locator }) }
function predicate(item: GraphEdge) { return graphRelationLabels[item.predicate] }

async function refresh() {
  const changed = await work.refresh()
  if (!mounted) return
  if (state.value === 'expired') { emit('identityExpired'); return }
  if (changed) {
    if (selectedNode.value !== null && !names.value.has(selectedNode.value)) selectedNode.value = null
    if (selectedEdge.value !== null && !graph.value?.edges.some(item => item.id === selectedEdge.value)) selectedEdge.value = null
    syncSphereGeometry(true)
    await nextTick()
    syncCanvasSize()
    kickFrame()
  }
}
function schedule() {
  if (typeof window === 'undefined') return
  window.clearInterval(poll)
  poll = window.setInterval(() => { if (document.visibilityState === 'visible') void refresh() }, POLL_MS)
}
function onVisibilityChange() {
  if (document.visibilityState === 'visible') kickFrame()
  else stopLoop()
}
function onViewportResize() {
  syncCanvasSize()
  if (!motion.value) renderFrame()
}
function focused() { void refresh() }

function syncResizeObserver() {
  if (typeof ResizeObserver === 'undefined' || !stage.value) return
  if (!resizeObserver) {
    resizeObserver = new ResizeObserver(() => {
      syncCanvasSize()
      if (!motion.value) renderFrame()
    })
  }
  resizeObserver.disconnect()
  resizeObserver.observe(stage.value)
}

watch(graph, async value => {
  if (value && mounted) {
    syncSphereGeometry(true)
    await nextTick()
    syncResizeObserver()
    syncCanvasSize()
    kickFrame()
  }
})
watch(() => props.ownerId, () => {
  work.reset(false)
  sphereNodes = new Map()
  selectedNode.value = null
  selectedEdge.value = null
  hoveredNode.value = null
  hoveredEdge.value = null
  directoryOpen.value = false
  fullscreen.value = false
  filter.value = ''
  typeFilter.value = ''
  orientation = defaultOrientation()
  zoom.value = 1
  targetZoom = 1
  velX = 0
  velY = 0
  if (mounted) {
    if (work.hydrateFromCache()) {
      syncSphereGeometry(false)
      void nextTick(() => { syncCanvasSize(); kickFrame() })
    }
    void refresh()
  }
})
watch(sideOpen, () => {
  if (!motion.value) void nextTick(() => renderFrame())
})
watch(() => props.reduceMotion, () => {
  if (!motion.value) { stopLoop(); renderFrame() }
  else kickFrame()
})

onMounted(() => {
  mounted = true
  readTheme()
  if (typeof window !== 'undefined') {
    window.addEventListener('focus', focused)
    window.addEventListener('keydown', onKeydown)
    window.addEventListener('resize', onViewportResize)
  }
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', onVisibilityChange)
  }
  if (typeof MutationObserver !== 'undefined' && typeof document !== 'undefined') {
    themeObserver = new MutationObserver(() => {
      readTheme()
      if (!motion.value) renderFrame()
    })
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-mra-appearance', 'data-mra-theme'] })
  }
  if (typeof ResizeObserver !== 'undefined' && stage.value) {
    resizeObserver = new ResizeObserver(() => {
      syncCanvasSize()
      if (!motion.value) renderFrame()
    })
    resizeObserver.observe(stage.value)
  }
  if (work.hydrateFromCache()) {
    syncSphereGeometry(false)
    void nextTick(() => {
      syncResizeObserver()
      syncCanvasSize()
      kickFrame()
    })
  }
  void refresh()
  schedule()
})

onBeforeUnmount(() => {
  mounted = false
  stopLoop()
  resizeObserver?.disconnect()
  themeObserver?.disconnect()
  if (typeof window !== 'undefined') {
    window.clearInterval(poll)
    window.removeEventListener('focus', focused)
    window.removeEventListener('keydown', onKeydown)
    window.removeEventListener('resize', onViewportResize)
  }
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', onVisibilityChange)
  }
})
</script>

<template>
  <Teleport to="body" :disabled="!fullscreen">
  <section class="knowledge-graph" :class="{ 'is-fullscreen': fullscreen }" aria-label="知识图谱">
    <h2 class="kg-title">知识图谱</h2>

    <!-- 3D Wireframe Sphere Skeleton -->
    <div v-if="state === 'loading' && !graph" class="kg-stage kg-skeleton-stage" role="status" aria-live="polite">
      <div class="kg-hud-glass kg-skeleton-pill">
        <span class="kg-spin-dot" aria-hidden="true"></span>正在编织你的 3D 知识球体…
      </div>
      <div class="kg-skeleton-orb" aria-hidden="true">
        <div class="kg-skel-ring kg-skel-outer"></div>
        <div v-for="(tilt, idx) in SKELETON_ORBITS" :key="idx" class="kg-skel-ring kg-skel-meridian"
          :style="{ transform: `rotateY(${idx * 36}deg) rotateX(${tilt * 40}deg)`, animationDelay: `${idx * 180}ms` }"></div>
        <div class="kg-skel-ring kg-skel-equator"></div>
      </div>
    </div>

    <div v-else-if="stateMessages[state] && !graph" class="kg-center-state">
      <div class="kg-hud-glass kg-error" role="alert">
        <UiIcon name="alert" />
        <p>{{ stateMessages[state] }}</p>
        <button type="button" class="primary" @click="refresh">重新读取</button>
      </div>
    </div>

    <div v-else-if="graph && !graph.nodes.length" class="kg-center-state">
      <div class="kg-hud-glass kg-empty" role="status">
        <UiIcon name="graph" />
        <strong>暂无知识图谱节点</strong>
        <p>你可见的文件还没有生成图谱。文件发布后，图谱会在当晚自动更新。</p>
        <button type="button" class="secondary" :disabled="revalidating" @click="refresh"><UiIcon name="refresh" />刷新检查</button>
      </div>
    </div>

    <!-- Interactive 3D Sphere Stage + Floating Glass HUD -->
    <div v-else-if="graph" ref="stage" class="kg-stage">
      <canvas ref="canvas" class="kg-canvas" :style="{ cursor: cursorMode }" role="img" tabindex="0"
        aria-label="知识图谱 3D 关系球体，支持拖拽旋转与拉动节点，可用右侧列表查看同样内容"
        @pointerdown="onPointerDown" @pointermove="onPointerMove" @pointerup="onPointerUp"
        @pointercancel="onPointerUp" @pointerleave="onPointerLeave" @wheel="onWheel" @dblclick="resetView"></canvas>

      <!-- Top-Left Floating HUD: Search + Counts + Type Filter Chips -->
      <div class="kg-hud-tl">
        <div class="kg-hud-row">
          <label class="kg-hud-glass kg-search">
            <UiIcon name="search" />
            <input v-model="filter" type="search" maxlength="64" placeholder="查找实体或别名" aria-label="查找实体或别名">
          </label>
          <div class="kg-hud-glass kg-stat-pill">
            <span class="kg-stat-dot" :class="{ 'is-syncing': revalidating }" aria-hidden="true"></span>
            <span>{{ graph.nodes.length }} 实体 · {{ graph.edges.length }} 关系</span>
            <span v-if="graph.truncated" class="kg-stat-trunc">精简视图</span>
          </div>
        </div>
        <div v-if="typeCounts.length > 1" class="kg-legend" role="group" aria-label="按实体类型筛选">
          <button v-for="t in typeCounts" :key="t.type" type="button" class="kg-hud-glass kg-legend-chip"
            :class="[`kg-type-${t.type}`]" :aria-pressed="typeFilter === t.type" @click="toggleTypeFilter(t.type)">
            <i aria-hidden="true"></i>{{ t.label }}<span>{{ t.count }}</span>
          </button>
        </div>
      </div>

      <!-- Top-Right Floating HUD: Directory + Auto-rotate + Fullscreen + Refresh -->
      <div class="kg-hud-tr">
        <button type="button" class="kg-hud-glass kg-action-pill" :aria-pressed="directoryOpen"
          aria-label="实体目录" @click="directoryOpen = !directoryOpen">
          <UiIcon name="list" /><span>目录</span><small>{{ graph.nodes.length }}</small>
        </button>
        <button type="button" class="kg-hud-glass kg-icon-pill"
          :aria-pressed="autoRotate"
          :aria-label="autoRotate ? '暂停自动旋转' : '开启自动旋转'"
          :title="autoRotate ? '暂停自动旋转' : '开启自动旋转'"
          @click="toggleAutoRotate">
          <UiIcon :name="autoRotate ? 'pause' : 'play'" />
        </button>
        <button type="button" class="kg-hud-glass kg-icon-pill" :aria-label="fullscreen ? '退出全屏' : '全屏探索'"
          :title="fullscreen ? '退出全屏（Esc）' : '全屏探索'" @click="toggleFullscreen">
          <UiIcon :name="fullscreen ? 'minimize' : 'maximize'" />
        </button>
        <button type="button" class="kg-hud-glass kg-icon-pill" aria-label="刷新" title="刷新"
          :disabled="revalidating" @click="refresh">
          <UiIcon name="refresh" />
        </button>
      </div>

      <!-- Bottom-Left Subtle Control Hint -->
      <p class="kg-hud-bl kg-hud-glass kg-hint-pill" aria-hidden="true">拖拽旋转球体 · 拖拉节点 · 滚轮缩放 · 点击居中</p>

      <!-- Bottom-Right Zoom Controls -->
      <div class="kg-hud-br kg-hud-glass kg-zoom" role="group" aria-label="图谱缩放">
        <button type="button" :disabled="zoom <= MIN_ZOOM + 0.01" aria-label="缩小图谱" @click="changeZoom(-1)">−</button>
        <output aria-label="当前缩放">{{ Math.round(zoom * 100) }}%</output>
        <button type="button" :disabled="zoom >= MAX_ZOOM - 0.01" aria-label="放大图谱" @click="changeZoom(1)">+</button>
        <button type="button" @click="resetView">复位</button>
      </div>

      <!-- Slide-in Floating Glass Drawer (Detail + Full Directory) -->
      <aside class="kg-side" :class="{ 'is-open': sideOpen }" aria-label="图谱详情">
        <div class="kg-side-head">
          <strong>{{ node ? node.name : edge ? '关系依据' : `全部实体（${graph.nodes.length}）` }}</strong>
          <button type="button" class="quiet kg-side-close" aria-label="收起详情面板" @click="closeSide"><UiIcon name="close" /></button>
        </div>
        <div class="kg-side-body">
          <Transition :key="ownerId" name="kg-detail" mode="out-in">
            <section v-if="node" :key="`node-${node.id}`" class="kg-detail">
              <div class="kg-detail-badges">
                <span class="ws-badge kg-type-badge" :class="`kg-type-${node.type}`">{{ typeLabels[node.type] }}</span>
                <span class="ws-badge">{{ nodeEdges.length }} 条关联</span>
              </div>
              <p class="kg-label">别名与名称依据</p>
              <ul><li v-for="alias in node.aliases" :key="alias.id">
                <button type="button" :disabled="!canPreview(alias.evidence)" @click="open(alias.evidence)">
                  <span>{{ alias.name }}</span>
                  <small>{{ locatorLabel(alias.evidence.locator) }}</small>
                </button>
              </li></ul>
              <p class="kg-label">关联关系</p>
              <ul v-if="nodeEdges.length"><li v-for="item in nodeEdges" :key="item.id">
                <button type="button" @click="open(item.evidence)">
                  <span>{{ names.get(item.subject_id) }} → {{ predicate(item) }} → {{ names.get(item.object_id) }}</span>
                  <small>{{ locatorLabel(item.evidence.locator) }}</small>
                </button>
              </li></ul>
              <p v-else class="kg-note">暂无关系。</p>
            </section>
            <section v-else-if="edge" :key="`edge-${edge.id}`" class="kg-detail">
              <h3>{{ names.get(edge.subject_id) }} → {{ predicate(edge) }} → {{ names.get(edge.object_id) }}</h3>
              <button type="button" :disabled="!canPreview(edge.evidence)" @click="open(edge.evidence)">
                <span>查看原文依据</span>
                <small>{{ locatorLabel(edge.evidence.locator) }}</small>
              </button>
            </section>
          </Transition>
          <details class="kg-list" :open="directoryOpen || (!node && !edge)">
            <summary>全部实体（{{ graph.nodes.length }}）</summary>
            <ul><li v-for="item in graph.nodes" :key="item.id" :class="{ 'is-dim': matches !== null && !matches.has(item.id) }">
              <button type="button" :aria-pressed="selectedNode === item.id" @click="choose(item.id, true)">
                <i class="kg-list-dot" :class="`kg-type-${item.type}`" aria-hidden="true"></i>
                <span class="kg-list-name">{{ item.name }}</span>
                <small>{{ typeLabels[item.type] }}</small>
              </button>
            </li></ul>
          </details>
        </div>
      </aside>
    </div>
  </section>
  </Teleport>
</template>

<style scoped>
.knowledge-graph {
  position: relative; display: flex; flex-direction: column; flex: 1;
  width: 100%; height: 100%; min-width: 0; min-height: 0;
  overflow: hidden; color: var(--text); font-family: var(--ws-font);
  background: var(--kg-ambient);
  transition: background-color .28s var(--ease);
}
.knowledge-graph.is-fullscreen { position: fixed; inset: 0; z-index: 90; width: 100vw; height: 100dvh; }
.kg-title { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }

.kg-stage { position: relative; flex: 1; width: 100%; height: 100%; min-height: 0; overflow: hidden; }
.kg-canvas { display: block; width: 100%; height: 100%; border: 0; background: transparent; touch-action: none; outline: none; }

/* Floating frosted glass HUD chrome */
.kg-hud-glass {
  border: 1px solid color-mix(in srgb, var(--mra-glass-border, var(--border)) 76%, var(--border));
  background: var(--mra-glass);
  backdrop-filter: blur(20px) saturate(1.45);
  -webkit-backdrop-filter: blur(20px) saturate(1.45);
  box-shadow: var(--mra-shadow-popover);
  color: var(--text);
}
.kg-hud-tl { position: absolute; z-index: 5; top: 16px; left: 16px; right: 248px; display: grid; gap: 10px; justify-items: start; pointer-events: none; }
.kg-hud-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; pointer-events: none; }
.kg-hud-row > * { pointer-events: auto; }
.kg-hud-tr { position: absolute; z-index: 6; top: 16px; right: 16px; display: flex; align-items: center; gap: 8px; pointer-events: auto; }
.kg-hud-bl { position: absolute; z-index: 4; left: 16px; bottom: 16px; margin: 0; pointer-events: none; }
.kg-hud-br { position: absolute; z-index: 5; right: 16px; bottom: 16px; pointer-events: auto; }

.kg-search { display: flex; align-items: center; gap: 8px; width: min(260px, 56vw); height: 38px; padding: 0 14px; border-radius: 999px; transition: border-color .2s var(--ease), box-shadow .2s var(--ease); }
.kg-search:focus-within { border-color: color-mix(in srgb, var(--primary) 58%, var(--border)); box-shadow: 0 0 0 3px var(--mra-focus); }
.kg-search :deep(.ws-icon) { width: 14px; height: 14px; flex: none; color: var(--muted); }
.kg-search input,
.kg-search input:focus,
.kg-search input:focus-visible { flex: 1; min-width: 0; min-height: 0; height: 34px; padding: 0; border: 0; background: transparent; color: var(--text); font-size: 12.5px; outline: none; box-shadow: none; }
.kg-stat-pill { display: inline-flex; align-items: center; gap: 8px; height: 38px; padding: 0 14px; border-radius: 999px; font-size: 12px; font-weight: 500; font-variant-numeric: tabular-nums; white-space: nowrap; }
.kg-stat-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--green); flex: none; }
.kg-stat-dot.is-syncing { background: var(--mra-brand); animation: conv-dot-pulse 1.2s ease-in-out infinite; }
.kg-stat-trunc { padding: 1px 7px; border-radius: 999px; background: var(--mra-brand-soft); color: var(--mra-brand); font-size: 10.5px; font-weight: 600; }

.kg-legend { display: flex; flex-wrap: wrap; gap: 6px; pointer-events: none; }
.knowledge-graph button { font-family: inherit; cursor: pointer; }
.knowledge-graph .kg-legend-chip {
  pointer-events: auto; display: inline-flex; align-items: center; gap: 6px; min-height: 28px; height: 28px; padding: 0 10px;
  border-radius: 999px; font-size: 11.5px; font-weight: 500; color: var(--muted); white-space: nowrap;
  transition: transform 140ms var(--ease), border-color 180ms ease, color 180ms ease, background-color 180ms ease;
}
.kg-legend-chip i { width: 7px; height: 7px; border-radius: 50%; background: var(--node-color, var(--primary)); }
.kg-legend-chip span { opacity: .68; font-variant-numeric: tabular-nums; }
.knowledge-graph .kg-legend-chip:hover { color: var(--text); }
.knowledge-graph .kg-legend-chip[aria-pressed="true"] {
  border-color: var(--node-color, var(--primary));
  background: color-mix(in srgb, var(--node-color, var(--primary)) 18%, var(--mra-glass-strong));
  color: var(--text); font-weight: 600;
}

.knowledge-graph .kg-action-pill {
  display: inline-flex; align-items: center; gap: 6px; min-height: 38px; height: 38px; padding: 0 14px;
  border-radius: 999px; font-size: 12.5px; font-weight: 550; white-space: nowrap;
}
.knowledge-graph .kg-action-pill :deep(.ws-icon) { width: 15px; height: 15px; }
.kg-action-pill small { padding: 1px 6px; border-radius: 999px; background: var(--surface2); color: var(--muted); font-size: 10.5px; font-variant-numeric: tabular-nums; }
.knowledge-graph .kg-action-pill[aria-pressed="true"] { border-color: var(--primary); color: var(--primary); }
.knowledge-graph .kg-icon-pill { display: inline-grid; place-items: center; width: 38px; height: 38px; min-height: 38px; padding: 0; border-radius: 50%; }
.knowledge-graph .kg-icon-pill[aria-pressed="true"] { border-color: color-mix(in srgb, var(--primary) 55%, var(--border)); color: var(--primary); }
.knowledge-graph .kg-icon-pill :deep(.ws-icon) { width: 16px; height: 16px; }

.kg-hint-pill { padding: 6px 13px; border-radius: 999px; font-size: 11.5px; color: var(--muted); white-space: nowrap; }
.kg-zoom { display: flex; min-height: 38px; height: 38px; align-items: center; padding: 3px 5px; gap: 2px; border-radius: 999px; }
.knowledge-graph .kg-zoom button { min-width: 32px; min-height: 30px; height: 30px; padding: 0 9px; border: 0; border-radius: 999px; background: transparent; text-align: center; font-size: 12.5px; color: var(--text); }
.knowledge-graph .kg-zoom button:hover:not(:disabled) { background: var(--primary-soft); color: var(--primary); }
.kg-zoom output { min-width: 4ch; text-align: center; color: var(--muted); font-size: 11.5px; font-variant-numeric: tabular-nums; }

/* Type color tokens for legend chips, badges & directory dots */
.kg-type-pipeline { --node-color: #0ea5e9; }
.kg-type-station { --node-color: #06b6d4; }
.kg-type-equipment { --node-color: #8b5cf6; }
.kg-type-project { --node-color: #6366f1; }
.kg-type-standard { --node-color: #10b981; }
.kg-type-clause { --node-color: #14b8a6; }
.kg-type-term { --node-color: #0071e3; }
:root[data-mra-appearance="dark"] .kg-type-pipeline { --node-color: #38bdf8; }
:root[data-mra-appearance="dark"] .kg-type-station { --node-color: #22d3ee; }
:root[data-mra-appearance="dark"] .kg-type-equipment { --node-color: #c4b5fd; }
:root[data-mra-appearance="dark"] .kg-type-project { --node-color: #a5b4fc; }
:root[data-mra-appearance="dark"] .kg-type-standard { --node-color: #34d399; }
:root[data-mra-appearance="dark"] .kg-type-clause { --node-color: #2dd4bf; }
:root[data-mra-appearance="dark"] .kg-type-term { --node-color: #60a5fa; }

/* Floating slide-in right drawer */
.kg-side {
  position: absolute; z-index: 8; top: 68px; right: 16px; bottom: 68px;
  display: flex; flex-direction: column; width: min(340px, calc(100% - 32px));
  border-radius: 20px; border: 1px solid color-mix(in srgb, var(--mra-glass-border, var(--border)) 82%, var(--border));
  background: var(--mra-glass-strong); backdrop-filter: blur(26px) saturate(1.5); -webkit-backdrop-filter: blur(26px) saturate(1.5);
  box-shadow: var(--mra-shadow-dialog); overflow: hidden;
  opacity: 0; transform: translateX(24px) scale(0.985); pointer-events: none;
  transition: opacity 240ms var(--ease), transform 280ms var(--ease);
}
.kg-side.is-open { opacity: 1; transform: translateX(0) scale(1); pointer-events: auto; }
.kg-side-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 14px 16px; border-bottom: 1px solid var(--border); flex: none; }
.kg-side-head strong { font-size: 14px; font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.knowledge-graph .kg-side-close { display: inline-grid; place-items: center; width: 30px; height: 30px; min-height: 30px; padding: 0; border: 0; border-radius: 50%; background: transparent; color: var(--muted); flex: none; }
.knowledge-graph .kg-side-close:hover { background: var(--surface2); color: var(--text); }
.knowledge-graph .kg-side-close :deep(.ws-icon) { width: 15px; height: 15px; }
.kg-side-body { flex: 1; min-height: 0; overflow-y: auto; padding: 14px 16px 18px; display: grid; align-content: start; gap: 14px; }

.kg-detail { display: grid; gap: 10px; }
.kg-detail h3 { margin: 0; font-size: 14.5px; font-weight: 600; line-height: 1.45; }
.kg-detail-badges { display: flex; flex-wrap: wrap; gap: 6px; }
.kg-type-badge { color: var(--node-color, var(--primary)); background: color-mix(in srgb, var(--node-color, var(--primary)) 14%, transparent); }
.kg-label { margin: 4px 0 0; color: var(--muted); font-size: 11.5px; font-weight: 600; }
.kg-note { margin: 0; color: var(--muted); font-size: 12px; }
.kg-side ul { margin: 0; padding: 0; list-style: none; display: grid; gap: 6px; }
.knowledge-graph .kg-side-body button {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px 8px;
  width: 100%; min-height: 36px; padding: 8px 11px; white-space: normal; word-break: normal;
  border: 1px solid var(--border); border-radius: 11px; background: var(--surface); color: var(--text);
  font-size: 12.5px; text-align: left;
}
.knowledge-graph .kg-side-body button:hover:not(:disabled) { border-color: color-mix(in srgb, var(--primary) 42%, var(--border)); background: var(--surface2); }
.knowledge-graph .kg-side-body button[aria-pressed="true"] { border-color: var(--primary); background: var(--primary-soft); color: var(--text); font-weight: 600; }
.kg-side-body button small { color: var(--muted); font-size: 11px; white-space: nowrap; }
.kg-list summary { cursor: pointer; font-size: 12.5px; font-weight: 600; color: var(--muted); user-select: none; margin-bottom: 8px; }
.kg-list li.is-dim { opacity: .32; }
.kg-list-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--node-color, var(--primary)); flex: none; }
.kg-list-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kg-detail-enter-active { transition: opacity 200ms var(--ease), translate 200ms var(--ease); }
.kg-detail-enter-from { opacity: 0; translate: 6px 0; }

/* 3D Wireframe Sphere Loading Skeleton */
.kg-skeleton-stage { display: grid; place-items: center; }
.kg-skeleton-pill {
  position: absolute; z-index: 4; top: 18px; left: 50%; transform: translateX(-50%);
  display: inline-flex; align-items: center; gap: 9px; padding: 8px 16px; border-radius: 999px;
  font-size: 12.5px; color: var(--muted); white-space: nowrap;
}
.kg-spin-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--mra-brand); animation: conv-dot-pulse 1.2s ease-in-out infinite; }
.kg-skeleton-orb {
  position: relative; width: min(360px, 68vw); aspect-ratio: 1; perspective: 900px; transform-style: preserve-3d;
  animation: kg-skel-spin 12s linear infinite;
}
.kg-skel-ring {
  position: absolute; inset: 0; border-radius: 50%;
  border: 1px solid color-mix(in srgb, var(--primary) 28%, transparent);
}
.kg-skel-outer {
  background: radial-gradient(circle at 34% 30%, color-mix(in srgb, var(--primary) 12%, transparent), transparent 68%);
  border-color: color-mix(in srgb, var(--primary) 34%, transparent);
}
.kg-skel-meridian { animation: kg-pulse 2.2s ease-in-out infinite; }
.kg-skel-equator { transform: rotateX(74deg); border-color: color-mix(in srgb, var(--primary) 42%, transparent); }
@keyframes kg-skel-spin { from { transform: rotateY(0deg) rotateZ(8deg); } to { transform: rotateY(360deg) rotateZ(8deg); } }
@keyframes kg-pulse { 0%, 100% { opacity: .28; } 50% { opacity: .82; } }

.kg-center-state { display: grid; place-items: center; flex: 1; padding: 24px; }
.kg-error, .kg-empty { display: grid; justify-items: center; gap: 10px; max-width: 420px; padding: 28px 32px; border-radius: 22px; text-align: center; }
.kg-error :deep(.ws-icon), .kg-empty :deep(.ws-icon) { width: 28px; height: 28px; color: var(--mra-brand); }
.kg-error :deep(.ws-icon) { color: var(--red); }
.kg-error p, .kg-empty p { margin: 0; color: var(--muted); font-size: 13px; line-height: 1.6; }

@media (max-width: 720px) {
  .kg-hud-tl { right: 16px; top: 12px; left: 12px; }
  .kg-hud-tr { top: auto; bottom: 64px; right: 12px; }
  .kg-hud-br { right: 12px; bottom: 12px; }
  .kg-hud-bl { display: none; }
  .kg-side { top: auto; left: 12px; right: 12px; bottom: 12px; width: auto; max-height: 62%; }
}
@media (prefers-reduced-motion: reduce) {
  .kg-side, .kg-detail-enter-active { transition: none; }
  .kg-skeleton-orb, .kg-skel-meridian, .kg-spin-dot, .kg-stat-dot.is-syncing { animation: none; }
}
</style>
