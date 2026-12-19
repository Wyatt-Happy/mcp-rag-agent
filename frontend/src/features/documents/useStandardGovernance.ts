import { ref } from 'vue'

export type StandardMetadata = { standard_number: string; effective_from: string; effective_to: string | null
  region_codes: string[]; purpose_codes: string[] }
export type StandardRecord = { id: number; version_id: number; status: 'pending' | 'approved' | 'rejected' | 'revoked'
  record_revision: number; source_sha256: string; standard?: StandardMetadata; current: boolean
  source_metadata_sha256?: string; approved_metadata_sha256?: string; scope_sha256?: string
  project_id?: number; standard_revision_id?: number; region_code?: string; purpose_code?: string
  valid_from?: string; valid_to?: string; reason: string; decision_reason: string; revocation_reason: string
  can_approve?: boolean; can_reject?: boolean; can_revoke?: boolean; can_request_adoption?: boolean }
export type AdoptionOption = { id: number; source_sha256: string; approved_metadata_sha256: string; standard: StandardMetadata }
type History = { version_id: number; knowledge_base_id: number; source_sha256: string
  governance_revision?: number; source_metadata_sha256?: string; can_request?: boolean
  results: StandardRecord[]; next_before: number | null; request_projects?: { id: number; name: string }[]
  available_standard_revisions?: AdoptionOption[] }
export type AdoptionRequest = { standard_revision_id: number; project_id: number; purpose_code: string
  region_code: string; valid_from: string; valid_to: string; reason: string }
type Domain = 'standard-governance' | 'standard-adoptions'
type Decision = 'approve' | 'reject' | 'revoke'
const positive = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) > 0
const hash = (value: unknown): value is string => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
const code = (value: unknown): value is string => typeof value === 'string' && /^[A-Z][A-Z0-9_-]{0,63}$/.test(value)
const moment = (value: unknown): value is string => typeof value === 'string' && value.length <= 40
  && /(?:Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value))
const codes = (value: unknown): value is string[] => Array.isArray(value) && value.length > 0 && value.length <= 100
  && value.every(code) && new Set(value).size === value.length
function validStandard(value: StandardMetadata) {
  return value && typeof value.standard_number === 'string' && !!value.standard_number.trim()
    && value.standard_number.trim().length <= 128 && !/[\x00-\x1f]/.test(value.standard_number)
    && moment(value.effective_from) && (value.effective_to === null
      || moment(value.effective_to) && Date.parse(value.effective_to) > Date.parse(value.effective_from))
    && codes(value.region_codes) && codes(value.purpose_codes)
}
const validReason = (value: unknown): value is string => typeof value === 'string' && !!value.trim() && value.trim().length <= 500

