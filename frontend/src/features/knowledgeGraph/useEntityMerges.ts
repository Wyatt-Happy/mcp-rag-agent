import { ref } from 'vue'

export type MergeOption = {
  id: number; source: { id: number; name: string; type: string }; target: { id: number; name: string; type: string }
  evidence: { version_id: number; document_name: string; version: number; locator: Record<string, unknown> }
  merge_id: number | null; merge_status: string; can_merge: boolean; can_revoke: boolean
}

export function useEntityMerges(getCsrf: () => Promise<Record<string, string>>, changed: () => void) {
  const rows = ref<MergeOption[]>([]); const selected = ref<{ row: MergeOption; action: 'merge' | 'revoke' } | null>(null)
  const error = ref(''); const status = ref(''); const loading = ref(false); const pending = ref(false)
  const offset = ref(0); const hasNext = ref(false)
  let libraryId = ''; let generation = 0; let requestId = 0

  function setScope(value: string) {
    generation += 1; requestId += 1; libraryId = value
    rows.value = []; selected.value = null; error.value = ''; status.value = ''
    offset.value = 0; hasNext.value = false; loading.value = false; pending.value = false
  }
  async function request(url: string, options: RequestInit = {}) {
    const response = await fetch(url, { credentials: 'same-origin', signal: AbortSignal.timeout(30_000), ...options })
    if (!response.ok) throw new Error([401, 403, 404].includes(response.status)
      ? '实体或证据不可见，权限可能已变化，请刷新核对'
      : '操作未确认，证据或合并状态可能已变化，请刷新核对')
    return response.json()
  }
  function fail() {
    rows.value = []; selected.value = null; hasNext.value = false; status.value = ''
    changed()
  }
  async function refresh() {
    if (!libraryId || pending.value) return
    const scope = generation; const current = ++requestId
    rows.value = []; selected.value = null; hasNext.value = false; loading.value = true; error.value = ''
    try {
      const data = await request(`/api/entities/merge-options/?${new URLSearchParams({ knowledge_base_id: libraryId, offset: String(offset.value) })}`)
      if (scope !== generation || current !== requestId) return
      if (!Array.isArray(data.results)) throw new Error('合并列表格式无效，请刷新')
      rows.value = data.results; hasNext.value = data.has_next === true
    } catch (failure) {
      if (scope === generation && current === requestId) {
        fail(); error.value = failure instanceof Error ? failure.message : '合并列表暂不可用'
      }
    } finally { if (scope === generation && current === requestId) loading.value = false }
  }
  function prepare(row: MergeOption, action: 'merge' | 'revoke') {
    if (pending.value || loading.value || !rows.value.includes(row)
        || !(action === 'merge' ? row.can_merge : row.can_revoke && row.merge_id)) return
    selected.value = { row, action }; status.value = ''; error.value = ''
  }
  async function confirm() {
    if (!selected.value || pending.value || loading.value) return
    const { row, action } = selected.value; const scope = generation
    pending.value = true; requestId += 1; error.value = ''; status.value = ''
    let successful = false
    try {
      const headers = await getCsrf()
      if (scope !== generation) return
      await request(action === 'merge' ? '/api/entities/merge/' : `/api/entities/merges/${row.merge_id}/revoke/`, {
        method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify(action === 'merge' ? { source_id: row.source.id, target_id: row.target.id, evidence_id: row.id } : {}),
      })
      if (scope !== generation) return
      successful = true; changed()
      status.value = action === 'merge' ? '合并已确认，历史实体和来源证据已保留' : '合并已撤销，来源证据和操作记录已保留'
    } catch (failure) {
      if (scope === generation) {
        fail(); error.value = failure instanceof Error ? failure.message : '操作结果未知，请刷新后核对，勿直接重复提交'
      }
    } finally {
      if (scope === generation) { pending.value = false; selected.value = null; rows.value = [] }
    }
    if (successful && scope === generation) await refresh()
  }
  async function page(direction: number) {
    if (pending.value || loading.value || ![-1, 1].includes(direction)
        || direction < 0 && offset.value === 0 || direction > 0 && !hasNext.value) return
    offset.value += direction * 20; await refresh()
  }
  return { rows, selected, error, status, loading, pending, offset, hasNext, setScope, refresh, prepare, confirm, page }
}
