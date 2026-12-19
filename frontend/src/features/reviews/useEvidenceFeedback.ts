import { ref } from 'vue'

export type FeedbackRecord = {
  id: number; knowledge_base_id: number; version_id: number; document_name: string
  chunk_id: string; parse_artifact_id: number; locator: Record<string, unknown>; source_text: string
  category: string; notes: string; status: string; revision: number; can_review: boolean
  submitted_by_id: number; reviewed_by_id: number | null; review_notes: string
  source_sha256: string; policy_version: number; policy_current: boolean; created_at: string; reviewed_at: string | null
  reprocess_task_id: number | null; reprocess_status: string
}

type CsrfProvider = () => Promise<Record<string, string>>

export function useEvidenceFeedback(getCsrf: CsrfProvider) {
  const rows = ref<FeedbackRecord[]>([])
  const loading = ref(false)
  const error = ref('')
  const offset = ref(0)
  const hasNext = ref(false)
  const pending = ref<number | null>(null)
  let libraryId = 0
  let requestSequence = 0
  let workspaceSequence = 0
  let controller: AbortController | null = null

  function close() {
    requestSequence += 1; workspaceSequence += 1
    controller?.abort(); controller = null
    rows.value = []; error.value = ''; loading.value = false; pending.value = null
    libraryId = 0; offset.value = 0; hasNext.value = false
  }

  async function refresh() {
    if (!libraryId) return
    const requestId = ++requestSequence
    const selectedLibrary = libraryId
    controller?.abort(); controller = new AbortController()
    rows.value = []; hasNext.value = false; error.value = ''; loading.value = true
    try {
      const params = new URLSearchParams({ knowledge_base_id: String(selectedLibrary), limit: '20', offset: String(offset.value) })
      const response = await fetch(`/api/feedback/?${params}`, { credentials: 'same-origin',
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]) })
      if (!response.ok) throw new Error('问题反馈不可用或访问权限已撤销')
      const payload = await response.json()
      if (requestId !== requestSequence) return
      if (!Array.isArray(payload.results) || payload.results.some((row: FeedbackRecord) => row.knowledge_base_id !== selectedLibrary)) {
        throw new Error('反馈与当前知识库不一致')
      }
      rows.value = payload.results; hasNext.value = payload.has_next === true
    } catch (failure) {
      if (requestId === requestSequence) {
        rows.value = []; hasNext.value = false
        error.value = failure instanceof Error ? failure.message : '问题反馈加载失败'
      }
    } finally { if (requestId === requestSequence) loading.value = false }
  }

  async function openLibrary(id: number) {
    close()
    if (!Number.isSafeInteger(id) || id < 1) return
    libraryId = id
    await refresh()
  }

  async function changePage(direction: number) {
    if (loading.value || pending.value !== null || ![-1, 1].includes(direction)
        || direction === -1 && offset.value === 0
        || direction === 1 && (!hasNext.value || offset.value >= 1_000_000)) return
    offset.value += direction * 20
    await refresh()
  }

  async function decide(row: FeedbackRecord, decision: string, notes: string) {
    if (pending.value !== null || loading.value || row.knowledge_base_id !== libraryId) return
    const epoch = workspaceSequence
    pending.value = row.id; error.value = ''
    try {
      if (!notes.trim() || notes.length > 500) throw new Error('请填写审核说明')
      const headers = await getCsrf()
      if (epoch !== workspaceSequence) return
      const response = await fetch(`/api/feedback/${row.id}/review/`, {
        method: 'POST', credentials: 'same-origin', signal: AbortSignal.timeout(30_000),
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify({ decision, expected_revision: row.revision, notes: notes.trim() }),
      })
      if (!response.ok) throw new Error(response.status === 409 ? '反馈状态或权限策略已变化，请刷新并重新核对来源' : '审核失败或来源权限已变更')
      if (epoch === workspaceSequence) await refresh()
    } catch (failure) {
      if (epoch === workspaceSequence) {
        rows.value = []; hasNext.value = false
        error.value = failure instanceof Error ? failure.message : '审核未确认，请刷新核对'
      }
    } finally { if (epoch === workspaceSequence) pending.value = null }
  }

  return { rows, loading, error, offset, hasNext, pending, openLibrary, close, refresh, changePage, decide }
}

export function useFeedbackSubmission(getCsrf: CsrfProvider) {
  const busy = ref(false)
  const error = ref('')
  const submittedId = ref<number | null>(null)
  const inputFrozen = ref(false)
  let epoch = 0
  let libraryId = 0
  let chunkId = ''
  let submissionKey = ''
  let payload: Record<string, unknown> | null = null
  let controller: AbortController | null = null

  function close() {
    epoch += 1; controller?.abort(); controller = null
    busy.value = false; error.value = ''; submittedId.value = null; inputFrozen.value = false
    libraryId = 0; chunkId = ''; submissionKey = ''; payload = null
  }

  function open(id: number, reference: string) {
    close(); libraryId = id; chunkId = reference
  }

  async function submit(category: string, notes: string) {
    if (busy.value || submittedId.value !== null || !libraryId || !chunkId) return
    const requestEpoch = epoch
    busy.value = true; error.value = ''
    try {
      if (!payload) {
        if (!notes.trim() || notes.length > 2000) throw new Error('请填写问题说明，最多 2000 字')
        payload = { knowledge_base_id: libraryId, chunk_id: chunkId, category, notes: notes.trim() }
        submissionKey = crypto.randomUUID(); inputFrozen.value = true
      }
      const headers = await getCsrf()
      if (requestEpoch !== epoch) return
      controller = new AbortController()
      const response = await fetch('/api/feedback/', { method: 'POST', credentials: 'same-origin',
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]),
        headers: { ...headers, 'Content-Type': 'application/json', 'Idempotency-Key': submissionKey },
        body: JSON.stringify(payload) })
      if (!response.ok) throw new Error([401, 403, 404].includes(response.status)
        ? '证据已失效或访问权限已撤销' : response.status === 409 ? '反馈提交冲突或超过频率限制' : '反馈提交未确认，请重试')
      const result = await response.json()
      if (requestEpoch !== epoch) return
      if (!Number.isSafeInteger(result.id) || result.id < 1 || result.knowledge_base_id !== libraryId || result.chunk_id !== chunkId) {
        throw new Error('服务器尚未确认当前证据的反馈')
      }
      submittedId.value = result.id
    } catch (failure) {
      if (requestEpoch === epoch) error.value = failure instanceof Error ? failure.message : '反馈提交未确认，请重试'
    } finally { if (requestEpoch === epoch) busy.value = false }
  }

  return { busy, error, submittedId, inputFrozen, open, close, submit }
}