export function useStandardGovernance(getCsrf: () => Promise<Record<string, string>>) {
  const revisions = ref<History | null>(null), adoptions = ref<History | null>(null)
  const busy = ref(false), error = ref(''), saved = ref(false)
  let versionId = 0, libraryId = 0, sourceHash = '', sequence = 0
  let controller: AbortController | null = null
  const endpoint = (domain: Domain) => `/api/documents/versions/${versionId}/${domain}/`
  const clear = () => { revisions.value = null; adoptions.value = null }
  function close() {
    sequence += 1; controller?.abort(); controller = null; clear()
    busy.value = false; error.value = ''; saved.value = false
    versionId = 0; libraryId = 0; sourceHash = ''
  }
  function validateHistory(value: History, domain: Domain) {
    if (!value || value.version_id !== versionId || value.knowledge_base_id !== libraryId
        || value.source_sha256 !== sourceHash || !Array.isArray(value.results) || value.results.length > 50
        || value.next_before !== null && !positive(value.next_before)
        || domain === 'standard-governance' && (!positive(value.governance_revision) || !hash(value.source_metadata_sha256))) {
      throw new Error('标准记录与当前文件版本或范围不一致，请重新加载')
    }
    const seen = new Set<number>()
    for (const row of value.results) {
      if (!row || !positive(row.id) || seen.has(row.id) || row.version_id !== versionId || !hash(row.source_sha256)
          || !positive(row.record_revision) || typeof row.current !== 'boolean'
          || !['pending', 'approved', 'rejected', 'revoked'].includes(row.status)
          || typeof row.reason !== 'string' || domain === 'standard-governance' && !validStandard(row.standard!)) {
        throw new Error('标准审核记录不可核验，请重新加载')
      }
      // Historical hashes may differ. Only current/adoptable records can be used as a new source.
      if ((row.current || row.can_request_adoption === true) && row.source_sha256 !== sourceHash) {
        throw new Error('标准批准来源已变化，请重新加载')
      }
      seen.add(row.id)
    }
    if (value.request_projects !== undefined && (!Array.isArray(value.request_projects)
        || value.request_projects.some(project => !positive(project.id) || typeof project.name !== 'string')
        || new Set(value.request_projects.map(project => project.id)).size !== value.request_projects.length)) {
      throw new Error('项目采用范围不可核验，请重新加载')
    }
    if (value.available_standard_revisions !== undefined && (!Array.isArray(value.available_standard_revisions)
        || value.available_standard_revisions.some(row => !positive(row.id) || row.source_sha256 !== sourceHash
          || !hash(row.approved_metadata_sha256) || !validStandard(row.standard))
        || new Set(value.available_standard_revisions.map(row => row.id)).size !== value.available_standard_revisions.length)) {
      throw new Error('可采用的标准批准来源不可核验，请重新加载')
    }
  }
  async function load(domain: Domain, signal: AbortSignal, before?: number, allowMissing = false) {
    const response = await fetch(endpoint(domain) + (before ? `?before=${before}` : ''), { credentials: 'same-origin', signal })
    if (response.status === 404 && domain === 'standard-governance' && allowMissing) return null
    if (!response.ok) throw new Error([401, 403, 404].includes(response.status)
      ? '标准治理权限或来源已变化，请重新加载' : response.status === 409
        ? '标准来源或审批记录已变化，请重新加载' : '标准记录加载失败，请重试')
    return await response.json() as History
  }
  async function refresh(before?: { domain: Domain; cursor: number }) {
    if (busy.value || !versionId) return
    if (before && (!positive(before.cursor) || (before.domain === 'standard-governance' ? revisions : adoptions).value?.next_before !== before.cursor)) return
    const requestId = ++sequence
    const hadGovernance = revisions.value !== null
    controller?.abort(); controller = new AbortController()
    clear(); busy.value = true; error.value = ''; saved.value = false
    try {
      const [revisionPage, adoptionPage] = await Promise.all([
        load('standard-governance', controller.signal, before?.domain === 'standard-governance' ? before.cursor : undefined, !hadGovernance),
        load('standard-adoptions', controller.signal, before?.domain === 'standard-adoptions' ? before.cursor : undefined),
      ])
      if (requestId !== sequence) return
      if (revisionPage) validateHistory(revisionPage, 'standard-governance')
      validateHistory(adoptionPage!, 'standard-adoptions')
      revisions.value = revisionPage; adoptions.value = adoptionPage
      return requestId
    } catch (failure) {
      if (requestId === sequence) { clear(); error.value = failure instanceof Error ? failure.message : '标准记录加载失败' }
    } finally { if (requestId === sequence) busy.value = false }
  }
  async function open(version: number, library: number, sha256: string) {
    close()
    if (!positive(version) || !positive(library) || !hash(sha256)) return
    versionId = version; libraryId = library; sourceHash = sha256; await refresh()
  }
  function adoptionOptions(): AdoptionOption[] {
    if (adoptions.value?.available_standard_revisions) return adoptions.value.available_standard_revisions
    return (revisions.value?.results ?? []).filter(row => row.current && row.status === 'approved'
      && row.can_request_adoption === true && row.standard && hash(row.approved_metadata_sha256)).map(row => ({
        id: row.id, source_sha256: row.source_sha256, approved_metadata_sha256: row.approved_metadata_sha256!, standard: row.standard! }))
  }
  async function write(url: string, payload: unknown) {
    const body = JSON.stringify(payload)
    const requestId = ++sequence
    controller?.abort(); controller = new AbortController()
    busy.value = true; error.value = ''; saved.value = false
    let accepted = false
    try {
      const csrf = await getCsrf()
      if (requestId !== sequence) return
      const response = await fetch(url, { method: 'POST', credentials: 'same-origin',
        headers: { ...csrf, 'Content-Type': 'application/json' }, body, signal: controller.signal })
      if (requestId !== sequence) return
      clear()
      if (!response.ok) throw new Error(response.status === 409 ? '来源、项目范围或审批修订已变化，请重新加载后核对'
        : [401, 403, 404].includes(response.status) ? '标准治理权限已变化，请重新加载'
        : response.status === 400 ? '提交内容不符合要求，请核对时间、范围代码和说明后重新加载'
        : '未确认操作结果，请重新加载状态后再操作')
      // The decision response is not fresh permission truth. Always reload both histories.
      accepted = true
    } catch (failure) {
      if (requestId === sequence) { clear(); error.value = failure instanceof Error ? failure.message : '未确认操作结果，请重新加载' }
    } finally { if (requestId === sequence) busy.value = false }
    if (accepted && requestId === sequence) {
      const refreshed = await refresh()
      if (refreshed === sequence) saved.value = true
    }
  }
  async function propose(standard: StandardMetadata, reason: string) {
    saved.value = false
    if (busy.value) return
    if (revisions.value?.can_request !== true) { error.value = '当前没有标准提议权限，请重新加载'; return }
    if (!validStandard(standard) || !validReason(reason)) { error.value = '请核对标准编号、带时区日期、范围代码和说明'; return }
    await write(endpoint('standard-governance'), { expected_revision: revisions.value.governance_revision,
      standard: { ...standard, standard_number: standard.standard_number.trim() }, reason: reason.trim() })
  }
  async function adopt(payload: AdoptionRequest) {
    saved.value = false
    if (busy.value) return
    const approved = adoptionOptions().find(row => row.id === payload.standard_revision_id)
    if (adoptions.value?.can_request !== true || !approved
        || !adoptions.value.request_projects?.some(project => project.id === payload.project_id)) {
      error.value = '当前没有此标准或项目的采用权限，请重新加载'; return
    }
    if (!code(payload.region_code) || !code(payload.purpose_code)
        || !approved.standard.region_codes.includes(payload.region_code) || !approved.standard.purpose_codes.includes(payload.purpose_code)
        || !moment(payload.valid_from) || !moment(payload.valid_to) || Date.parse(payload.valid_to) <= Date.parse(payload.valid_from)
        || Date.parse(payload.valid_to) <= Date.now() || !validReason(payload.reason)) {
      error.value = '采用时间、地区、用途或依据说明不符合批准范围'; return
    }
    await write(endpoint('standard-adoptions'), { standard_revision_id: approved.id, project_id: payload.project_id,
      purpose_code: payload.purpose_code, region_code: payload.region_code, valid_from: payload.valid_from,
      valid_to: payload.valid_to, reason: payload.reason.trim() })
  }
  async function decide(domain: Domain, record: StandardRecord, decision: Decision, reason: string) {
    saved.value = false
    if (busy.value) return
    const history = domain === 'standard-governance' ? revisions.value : adoptions.value
    if (!['standard-governance', 'standard-adoptions'].includes(domain)
        || !['approve', 'reject', 'revoke'].includes(decision) || !history?.results.includes(record)
        || record[`can_${decision}`] !== true || record.status !== (decision === 'revoke' ? 'approved' : 'pending')) {
      error.value = '当前没有此审批动作权限，请重新加载'; return
    }
    if (!validReason(reason)) { error.value = '请填写审批或撤销说明'; return }
    await write(`/api/documents/${domain}/${record.id}/${decision}/`, { expected_revision: record.record_revision, reason: reason.trim() })
  }
  return { revisions, adoptions, busy, error, saved, open, close, refresh, propose, adopt, decide, adoptionOptions }
}
