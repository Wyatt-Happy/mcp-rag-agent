<script setup lang="ts">
import { h, ref, watch } from 'vue'
import AnswerContent from './AnswerContent.vue'

const props = withDefaults(defineProps<{ text: string; citations: unknown[]; historical?: boolean; contextKey?: string | number; revealPieces?: { id: number; start: number; end: number; delay: number }[] }>(), { historical: true })
const emit = defineEmits<{ citation: [citation: Readonly<Record<string, unknown>>] }>()
type Citation = Readonly<Record<string, unknown>>
type Binding = { citation: Citation; identity: string; available: boolean; webUrl: string | null }
type Piece = { text: string; number?: number; binding?: Binding; epoch: number }
let epoch = 0
let bindings = new Map<number, Binding>()
const identities = new Map<number, string>()
const conflicts = new Set<number>()
const bindingRevision = ref(0)
const positive = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value > 0
const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value)
const digest = (value: unknown) => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)

function immutable(value: unknown): unknown {
  if (Array.isArray(value)) return Object.freeze(value.map(immutable))
  if (record(value)) return Object.freeze(Object.fromEntries(Object.keys(value).sort().map(key => [key, immutable(value[key])])))
  if (value === null || ['string', 'boolean'].includes(typeof value) || typeof value === 'number' && Number.isFinite(value)) return value
  throw new Error('Invalid citation snapshot')
}
function safeWeb(value: Record<string, unknown>) {
  if (value.kind !== 'web' || typeof value.title !== 'string' || typeof value.url !== 'string') return null
  try {
    const url = new URL(value.url)
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null
  } catch { return null }
}
function fileBound(value: Record<string, unknown>) {
  if (value.kind === 'web' || !positive(value.version_id) || !record(value.locator)) return false
  const locator = value.locator
  if (locator.page !== undefined && !positive(locator.page)) return false
  // Office evidence has a frozen version/chunk, without a PDF raster binding.
  if (!('preview_binding' in locator) && locator.page === undefined && locator.artifact_id === undefined) {
    return typeof value.source_chunk_id === 'string' && value.source_chunk_id.length > 0 && value.source_chunk_id.length <= 160
  }
  const binding = locator.preview_binding ?? locator
  return record(binding) && positive(binding.artifact_id) && positive(binding.generation)
    && positive(binding.knowledge_base_id) && digest(binding.source_sha256)
}
function synchronize() {
  const next = new Map<number, Binding>()
  for (const value of props.citations) {
    if (!record(value) || !positive(value.number)) continue
    try {
      const citation = immutable(value) as Citation
      const { source_available: _availability, ...identityFields } = citation
      const identity = JSON.stringify(identityFields)
      const old = bindings.get(value.number), duplicate = next.get(value.number)
      if (identities.has(value.number) && identities.get(value.number) !== identity) conflicts.add(value.number)
      identities.set(value.number, identity)
      const webUrl = safeWeb(citation)
      const available = value.source_available !== false && (webUrl !== null
        || fileBound(citation) && (!props.historical || value.source_available === true))
      // Contradictory duplicate availability must never turn an unavailable source clickable.
      next.set(value.number, { citation: old?.identity === identity && old.citation.source_available === citation.source_available ? old.citation : citation,
        identity, available: available && (!duplicate || duplicate.available), webUrl })
    } catch { conflicts.add(value.number) }
  }
  bindings = next
  bindingRevision.value++
}
let scopeKey = props.contextKey
watch(() => [props.contextKey, props.citations, props.historical], () => {
  if (scopeKey !== props.contextKey) {
    epoch++; scopeKey = props.contextKey; bindings = new Map(); conflicts.clear(); identities.clear()
  }
  synchronize()
}, { immediate: true, deep: true })
function citationNode(marker: string, number: number) {
  bindingRevision.value; props.contextKey
  const binding = bindings.get(number)
  const piece: Piece = { text: marker, number, epoch,
    binding: !conflicts.has(number) && binding?.available ? binding : undefined }
  if (piece.binding?.webUrl) return h('a', { class: 'inline-citation', href: piece.binding.webUrl,
    target: '_blank', rel: 'noopener noreferrer nofollow', 'aria-label': `网络来源 ${number}`,
    onClick: (event: MouseEvent) => openWeb(piece, event) }, marker)
  if (piece.binding) return h('button', { type: 'button', class: 'inline-citation',
    'aria-label': `查看来源 ${number}`, onClick: () => open(piece) }, marker)
  return marker
}
function open(piece: Piece) {
  const current = piece.number === undefined ? undefined : bindings.get(piece.number)
  if (scopeKey !== props.contextKey || piece.epoch !== epoch || !piece.binding || conflicts.has(piece.number!) || !current?.available
      || current.identity !== piece.binding.identity || current.webUrl) return
  emit('citation', current.citation)
}
function openWeb(piece: Piece, event: MouseEvent) {
  const current = piece.number === undefined ? undefined : bindings.get(piece.number)
  if (scopeKey !== props.contextKey || piece.epoch !== epoch || !piece.binding || conflicts.has(piece.number!) || !current?.available
      || current.identity !== piece.binding.identity || current.webUrl !== piece.binding.webUrl) event.preventDefault()
}
</script>

<template>
  <div class="inline-cited-answer"><AnswerContent :key="contextKey ?? ''" :text="text" :reveal-pieces="historical ? [] : revealPieces" :citation-node="citationNode" /></div>
</template>

<style scoped>
.inline-cited-answer { overflow-wrap: anywhere; }
.inline-cited-answer p { margin: 0 0 .75em; white-space: pre-wrap; line-height: inherit; }
.inline-cited-answer p:last-child { margin-bottom: 0; }
:deep(.inline-citation) { display: inline-flex; align-items: center; justify-content: center; min-height: 0; padding: 0 5px; margin: 0 2px; border: 0; border-radius: 5px; background: color-mix(in srgb, var(--role-doc, #2563eb) 11%, transparent); color: var(--role-doc, #2563eb); font-family: inherit; font-size: .78em; font-weight: 600; line-height: 1.55; vertical-align: 1px; cursor: pointer; text-decoration: none; transition: background-color 140ms ease, color 140ms ease, transform 120ms ease; }
:deep(.inline-citation:hover) { background: var(--role-doc, #2563eb); color: #fff; text-decoration: none; }
:deep(.inline-citation:active) { transform: scale(.94); }
:deep(.inline-citation:focus-visible) { outline: 2px solid currentColor; outline-offset: 2px; }
:root[data-mra-appearance="dark"] :deep(.inline-citation) { background: rgb(96 165 250 / 16%); color: #60a5fa; }
:root[data-mra-appearance="dark"] :deep(.inline-citation:hover) { background: #3b82f6; color: #fff; }
@media (forced-colors: active) {
  :deep(.inline-citation) { border: 1px solid LinkText; color: LinkText; }
}
</style>
