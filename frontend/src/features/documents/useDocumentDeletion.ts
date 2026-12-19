import { ref } from 'vue'

type DeletionGovernance = {
  version_id: number; knowledge_base_id: number; governance_revision: number
  can_request_deletion: boolean; legal_hold: boolean; retention_until: string | null
}
export type DeletionRecord = {
  id: number; version_id: number; knowledge_base_id: number; status: 'pending' | 'blocked' | 'core_purged'
  requested_revision: number; governance_revision: number; can_reapprove: boolean
  blocked_reason: string; remaining_asset_groups: string[]; core_purged_at: string | null
}

export function useDocumentDeletion(getCsrf: () => Promise<Record<string, string>>, clearContent: () => void) {
  const governance = ref<DeletionGovernance | null>(null)
  const record = ref<DeletionRecord | null>(null)
  const busy = ref(false)
  const error = ref('')
  let versionId = 0, libraryId = 0, sequence = 0
  let governanceSeen = false
  let controller: AbortController | null = null
  function close() {
    sequence += 1; controller?.abort(); controller = null
    governance.value = null; record.value = null; busy.value = false; error.value = ''
    versionId = 0; libraryId = 0; governanceSeen = false
  }
  function endpoint(action: string) {
    return `/api/documents/versions/${versionId}/${action}/?knowledge_base_id=${libraryId}`
  }
  function validateRecord(value: DeletionRecord) {
    if (!value || value.version_id !== versionId || value.knowledge_base_id !== libraryId
        || !Number.isSafeInteger(value.id) || value.id < 1
        || !Number.isSafeInteger(value.requested_revision) || value.requested_revision < 1
        || !Number.isSafeInteger(value.governance_revision) || value.governance_revision < value.requested_revision
        || typeof value.can_reapprove !== 'boolean'
        || !['pending', 'blocked', 'core_purged'].includes(value.status)
        || typeof value.blocked_reason !== 'string' || !Array.isArray(value.remaining_asset_groups)
        || value.remaining_asset_groups.some(item => typeof item !== 'string')) {
      throw new Error('删除状态与当前版本不一致，请重新加载')
    }
  }
  async function refresh() {
    if (busy.value || !versionId) return
    const requestId = ++sequence
    const hadRecord = record.value !== null
    controller?.abort(); controller = new AbortController()
    busy.value = true; error.value = ''; governance.value = null; record.value = null
    try {
      const response = await fetch(endpoint('governance'), { credentials: 'same-origin', signal: controller.signal })
      if (requestId !== sequence) return
      if (response.status === 404 && !governanceSeen) {
        return // Ordinary readers have no governance action; keep document content.
      }
      if ([401, 403, 404].includes(response.status)) {
        throw new Error('删除权限已变化，请重新加载')
      }
      if (!response.ok) throw new Error('删除权限加载失败，请重新加载')
      const permission = await response.json() as DeletionGovernance
      if (requestId !== sequence) return
      if (!permission || permission.version_id !== versionId || permission.knowledge_base_id !== libraryId
          || !Number.isSafeInteger(permission.governance_revision) || permission.governance_revision < 1
          || typeof permission.can_request_deletion !== 'boolean' || typeof permission.legal_hold !== 'boolean'
          || permission.retention_until !== null && (typeof permission.retention_until !== 'string'
            || !Number.isFinite(Date.parse(permission.retention_until)))) {
        throw new Error('删除权限与当前版本不一致，请重新加载')
      }
      governanceSeen = true
      const state = await fetch(endpoint('deletion'), { credentials: 'same-origin', signal: controller.signal })
      if (requestId !== sequence) return
      if (!state.ok) throw new Error('删除状态不可用或权限已变化，请重新加载')
      const value = await state.json()
      if (requestId !== sequence) return
      if (value?.deletion === null) {
        if (hadRecord || value.version_id !== versionId || value.knowledge_base_id !== libraryId
            || value.governance_revision !== permission.governance_revision) {
          throw new Error('治理或删除状态已变化，请重新加载后核对')
        }
        governance.value = permission; return
      }
      validateRecord(value)
      if (value.governance_revision !== permission.governance_revision) {
        throw new Error('治理或删除批准代次已变化，请重新加载后核对')
      }
      record.value = value; governance.value = permission
      clearContent()
    } catch (failure) {
      if (requestId === sequence) {
        governance.value = null; record.value = null; clearContent()
        error.value = failure instanceof Error ? failure.message : '删除状态无法确认，请重新加载'
      }
    } finally { if (requestId === sequence) busy.value = false }
  }
  async function open(version: number, library: number) {
    close()
    if (!Number.isSafeInteger(version) || version < 1 || !Number.isSafeInteger(library) || library < 1) return
    versionId = version; libraryId = library
    await refresh()
  }
  async function submitDeletion(reason: string, confirmed: boolean, reapproval: boolean) {
    const permission = governance.value
    const current = record.value
    if (busy.value || !permission || current?.status === 'core_purged') return
    if (reapproval && (!current?.can_reapprove || !['pending', 'blocked'].includes(current.status)
        || current.governance_revision !== permission.governance_revision) || !reapproval && current) {
      error.value = '删除批准状态已变化，请重新加载后核对'; return
    }
    if (!permission.can_request_deletion || permission.legal_hold
        || permission.retention_until !== null && Date.parse(permission.retention_until) > Date.now()) {
      error.value = '当前权限、法律保留或保留期限不允许删除'; return
    }
    if (confirmed !== true || typeof reason !== 'string' || !reason.trim() || reason.length > 500) {
      error.value = '请填写删除说明并确认当前文件版本'; return
    }
    const requestId = ++sequence
    const url = endpoint(reapproval ? 'deletion/reapprove' : 'deletion')
    const payload = reapproval
      ? { expected_revision: permission.governance_revision, expected_deletion_revision: current!.requested_revision, reason: reason.trim() }
      : { expected_revision: permission.governance_revision, reason: reason.trim() }
    controller?.abort(); controller = new AbortController()
    busy.value = true; error.value = ''
    try {
      const csrf = await getCsrf()
      if (requestId !== sequence) return
      clearContent()
      const response = await fetch(url, { method: 'POST', credentials: 'same-origin',
        headers: { ...csrf, 'Content-Type': 'application/json' }, body: JSON.stringify(payload), signal: controller.signal })
      if (requestId !== sequence) return
      governance.value = null
      if ([401, 403, 404].includes(response.status)) record.value = null
      if (!response.ok) throw new Error(response.status === 409
        ? '保留规则、治理或删除批准代次已变化，请重新加载后核对'
        : [401, 403, 404].includes(response.status) ? '删除权限已变化，请重新加载'
        : '未确认删除结果，请重新加载状态后再操作')
      const value = await response.json()
      if (requestId !== sequence) return
      validateRecord(value); record.value = value
      clearContent()
    } catch (failure) {
      if (requestId === sequence) {
        governance.value = null; record.value = null
        clearContent()
        error.value = failure instanceof Error ? failure.message : '未确认删除结果，请重新加载状态'
      }
    } finally { if (requestId === sequence) busy.value = false }
  }
  function request(reason: string, confirmed: boolean) { return submitDeletion(reason, confirmed, false) }
  function reapprove(reason: string, confirmed: boolean) { return submitDeletion(reason, confirmed, true) }
  return { governance, record, busy, error, open, close, refresh, request, reapprove }
}
