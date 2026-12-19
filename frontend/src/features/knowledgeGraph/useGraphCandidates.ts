import { ref } from 'vue'

export function useGraphCandidates(getCsrf: () => Promise<Record<string, string>>) {
  const rows = ref<any[]>([]); const sources = ref<any[]>([]); const entityOptions = ref<any[]>([])
  const error = ref(''); const status = ref(''); const loading = ref(false); const pending = ref<number | null>(null)
  const offset = ref(0); const hasNext = ref(false)
  let libraryId = ''; let generation = 0; let listRequest = 0; let sourceRequest = 0; let entityRequest = 0
  let submissionBody = ''; let submissionKey = ''

  function setScope(value: string) {
    generation += 1; libraryId = value
    rows.value = []; sources.value = []; entityOptions.value = []; error.value = ''; status.value = ''
    offset.value = 0; hasNext.value = false; loading.value = false; pending.value = null
    submissionBody = ''; submissionKey = ''
  }
  async function request(url: string, options: RequestInit = {}) {
    const response = await fetch(url, { credentials: 'same-origin', signal: AbortSignal.timeout(30_000), ...options })
    if (!response.ok) throw new Error([401, 403, 404].includes(response.status)
      ? '候选或证据不可见，访问权限可能已变化' : response.status === 409
        ? '候选来源、策略或审核版本已变化，请重新核对' : '候选未提交，请核对原文摘录与字段')
    return response.json()
  }
  function fail(failure: unknown) {
    rows.value = []; sources.value = []; entityOptions.value = []
    error.value = failure instanceof Error ? failure.message : '候选暂不可用'
  }
  async function refresh() {
    if (!libraryId) return
    const scope = generation; const requestId = ++listRequest
    rows.value = []; hasNext.value = false; loading.value = true; error.value = ''
    try {
      const data = await request(`/api/graph-candidates/?${new URLSearchParams({ knowledge_base_id: libraryId, limit: '20', offset: String(offset.value) })}`)
      if (scope !== generation || requestId !== listRequest) return
      rows.value = Array.isArray(data.results) ? data.results : []; hasNext.value = data.has_next === true
    } catch (failure) { if (scope === generation && requestId === listRequest) fail(failure) }
    finally { if (scope === generation && requestId === listRequest) loading.value = false }
  }
  async function page(direction: number) {
    if (loading.value || ![-1, 1].includes(direction) || direction < 0 && offset.value === 0 || direction > 0 && !hasNext.value) return
    offset.value += direction * 20; await refresh()
  }
  async function searchEvidence(query: string) {
    const scope = generation; const requestId = ++sourceRequest
    sources.value = []; error.value = ''
    if (!libraryId || !query.trim()) return
    try {
      const data = await request(`/api/search/?${new URLSearchParams({ knowledge_base_id: libraryId, q: query.trim() })}`)
      if (scope === generation && requestId === sourceRequest) sources.value = Array.isArray(data.results) ? data.results : []
    } catch (failure) { if (scope === generation && requestId === sourceRequest) fail(failure) }
  }
  async function searchEntities(query: string) {
    const scope = generation; const requestId = ++entityRequest
    if (!libraryId || !query.trim()) { entityOptions.value = []; return }
    try {
      const data = await request(`/api/entities/?${new URLSearchParams({ knowledge_base_id: libraryId, q: query.trim() })}`)
      if (scope === generation && requestId === entityRequest) entityOptions.value = Array.isArray(data.results) ? data.results : []
    } catch (failure) { if (scope === generation && requestId === entityRequest) fail(failure) }
  }
  async function submit(draft: any) {
    if (!libraryId || pending.value !== null) return false
    const scope = generation
    const body = JSON.stringify({ knowledge_base_id: Number(libraryId), ...draft })
    if (body !== submissionBody) { submissionBody = body; submissionKey = crypto.randomUUID() }
    const key = submissionKey
    pending.value = 0; error.value = ''; status.value = ''
    try {
      const headers = await getCsrf()
      if (scope !== generation) return false
      await request('/api/graph-candidates/', { method: 'POST',
        headers: { ...headers, 'Content-Type': 'application/json', 'Idempotency-Key': key }, body })
      if (scope !== generation) return false
      status.value = '候选已提交，等待独立审核'; offset.value = 0; await refresh(); return true
    } catch (failure) { if (scope === generation) fail(failure); return false }
    finally { if (scope === generation) pending.value = null }
  }
  async function review(row: any, decision: string, notes: string) {
    if (!row.can_review || pending.value !== null || !notes.trim()) return
    const scope = generation; pending.value = row.id; error.value = ''; status.value = ''
    try {
      const headers = await getCsrf()
      if (scope !== generation) return
      await request(`/api/graph-candidates/${row.id}/review/`, { method: 'POST',
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify({ decision, expected_revision: row.revision, notes }) })
      if (scope !== generation) return
      status.value = decision === 'confirmed' ? '候选已确认' : '候选已驳回'; await refresh()
    } catch (failure) { if (scope === generation) fail(failure) }
    finally { if (scope === generation) pending.value = null }
  }
  return { rows, sources, entityOptions, error, status, loading, pending, offset, hasNext,
    setScope, refresh, page, searchEvidence, searchEntities, submit, review }
}
