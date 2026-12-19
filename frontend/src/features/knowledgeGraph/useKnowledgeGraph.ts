import { ref, shallowRef } from 'vue'
import { isPersonalGraph } from './workspaceGraph.ts'
import type { PersonalGraph } from './workspaceGraph.ts'
import { seedPoint } from './forceLayout.ts'
import type { LayoutBox, LayoutPoint } from './forceLayout.ts'

export type GraphReadState = 'idle' | 'loading' | 'ready' | 'unavailable' | 'malformed' | 'network' | 'failed' | 'expired'
export type GraphCacheOptions = { ownerId?: () => number; enableCache?: boolean }

type CachedGraphEntry = {
  ownerId: number
  graph: PersonalGraph
  points: Array<[number, LayoutPoint]>
  savedAt: number
}

const MEMORY_CACHE = new Map<number, CachedGraphEntry>()
const CACHE_PREFIX = 'mcp-rag:knowledge-graph:v1:'
const CACHE_TTL_MS = 10 * 60_000
let prefetchOwner: number | null = null
let prefetchPromise: Promise<void> | null = null

function readStorageCache(ownerId: number): CachedGraphEntry | null {
  try {
    const raw = globalThis.sessionStorage?.getItem(`${CACHE_PREFIX}${ownerId}`)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<CachedGraphEntry>
    if (!parsed || parsed.ownerId !== ownerId || typeof parsed.savedAt !== 'number'
      || Date.now() - parsed.savedAt > CACHE_TTL_MS || !isPersonalGraph(parsed.graph)) return null
    const points = Array.isArray(parsed.points) ? parsed.points.filter((row): row is [number, LayoutPoint] =>
      Array.isArray(row) && row.length === 2 && typeof row[0] === 'number' && !!row[1]
      && typeof row[1].x === 'number' && typeof row[1].y === 'number') : []
    return { ownerId, graph: parsed.graph, points, savedAt: parsed.savedAt }
  } catch {
    return null
  }
}

function writeCache(ownerId: number, graph: PersonalGraph, points: Map<number, LayoutPoint>) {
  const serializedPoints: Array<[number, LayoutPoint]> = [...points.entries()].map(([id, p]) => [
    id, { x: Math.round(p.x * 10) / 10, y: Math.round(p.y * 10) / 10, vx: 0, vy: 0, pinned: false },
  ])
  const entry: CachedGraphEntry = { ownerId, graph, points: serializedPoints, savedAt: Date.now() }
  MEMORY_CACHE.set(ownerId, entry)
  try {
    globalThis.sessionStorage?.setItem(`${CACHE_PREFIX}${ownerId}`, JSON.stringify(entry))
  } catch { /* ignore quota issues */ }
}

export function clearKnowledgeGraphCache(ownerId?: number) {
  if (typeof ownerId === 'number') {
    MEMORY_CACHE.delete(ownerId)
    try { globalThis.sessionStorage?.removeItem(`${CACHE_PREFIX}${ownerId}`) } catch { /* ignore */ }
    return
  }
  MEMORY_CACHE.clear()
  try {
    const storage = globalThis.sessionStorage
    if (!storage) return
    const keys: string[] = []
    for (let i = 0; i < storage.length; i++) {
      const k = storage.key(i)
      if (k?.startsWith(CACHE_PREFIX)) keys.push(k)
    }
    for (const k of keys) storage.removeItem(k)
  } catch { /* ignore */ }
}

export function readKnowledgeGraphCache(ownerId: number): CachedGraphEntry | null {
  if (!Number.isSafeInteger(ownerId) || ownerId <= 0) return null
  const mem = MEMORY_CACHE.get(ownerId)
  if (mem && Date.now() - mem.savedAt <= CACHE_TTL_MS) return mem
  const stored = readStorageCache(ownerId)
  if (stored) MEMORY_CACHE.set(ownerId, stored)
  return stored
}

export function prefetchKnowledgeGraph(ownerId: number) {
  if (!Number.isSafeInteger(ownerId) || ownerId <= 0) return
  if (readKnowledgeGraphCache(ownerId)) return
  if (prefetchOwner === ownerId && prefetchPromise) return
  prefetchOwner = ownerId
  prefetchPromise = (async () => {
    try {
      const response = await fetch('/api/knowledge-graph/', { credentials: 'same-origin', cache: 'no-store' })
      if (prefetchOwner !== ownerId) return
      if (response.status === 401) { clearKnowledgeGraphCache(ownerId); return }
      if (!response.ok) return
      const body: unknown = await response.json()
      if (prefetchOwner !== ownerId || !isPersonalGraph(body)) return
      writeCache(ownerId, body, new Map())
    } catch { /* silent background prefetch */ } finally {
      if (prefetchOwner === ownerId) { prefetchPromise = null; prefetchOwner = null }
    }
  })()
}

