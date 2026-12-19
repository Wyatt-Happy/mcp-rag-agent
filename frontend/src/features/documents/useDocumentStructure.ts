import { ref } from 'vue'

export type StructureSection = { title: string; anchor_chunk_id: number; depth: number }
export type StructureChunk = { chunk_id: string; label: string; content_kind: string; has_children: boolean }
export type DocumentStructureSource = Readonly<{ versionId: number; libraryId: number;
  artifactId: number; generation: number; sourceHash: string }>
export type DocumentStructure = {
  version_id: number; knowledge_base_id: number; version_sha256: string
  artifact: { id: number; generation: number }; path: string[]; node_chunk_id: number | null
  depth: number; parent_chunk_id: string | null; sections: StructureSection[]; chunks: StructureChunk[]
  sections_offset: number; chunks_offset: number; sections_has_next: boolean; chunks_has_next: boolean
  depth_limit_reached: boolean
}
type StructureBranch = { nodeId: number | null; depth: number; parentId: number | null
  path: string[]; sectionsOffset: number; chunksOffset: number; label: string }

export function useDocumentStructure() {
  const data = ref<DocumentStructure | null>(null)
  const loading = ref(false)
  const error = ref('')
  const visible = ref(false)
  const unavailable = ref(false)
  const unavailableSource = ref<DocumentStructureSource | null>(null)
  const trail = ref<StructureBranch[]>([])
  let context: DocumentStructureSource | null = null
  let branch = rootBranch()
  let sequence = 0
  let controller: AbortController | null = null

  function rootBranch(): StructureBranch {
    return { nodeId: null, depth: 0, parentId: null, path: [], sectionsOffset: 0, chunksOffset: 0, label: '全部结构' }
  }
  function positive(value: unknown): value is number { return Number.isSafeInteger(value) && Number(value) > 0 }
  function referenceId(value: string) {
    return /^evidence:[1-9][0-9]*$/.test(value) && positive(Number(value.slice(9))) ? Number(value.slice(9)) : null
  }
  function clearRequest() {
    sequence += 1; controller?.abort(); controller = null
    data.value = null; loading.value = false; unavailable.value = false; unavailableSource.value = null; trail.value = []
  }
  function close() {
    clearRequest(); context = null; branch = rootBranch(); visible.value = false; error.value = ''
  }
  function cancel() {
    clearRequest(); branch = rootBranch(); error.value = '已取消结构加载'
  }
  async function load() {
    if (context === null) return
    const requestId = ++sequence
    controller?.abort(); controller = new AbortController()
    const selected = Object.freeze({ ...context }); const selectedBranch = { ...branch }
    data.value = null; error.value = ''; unavailable.value = false; unavailableSource.value = null; loading.value = true
    const params = new URLSearchParams({ knowledge_base_id: String(selected.libraryId),
      artifact_id: String(selected.artifactId), sections_offset: String(selectedBranch.sectionsOffset),
      chunks_offset: String(selectedBranch.chunksOffset), limit: '20' })
    if (selectedBranch.nodeId !== null) {
      params.set('node_chunk_id', String(selectedBranch.nodeId)); params.set('depth', String(selectedBranch.depth))
    }
    if (selectedBranch.parentId !== null) params.set('parent_chunk_id', String(selectedBranch.parentId))
    try {
      const response = await fetch(`/api/documents/versions/${selected.versionId}/structure/?${params}`,
        { credentials: 'same-origin', signal: controller.signal })
      if (!response.ok) throw new Error('文档结构不可用或访问权限已撤销')
      const payload: DocumentStructure = await response.json()
      if (requestId !== sequence) return
      if (payload.version_id !== selected.versionId || payload.knowledge_base_id !== selected.libraryId
          || payload.version_sha256 !== selected.sourceHash || payload.artifact?.id !== selected.artifactId
          || payload.artifact?.generation !== selected.generation) throw new Error('原文或解析代次已变化，请重新打开文件')
      if (!Array.isArray(payload.path) || payload.path.length > 32
          || payload.path.some(label => typeof label !== 'string' || !label.trim() || label.length > 512)
          || JSON.stringify(payload.path) !== JSON.stringify(selectedBranch.path)
          || payload.depth !== selectedBranch.path.length || payload.node_chunk_id !== selectedBranch.nodeId
          || payload.parent_chunk_id !== (selectedBranch.parentId === null ? null : `evidence:${selectedBranch.parentId}`)
          || payload.sections_offset !== selectedBranch.sectionsOffset || payload.chunks_offset !== selectedBranch.chunksOffset
          || !Array.isArray(payload.sections) || payload.sections.length > 20
          || !Array.isArray(payload.chunks) || payload.chunks.length > 20
          || payload.sections.some(item => !positive(item.anchor_chunk_id)
            || item.depth !== payload.depth + 1 || item.depth > 32 || typeof item.title !== 'string'
            || !item.title.trim() || item.title.length > 512)
          || payload.chunks.some(item => typeof item.chunk_id !== 'string' || referenceId(item.chunk_id) === null
            || typeof item.label !== 'string' || item.label.length > 512
            || typeof item.content_kind !== 'string' || item.content_kind.length > 32 || typeof item.has_children !== 'boolean')
          || typeof payload.sections_has_next !== 'boolean' || typeof payload.chunks_has_next !== 'boolean'
          || selectedBranch.parentId !== null && payload.sections.length !== 0) {
        throw new Error('结构范围与当前文件不一致，请重新打开文件')
      }
      data.value = payload
    } catch (failure) {
      if (requestId === sequence) {
        data.value = null; trail.value = []; branch = rootBranch(); unavailable.value = true
        error.value = failure instanceof Error ? failure.message : '文档结构加载失败'
        unavailableSource.value = selected
      }
    } finally {
      if (requestId === sequence) loading.value = false
    }
  }
  async function open(versionId: number, libraryId: number, artifactId: number, generation: number, sourceHash: string) {
    close(); visible.value = true
    if (![versionId, libraryId, artifactId, generation].every(positive) || !/^[a-f0-9]{64}$/.test(sourceHash)) {
      error.value = '尚未选择有效原文版本和解析结果'; return
    }
    context = { versionId, libraryId, artifactId, generation, sourceHash }; await load()
  }
  async function enterSection(section: StructureSection) {
    if (loading.value || !data.value || trail.value.length >= 32
        || !data.value.sections.some(item => item.anchor_chunk_id === section.anchor_chunk_id
          && item.depth === section.depth && item.title === section.title)) return
    trail.value.push({ ...branch })
    branch = { ...rootBranch(), nodeId: section.anchor_chunk_id, depth: section.depth,
      path: [...data.value.path, section.title], label: section.title }
    await load()
  }
  async function enterParent(chunk: StructureChunk) {
    const parentId = referenceId(chunk.chunk_id)
    if (loading.value || !data.value || parentId === null || trail.value.length >= 32
        || !data.value.chunks.some(item => item.chunk_id === chunk.chunk_id && item.has_children && item.content_kind === 'parent')) return
    trail.value.push({ ...branch })
    branch = { ...rootBranch(), parentId, path: [...data.value.path], label: chunk.label }
    await load()
  }
  async function back() {
    if (loading.value || !trail.value.length) return
    branch = trail.value.pop()!; await load()
  }
  async function changePage(group: 'sections' | 'chunks', direction: number) {
    if (loading.value || !data.value || ![-1, 1].includes(direction)) return
    const offset = group === 'sections' ? branch.sectionsOffset : branch.chunksOffset
    const hasNext = group === 'sections' ? data.value.sections_has_next : data.value.chunks_has_next
    if (direction === -1 && offset === 0 || direction === 1 && (!hasNext || offset >= 1_000_000)) return
    if (group === 'sections') branch.sectionsOffset += direction * 20
    else branch.chunksOffset += direction * 20
    await load()
  }
  async function refresh() { if (!loading.value && context !== null) await load() }

  return { data, loading, error, visible, unavailable, unavailableSource, trail, open, close, cancel,
    enterSection, enterParent, back, changePage, refresh }
}
