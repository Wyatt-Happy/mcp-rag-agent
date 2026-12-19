export type GraphEvidence = { version_id: number; document_id: number; locator: Record<string, unknown> }
export type GraphAlias = { id: number; name: string; evidence: GraphEvidence }
export type GraphNode = { id: number; type: string; name: string; aliases: GraphAlias[] }
export type GraphEdge = { id: number; subject_id: number; predicate: keyof typeof graphRelationLabels; object_id: number; evidence: GraphEvidence }
export type PersonalGraph = { nodes: GraphNode[]; edges: GraphEdge[]; truncated: boolean; fingerprint: string }
export const graphRelationLabels = {
  belongs_to: '属于', references: '引用', applies_to: '适用', supersedes: '替代',
  connects: '连接', describes: '描述', same_as: '同一实体',
} as const

const entityTypes = new Set(['project', 'pipeline', 'station', 'equipment', 'term', 'standard', 'clause'])
function record(value: unknown): value is Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const prototype = Object.getPrototypeOf(value)
  return prototype === Object.prototype || prototype === null
}
function exact(value: unknown, keys: string[]): value is Record<string, unknown> {
  return record(value) && Object.keys(value).length === keys.length
    && keys.every(key => Object.prototype.hasOwnProperty.call(value, key))
}
function positive(value: unknown): value is number { return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 }
function text(value: unknown, maximum = 255): value is string {
  return typeof value === 'string' && !!value.trim() && !value.includes('\0') && Array.from(value).length <= maximum
}
function box(value: unknown): value is number[] {
  return Array.isArray(value) && value.length === 4 && value.every(item => typeof item === 'number'
    && Number.isFinite(item) && item >= 0 && item <= 1) && value[0] < value[2] && value[1] < value[3]
}
function digest(value: unknown): value is string { return typeof value === 'string' && /^[a-f0-9]{64}$/.test(value) }
function binding(value: unknown): boolean {
  return value === null || exact(value, ['artifact_id', 'generation', 'source_sha256', 'knowledge_base_id'])
    && positive(value.artifact_id) && positive(value.generation) && digest(value.source_sha256) && positive(value.knowledge_base_id)
}
function boundedJson(value: unknown, depth: number, budget: { remaining: number }): boolean {
  if (--budget.remaining < 0 || depth > 8) return false
  if (value === null || typeof value === 'boolean') return true
  if (typeof value === 'number') return Number.isFinite(value)
  if (typeof value === 'string') return value.length <= 8192 && !value.includes('\0')
  if (Array.isArray(value)) return value.length <= 512 && value.every(item => boundedJson(item, depth + 1, budget))
  if (!record(value) || Object.keys(value).length > 64) return false
  return Object.entries(value).every(([key, item]) => key.length > 0 && key.length <= 128
    && !['__proto__', 'prototype', 'constructor'].includes(key) && !key.includes('\0') && boundedJson(item, depth + 1, budget))
}
function locator(value: unknown): value is Record<string, unknown> {
  if (!record(value) || !Object.keys(value).length || !boundedJson(value, 0, { remaining: 4096 })) return false
  if (JSON.stringify(value).length > 65536) return false
  for (const key of ['page', 'paragraph', 'table', 'row', 'row_start', 'row_end', 'column_start', 'column_end', 'parse_artifact_id', 'artifact_id', 'generation', 'knowledge_base_id']) {
    if (key in value && !positive(value[key])) return false
  }
  for (const key of ['section', 'sheet']) if (key in value && !text(value[key], 8192)) return false
  if ('cell' in value && !positive(value.cell) && !text(value.cell, 255)) return false
  if ('chunk_id' in value && (!text(value.chunk_id, 128) || !/^evidence:[1-9][0-9]{0,17}$/.test(value.chunk_id))) return false
  if ('bbox' in value && !box(value.bbox)) return false
  if ('preview_binding' in value && !binding(value.preview_binding)) return false
  for (const key of ['source_sha256', 'snapshot_sha256', 'evidence_sha256']) if (key in value && !digest(value[key])) return false
  if ('source_spans' in value && (!Array.isArray(value.source_spans) || !value.source_spans.every(span => record(span)
      && (!('page' in span) || positive(span.page)) && (!('bbox' in span) || box(span.bbox))))) return false
  return true
}
function evidence(value: unknown): value is GraphEvidence {
  return exact(value, ['version_id', 'document_id', 'locator']) && positive(value.version_id)
    && positive(value.document_id) && locator(value.locator)
}
export function locatorLabel(locator: Record<string, unknown>) {
  const labels: string[] = []
  if (typeof locator.page === 'number') labels.push(`第 ${locator.page} 页`)
  if (typeof locator.section === 'string') labels.push(`章节 ${locator.section}`)
  if (typeof locator.sheet === 'string') labels.push(`工作表 ${locator.sheet}`)
  if (typeof locator.cell === 'string' || typeof locator.cell === 'number') labels.push(`单元格 ${locator.cell}`)
  if (typeof locator.paragraph === 'number') labels.push(`段落 ${locator.paragraph}`)
  if (typeof locator.table === 'number') labels.push(`表格 ${locator.table}`)
  if (typeof locator.row_start === 'number') labels.push(`行 ${locator.row_start}${typeof locator.row_end === 'number' ? `–${locator.row_end}` : ''}`)
  else if (typeof locator.row === 'number') labels.push(`行 ${locator.row}`)
  return labels.join(' · ') || '来源中的原始定位'
}