// The user's own graph: every file they can see, minus files they excluded or
// removed. Refetches keep positions of nodes that stay, so the picture moves
// instead of jumping; new nodes start next to a neighbour and fade in.
export function useKnowledgeGraph(box: LayoutBox, options: GraphCacheOptions = {}) {
  const graph = shallowRef<PersonalGraph | null>(null)
  const state = ref<GraphReadState>('idle')
  const revalidating = ref(false)
  const points = new Map<number, LayoutPoint>()
  const entering = ref<Set<number>>(new Set())
  let epoch = 0
  let controller: AbortController | null = null

  function ownerIdValue() {
    if (!options.enableCache || !options.ownerId) return 0
    const id = options.ownerId()
    return Number.isSafeInteger(id) && id > 0 ? id : 0
  }

  function persistPoints() {
    const owner = ownerIdValue()
    if (owner && graph.value) writeCache(owner, graph.value, points)
  }

  function hydrateFromCache(): boolean {
    const owner = ownerIdValue()
    if (!owner) return false
    const cached = readKnowledgeGraphCache(owner)
    if (!cached) return false
    points.clear()
    for (const [id, pt] of cached.points) points.set(id, { ...pt, vx: 0, vy: 0, pinned: false })
    merge(cached.graph, true)
    state.value = 'ready'
    return true
  }

  function reset(clearCache = false) {
    const owner = ownerIdValue()
    epoch++; controller?.abort(); controller = null
    graph.value = null; state.value = 'idle'; revalidating.value = false
    points.clear(); entering.value = new Set()
    if (clearCache) clearKnowledgeGraphCache(owner || undefined)
  }

  function merge(next: PersonalGraph, skipEntering = false) {
    const neighbours = new Map<number, number[]>()
    for (const edge of next.edges) {
      neighbours.set(edge.subject_id, [...(neighbours.get(edge.subject_id) || []), edge.object_id])
      neighbours.set(edge.object_id, [...(neighbours.get(edge.object_id) || []), edge.subject_id])
    }
    const keep = new Set(next.nodes.map(node => node.id))
    for (const id of [...points.keys()]) if (!keep.has(id)) points.delete(id)
    const fresh = new Set<number>()
    for (const node of next.nodes) {
      if (points.has(node.id)) continue
      const near = (neighbours.get(node.id) || []).map(id => points.get(id)).find(Boolean)
      points.set(node.id, seedPoint(node.id, box, near))
      if (!skipEntering) fresh.add(node.id)
    }
    entering.value = fresh
    graph.value = next
  }

  // Returns true when the facts changed (the caller restarts the animation).
  async function refresh(): Promise<boolean> {
    const request = ++epoch
    const owner = ownerIdValue()
    controller?.abort(); controller = new AbortController()
    if (!graph.value) state.value = 'loading'
    else revalidating.value = true
    let response: Response
    try {
      response = await fetch('/api/knowledge-graph/', { credentials: 'same-origin', cache: 'no-store', signal: controller.signal })
    } catch {
      if (request === epoch) {
        revalidating.value = false
        if (!graph.value) state.value = 'network'
      }
      return false
    }
    if (request !== epoch) return false
    if (response.status === 401) {
      revalidating.value = false
      if (owner) clearKnowledgeGraphCache(owner)
      state.value = 'expired'
      return false
    }
    if (!response.ok) {
      revalidating.value = false
      if (!graph.value) state.value = [403, 404].includes(response.status) ? 'unavailable' : 'failed'
      return false
    }
    let body: unknown
    try { body = await response.json() } catch { body = null }
    if (request !== epoch) return false
    revalidating.value = false
    if (!isPersonalGraph(body)) {
      if (!graph.value) state.value = 'malformed'
      return false
    }
    state.value = 'ready'
    if (graph.value?.fingerprint === body.fingerprint) {
      if (owner) writeCache(owner, body, points)
      return false
    }
    merge(body)
    if (owner) writeCache(owner, body, points)
    return true
  }

  return { graph, state, revalidating, points, entering, refresh, hydrateFromCache, persistPoints, reset }
}
