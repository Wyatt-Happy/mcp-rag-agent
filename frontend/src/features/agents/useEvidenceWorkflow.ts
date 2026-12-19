import { ref } from 'vue'

export type EvidenceRun = {
  id: number; knowledge_base_id: number; status: string; query: string
  message?: string; truncated?: boolean
  evidence?: { chunk_id: string; version_id: number; text: string; locator: Record<string, unknown> }[]
  groups?: { version_id: number; chunk_ids: string[]; document_name?: string; version_number?: number }[]
}

export function useEvidenceWorkflow(getCsrf: () => Promise<Record<string, string>>) {
  const query = ref('')
  const run = ref<EvidenceRun | null>(null)
  const recent = ref<EvidenceRun[]>([])
  const enabled = ref(false)
  const loading = ref(false)
  const busy = ref(false)
  const error = ref('')
  let libraryId = 0
  let epoch = 0
  let sequence = 0
  let controller: AbortController | null = null
  let submittedQuery = ''
  let requestKey = ''

  function close() {
    epoch += 1; sequence += 1; controller?.abort(); controller = null
    libraryId = 0; run.value = null; recent.value = []; enabled.value = false
    loading.value = false; busy.value = false; error.value = ''; query.value = ''
    submittedQuery = ''; requestKey = ''
  }

  function accept(payload: EvidenceRun, expectedId?: number) {
    if (!payload || payload.knowledge_base_id !== libraryId || !Number.isSafeInteger(payload.id)
        || payload.id < 1 || expectedId !== undefined && payload.id !== expectedId) {
      throw new Error('运行与当前知识库不一致')
    }
    run.value = payload
    recent.value = [payload, ...recent.value.filter(row => row.id !== payload.id)].slice(0, 20)
  }

  async function refresh() {
    if (!libraryId || busy.value) return
    const ticket = ++sequence
    loading.value = true; error.value = ''; run.value = null; recent.value = []
    try {
      const response = await fetch(`/api/agents/workflows/?knowledge_base_id=${libraryId}`, {
        credentials: 'same-origin', signal: AbortSignal.timeout(30_000) })
      if (!response.ok) throw new Error('证据对照不可用或权限已变化')
      const data = await response.json()
      if (ticket !== sequence) return
      if (!Array.isArray(data.results) || data.results.some((row: EvidenceRun) => row.knowledge_base_id !== libraryId)) {
        throw new Error('运行与当前知识库不一致')
      }
      enabled.value = data.enabled === true; recent.value = data.results
    } catch (failure) {
      if (ticket === sequence) { enabled.value = false; error.value = failure instanceof Error ? failure.message : '加载失败' }
    } finally { if (ticket === sequence) loading.value = false }
  }

  async function openLibrary(id: number) {
    close()
    if (!Number.isSafeInteger(id) || id < 1) return
    libraryId = id; await refresh()
  }

  async function inspect(id: number) {
    if (busy.value) return
    const ticket = ++sequence
    run.value = null; error.value = ''; loading.value = true
    try {
      const response = await fetch(`/api/agents/workflows/${id}/`, {
        credentials: 'same-origin', signal: AbortSignal.timeout(30_000) })
      if (!response.ok) throw new Error('运行或来源证据已不可用')
      const data = await response.json()
      if (ticket === sequence) accept(data, id)
    } catch (failure) {
      if (ticket === sequence) { recent.value = []; error.value = failure instanceof Error ? failure.message : '读取失败' }
    } finally { if (ticket === sequence) loading.value = false }
  }

  async function act(action: 'execute' | 'cancel') {
    if (!run.value || !libraryId) return
    const id = run.value.id
    const ticket = ++sequence
    const scope = epoch
    controller?.abort(); controller = new AbortController()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(150_000)])
    busy.value = true; error.value = ''
    run.value = { ...run.value, evidence: [], groups: [] }
    try {
      const headers = await getCsrf()
      if (scope !== epoch || ticket !== sequence) return
      const response = await fetch(`/api/agents/workflows/${id}/`, { method: 'POST', credentials: 'same-origin',
        signal, headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ action }) })
      if (!response.ok) throw new Error('操作未确认，请刷新运行状态；来源或权限可能已变化')
      const data = await response.json()
      if (scope === epoch && ticket === sequence) accept(data, id)
    } catch (failure) {
      if (scope === epoch && ticket === sequence) {
        // A lost response does not prove that the server stopped. Retain only
        // its identity so the user can fetch fresh state without replaying it.
        run.value = { id, knowledge_base_id: libraryId, status: 'unknown', query: '' }
        recent.value = []
        error.value = failure instanceof Error ? failure.message : '操作未确认，请刷新'
      }
    } finally { if (scope === epoch && ticket === sequence) busy.value = false }
  }

  async function start() {
    if (!enabled.value || busy.value || loading.value || !libraryId) return
    const text = query.value.trim()
    if (!text || text.length > 2000) { error.value = '请输入不超过 2000 字的问题或关键词'; return }
    if (text !== submittedQuery) { submittedQuery = text; requestKey = crypto.randomUUID() }
    const scope = epoch
    const ticket = ++sequence
    busy.value = true; error.value = ''; run.value = null
    try {
      const headers = await getCsrf()
      if (scope !== epoch) return
      const response = await fetch('/api/agents/workflows/', { method: 'POST', credentials: 'same-origin',
        signal: AbortSignal.timeout(30_000), headers: { ...headers, 'Content-Type': 'application/json', 'Idempotency-Key': requestKey },
        body: JSON.stringify({ knowledge_base_id: libraryId, query: text }) })
      if (!response.ok) throw new Error('未能创建运行，请刷新核对；重试不会重复创建')
      const data = await response.json()
      if (scope !== epoch || ticket !== sequence) return
      accept(data)
      submittedQuery = ''; requestKey = ''
      busy.value = false
      if (data.status !== 'completed') await act('execute')
    } catch (failure) {
      if (scope === epoch && ticket === sequence) error.value = failure instanceof Error ? failure.message : '提交未确认'
    } finally { if (scope === epoch && ticket === sequence) busy.value = false }
  }

  return { query, run, recent, enabled, loading, busy, error, openLibrary, refresh, inspect, act, start, close }
}
