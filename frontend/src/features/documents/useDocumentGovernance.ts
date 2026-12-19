import { ref } from 'vue'

export type DocumentGovernance = {
  version_id: number; knowledge_base_id: number; governance_revision: number
  retention_until: string | null; legal_hold: boolean; legal_hold_reason: string
  legal_hold_set_by: number | null; legal_hold_set_at: string | null; can_change_legal_hold: boolean
  governance_locked?: boolean
}

export function useDocumentGovernance(getCsrf: () => Promise<Record<string, string>>) {
  const data = ref<DocumentGovernance | null>(null)
  const busy = ref(false)
  const error = ref('')
  const saved = ref(false)
  let versionId = 0
  let libraryId = 0
  let sequence = 0
  let controller: AbortController | null = null

  function close() {
    sequence += 1; controller?.abort(); controller = null
    data.value = null; busy.value = false; error.value = ''; saved.value = false
    versionId = 0; libraryId = 0
  }
  function endpoint() {
    return `/api/documents/versions/${versionId}/governance/?knowledge_base_id=${libraryId}`
  }
  function validate(payload: DocumentGovernance) {
    if (payload === null || typeof payload !== 'object'
        || payload.version_id !== versionId || payload.knowledge_base_id !== libraryId
        || !Number.isSafeInteger(payload.governance_revision) || payload.governance_revision < 1
        || typeof payload.legal_hold !== 'boolean' || typeof payload.can_change_legal_hold !== 'boolean'
        || typeof payload.legal_hold_reason !== 'string'
        || [payload.retention_until, payload.legal_hold_set_at].some(value => value !== null
          && (typeof value !== 'string' || !Number.isFinite(Date.parse(value))))) {
      throw new Error('治理记录与当前文件版本不一致')
    }
  }
  async function refresh() {
    if (busy.value || !versionId) return
    const requestId = ++sequence
    controller?.abort(); controller = new AbortController()
    data.value = null; busy.value = true; error.value = ''; saved.value = false
    try {
      const response = await fetch(endpoint(), { credentials: 'same-origin', signal: controller.signal })
      if (requestId !== sequence) return
      if (response.status === 404) return // No governance action for an ordinary reader.
      if (!response.ok) throw new Error('治理记录加载失败，请重新加载')
      const payload = await response.json()
      if (requestId !== sequence) return
      validate(payload); data.value = payload
    } catch (failure) {
      if (requestId === sequence) error.value = failure instanceof Error ? failure.message : '治理记录加载失败'
    } finally { if (requestId === sequence) busy.value = false }
  }
  async function open(selectedVersion: number, selectedLibrary: number) {
    close()
    if (!Number.isSafeInteger(selectedVersion) || selectedVersion < 1
        || !Number.isSafeInteger(selectedLibrary) || selectedLibrary < 1) return
    versionId = selectedVersion; libraryId = selectedLibrary
    await refresh()
  }
  async function save(retentionUntil: string | null, legalHold: boolean, reason: string) {
    if (busy.value || !data.value) return
    saved.value = false
    if (data.value.governance_locked) { error.value = '原文核心清理已完成，治理记录只读'; return }
    if (typeof legalHold !== 'boolean' || typeof reason !== 'string' || reason.length > 500
        || retentionUntil !== null && (!retentionUntil || !Number.isFinite(Date.parse(retentionUntil)))) {
      error.value = '请填写有效的保留日期和说明'; return
    }
    if ((data.value.legal_hold || legalHold) && !data.value.can_change_legal_hold) {
      error.value = '法律保留期间由安全管理员管理'; return
    }
    if ((data.value.legal_hold || legalHold) && !reason.trim()) {
      error.value = '设置或解除法律保留必须填写说明'; return
    }
    const requestId = ++sequence
    const url = endpoint()
    const payload = { expected_revision: data.value.governance_revision,
      retention_until: retentionUntil, legal_hold: legalHold, reason: reason.trim() }
    controller?.abort(); controller = new AbortController()
    busy.value = true; error.value = ''; saved.value = false
    try {
      const csrf = await getCsrf()
      if (requestId !== sequence) return
      const response = await fetch(url, { method: 'PUT', credentials: 'same-origin',
        headers: { ...csrf, 'Content-Type': 'application/json' }, body: JSON.stringify(payload), signal: controller.signal })
      if (requestId !== sequence) return
      if (!response.ok) {
        if ([403, 404, 409].includes(response.status)) data.value = null
        throw new Error(response.status === 409 ? '治理记录已被修改，请重新加载后编辑'
          : [403, 404].includes(response.status) ? '治理权限已变化，请重新加载'
          : '保存失败，请核对日期、权限和法律保留说明后重试')
      }
      const updated = await response.json()
      if (requestId !== sequence) return
      validate(updated); data.value = updated; saved.value = true
    } catch (failure) {
      if (requestId === sequence) error.value = failure instanceof Error ? failure.message : '治理记录保存失败'
    } finally { if (requestId === sequence) busy.value = false }
  }
  return { data, busy, error, saved, open, close, refresh, save }
}