export function canPreview(evidence: GraphEvidence) {
  const locator = evidence.locator
  if ('preview_binding' in locator && locator.preview_binding === null) return false
  const bound = locator.preview_binding && typeof locator.preview_binding === 'object'
    ? locator.preview_binding as Record<string, unknown> : locator
  const hasBinding = ['artifact_id', 'generation', 'source_sha256', 'knowledge_base_id'].some(key => key in bound)
  return locator.page === undefined && !hasBinding || Number.isSafeInteger(bound.artifact_id) && Number(bound.artifact_id) > 0
    && Number.isSafeInteger(bound.generation) && Number(bound.generation) > 0
    && Number.isSafeInteger(bound.knowledge_base_id) && Number(bound.knowledge_base_id) > 0
    && typeof bound.source_sha256 === 'string' && /^[a-f0-9]{64}$/.test(bound.source_sha256)
}

export function isPersonalGraph(value: unknown): value is PersonalGraph {
  if (!exact(value, ['nodes', 'edges', 'truncated', 'fingerprint']) || typeof value.truncated !== 'boolean'
      || !digest(value.fingerprint) || !Array.isArray(value.nodes) || value.nodes.length > 100
      || !Array.isArray(value.edges) || value.edges.length > 200) return false
  const nodes = new Set<number>(), aliases = new Set<number>(), edges = new Set<number>()
  for (const node of value.nodes) {
    if (!exact(node, ['id', 'type', 'name', 'aliases']) || !positive(node.id) || nodes.has(node.id)
        || typeof node.type !== 'string' || !entityTypes.has(node.type) || !text(node.name)
        || !Array.isArray(node.aliases) || !node.aliases.length) return false
    nodes.add(node.id)
    for (const alias of node.aliases) {
      if (!exact(alias, ['id', 'name', 'evidence']) || !positive(alias.id) || aliases.has(alias.id)
          || !text(alias.name) || !evidence(alias.evidence)) return false
      aliases.add(alias.id)
      if (aliases.size > 200) return false
    }
  }
  for (const edge of value.edges) {
    if (!exact(edge, ['id', 'subject_id', 'predicate', 'object_id', 'evidence']) || !positive(edge.id) || edges.has(edge.id)
        || !nodes.has(edge.subject_id as number) || !nodes.has(edge.object_id as number) || typeof edge.predicate !== 'string'
        || !Object.prototype.hasOwnProperty.call(graphRelationLabels, edge.predicate) || !evidence(edge.evidence)) return false
    edges.add(edge.id)
  }
  return true
}
