import { ref } from 'vue'

export type EvidenceChunk = {
  chunk_id: string; version_id: number; text: string; locator: Record<string, unknown>
  source_spans: Record<string, unknown>[]; section_path: string[]; content_kind: string
  table_data: Record<string, unknown>; context_header: string; is_current: boolean; ordinal: number
  parent_chunk_id: string | null; has_children: boolean
  projection: { generation_id: number; generation: number; context_text: string; search_text: string
    context_source_ids: string[]; model_context_status: string } | null
}
export type DocumentContent = {
  version: {
    id: number; document_id: number; knowledge_base_id: number; name: string; version: number
    status: string; size: number; sha256: string; created_at: string; standard_number: string
    equipment_tag: string; discipline: string; effective_from: string | null; effective_to: string | null
  }
  artifact: { id: number; generation: number; parser_version: string; quality_status: string
    quality_flags: unknown[]; task_status: string } | null
  results: EvidenceChunk[]; content_available: boolean; offset: number; limit: number; has_next: boolean
  focus_chunk_id: string | null; parent_chunk_id: string | null
}

export type ParseHistoryItem = NonNullable<DocumentContent['artifact']> & {
  created_at: string; reviewed_at: string | null; published: boolean
}

export function useDocumentContent() {
  const data = ref<DocumentContent | null>(null)
  const loading = ref(false)
  const error = ref('')
  const offset = ref(0)
  const hasNext = ref(false)
  const history = ref<ParseHistoryItem[]>([])
  const historyVisible = ref(false)
  const historyLoading = ref(false)
  const historyOffset = ref(0)
  const historyHasNext = ref(false)
  let historySequence = 0
  let historyController: AbortController | null = null
  let selectedVersion = 0
  let selectedLibrary = 0
  let artifactId: number | null = null
  let parentId: number | null = null
  let requestSequence = 0
  let controller: AbortController | null = null

  function clearHistory() {
    historySequence += 1; historyController?.abort(); historyController = null
    history.value = []; historyVisible.value = false; historyLoading.value = false
    historyOffset.value = 0; historyHasNext.value = false
  }

  function close() {
    clearHistory()
    requestSequence += 1
    controller?.abort(); controller = null
    data.value = null; error.value = ''; loading.value = false
    offset.value = 0; hasNext.value = false
    selectedVersion = 0; selectedLibrary = 0; artifactId = null; parentId = null
  }

  async function loadPage(focusId?: number) {
    const requestId = ++requestSequence
    controller?.abort(); controller = new AbortController()
    const versionId = selectedVersion
    const libraryId = selectedLibrary
    data.value = null; hasNext.value = false; error.value = ''; loading.value = true
    const params = new URLSearchParams({ knowledge_base_id: String(libraryId),
      offset: String(offset.value), limit: '20' })
    if (artifactId !== null) params.set('artifact_id', String(artifactId))
    if (parentId !== null) params.set('parent_chunk_id', String(parentId))
    if (focusId !== undefined) params.set('focus_chunk_id', String(focusId))
    try {
      const response = await fetch(`/api/documents/versions/${versionId}/content/?${params}`,
        { credentials: 'same-origin', signal: controller.signal })
      if (!response.ok) throw new Error('文件内容不可用或访问权限已撤销')
      const payload = await response.json()
      if (requestId !== requestSequence) return
      if (payload.version?.id !== versionId || payload.version?.knowledge_base_id !== libraryId
          || !Array.isArray(payload.results)) throw new Error('文件内容与当前工作区不一致')
      if (artifactId !== null && payload.artifact?.id !== artifactId) throw new Error('解析代次已变化，请重新打开文件')
      if (parentId !== null && payload.parent_chunk_id !== `evidence:${parentId}`) throw new Error('子块范围与当前父块不一致')
      if (focusId !== undefined && (payload.focus_chunk_id !== `evidence:${focusId}`
          || !payload.results.some((chunk: EvidenceChunk) => chunk.chunk_id === payload.focus_chunk_id)
          || !Number.isSafeInteger(payload.offset) || payload.offset < 0 || payload.offset > 1_000_000)) {
        throw new Error('目标证据不可用，请重新核对解析代次')
      }
      data.value = payload
      if (Number.isSafeInteger(payload.offset)) offset.value = payload.offset
      artifactId = payload.artifact?.id ?? null
      hasNext.value = payload.has_next === true
    } catch (failure) {
      if (requestId === requestSequence) {
        clearHistory()
        data.value = null; hasNext.value = false
        error.value = failure instanceof Error ? failure.message : '文件内容加载失败'
      }
    } finally {
      if (requestId === requestSequence) loading.value = false
    }
  }

  async function open(versionId: number, libraryId: number, requestedArtifactId?: number) {
    close()
    if (!Number.isSafeInteger(versionId) || versionId < 1
        || !Number.isSafeInteger(libraryId) || libraryId < 1
        || requestedArtifactId !== undefined && (!Number.isSafeInteger(requestedArtifactId) || requestedArtifactId < 1)) {
      error.value = '尚未选择有效文件版本和知识库'; return
    }
    selectedVersion = versionId; selectedLibrary = libraryId
    artifactId = requestedArtifactId ?? null
    await loadPage()
  }

  async function changePage(direction: number) {
    if (loading.value || ![-1, 1].includes(direction) || !selectedVersion || !artifactId
        || (direction === -1 && offset.value === 0)
        || (direction === 1 && (!hasNext.value || offset.value >= 1_000_000))) return
    offset.value += direction * 20
    await loadPage()
  }

  async function refresh() {
    if (!loading.value && selectedVersion) await loadPage()
  }

  async function loadHistory(nextOffset = 0) {
    if (loading.value || historyLoading.value || !selectedVersion || !selectedLibrary
        || !Number.isSafeInteger(nextOffset) || nextOffset < 0 || nextOffset > 1_000_000) return
    const sequence = ++historySequence
    historyController?.abort(); historyController = new AbortController()
    const versionId = selectedVersion; const libraryId = selectedLibrary
    history.value = []; historyVisible.value = true; historyLoading.value = true
    historyHasNext.value = false; error.value = ''
    const params = new URLSearchParams({ knowledge_base_id: String(libraryId), offset: String(nextOffset), limit: '10' })
    try {
      const response = await fetch(`/api/documents/versions/${versionId}/parses/?${params}`,
        { credentials: 'same-origin', signal: historyController.signal })
      if (!response.ok) throw new Error('解析历史不可用或访问权限已撤销')
      const payload = await response.json()
      if (sequence !== historySequence) return
      if (payload.version_id !== versionId || payload.knowledge_base_id !== libraryId
          || payload.offset !== nextOffset || !Array.isArray(payload.results)
          || payload.results.length > 10 || payload.results.some((item: ParseHistoryItem) =>
            !Number.isSafeInteger(item.id) || item.id < 1 || !Number.isSafeInteger(item.generation)
            || item.generation < 1 || typeof item.published !== 'boolean')) {
        throw new Error('解析历史与当前文件不一致')
      }
      history.value = payload.results; historyOffset.value = nextOffset
      historyHasNext.value = payload.has_next === true
    } catch (failure) {
      if (sequence === historySequence) {
        clearHistory(); requestSequence += 1; controller?.abort()
        data.value = null; loading.value = false; hasNext.value = false
        error.value = failure instanceof Error ? failure.message : '解析历史加载失败'
      }
    } finally {
      if (sequence === historySequence) historyLoading.value = false
    }
  }

  async function selectArtifact(id: number) {
    if (loading.value || historyLoading.value || !history.value.some(item => item.id === id)) return
    artifactId = id; parentId = null; offset.value = 0
    await loadPage()
  }

  function chunkNumber(reference: string) {
    if (!/^evidence:[1-9][0-9]*$/.test(reference)) return null
    const value = Number(reference.slice(9))
    return Number.isSafeInteger(value) ? value : null
  }
  async function goToChunk(reference: string) {
    const id = chunkNumber(reference)
    if (loading.value || !artifactId || !selectedVersion || id === null) return
    parentId = null; await loadPage(id)
  }
  async function showChildren(reference: string) {
    const id = chunkNumber(reference)
    if (loading.value || !artifactId || !selectedVersion || id === null) return
    parentId = id; offset.value = 0; await loadPage()
  }
  async function showAll() {
    if (loading.value || !selectedVersion) return
    parentId = null; offset.value = 0; await loadPage()
  }

  return { data, loading, error, offset, hasNext, open, close, changePage, refresh, goToChunk, showChildren, showAll,
    history, historyVisible, historyLoading, historyOffset, historyHasNext, loadHistory, selectArtifact }
}
