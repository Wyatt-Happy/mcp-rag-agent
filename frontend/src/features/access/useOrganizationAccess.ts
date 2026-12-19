import { computed, ref } from 'vue'
import { accessFailureMessage } from './accessErrors.ts'

export function useOrganizationAccess(getCsrf: () => Promise<Record<string, string>>, changed: () => void) {
  const organizations = ref<any[]>([])
  const organizationId = ref('')
  const organization = computed(() => organizations.value.find(row => String(row.id) === organizationId.value && row.can_manage))
  const members = ref<any[]>([])
  const organizationPage = ref(1)
  const organizationNext = ref(false)
  const memberPage = ref(1)
  const memberNext = ref(false)
  const policyVersion = ref(0)
  const busy = ref(false)
  const error = ref('')
  const notice = ref('')
  const member = ref({ subject_id: 0, role: 'reader', clearance: 1, expires_at: '', reason: '', expected_version: 0 })
  const creation = ref({ name: '', security_level: 1, manager_id: 0, security_id: 0, allow_access_requests: false, reason: '' })
  const revokeReason = ref('')
  let epoch = 0
  let memberEpoch = 0

  function clear() {
    epoch++; memberEpoch++; organizations.value = []; members.value = []
    organizationId.value = ''; policyVersion.value = 0; busy.value = false
    resetMember(); creation.value = { name: '', security_level: 1, manager_id: 0, security_id: 0, allow_access_requests: false, reason: '' }
  }

  function resetMember() {
    member.value = { subject_id: 0, role: 'reader', clearance: 1, expires_at: '', reason: '', expected_version: 0 }
  }

  async function read(url: string) {
    const response = await fetch(url, { credentials: 'same-origin' })
    if (!response.ok) throw new Error('组织数据不可用，请检查当前身份和管理范围')
    return response.json()
  }

  async function refresh() {
    const request = ++epoch
    busy.value = true; error.value = ''; organizations.value = []; members.value = []; policyVersion.value = 0
    try {
      const data = await read(`/api/organizations/?administrate=true&page=${organizationPage.value}`)
      if (request !== epoch) return
      organizations.value = data.results ?? []; organizationNext.value = Boolean(data.next)
      if (!organization.value) organizationId.value = String(organizations.value.find(row => row.can_manage)?.id ?? '')
      await loadMembers()
    } catch (failure) {
      if (request === epoch) error.value = failure instanceof Error ? failure.message : '组织加载失败'
    } finally { if (request === epoch) busy.value = false }
  }

  async function loadMembers() {
    const request = ++memberEpoch
    const scope = epoch
    members.value = []; policyVersion.value = 0; memberNext.value = false
    if (!organization.value) return
    try {
      const data = await read(`/api/organizations/${organizationId.value}/memberships/?page=${memberPage.value}`)
      if (request !== memberEpoch || scope !== epoch) return
      members.value = data.results ?? []; policyVersion.value = data.policy_version; memberNext.value = Boolean(data.next)
    } catch (failure) {
      if (request === memberEpoch && scope === epoch) error.value = failure instanceof Error ? failure.message : '组织成员加载失败'
    }
  }

  async function changeOrganization() {
    epoch++; memberPage.value = 1; resetMember(); revokeReason.value = ''
    creation.value = { name: '', security_level: 1, manager_id: 0, security_id: 0, allow_access_requests: false, reason: '' }
    await loadMembers()
  }

  async function mutate(path: string, payload: unknown, method = 'POST') {
    if (busy.value || !organization.value || !policyVersion.value) return false
    const request = epoch
    busy.value = true; error.value = ''; notice.value = ''
    try {
      const headers = await getCsrf()
      if (request !== epoch) return false
      const response = await fetch(`/api/organizations/${organizationId.value}/${path}`, {
        method, credentials: 'same-origin', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
      if (request !== epoch) return false
      if (!response.ok) throw new Error(await accessFailureMessage(response, response.status === 409 ? '组织策略已变更，请重新核对成员和任命再提交'
        : '操作未完成，请检查组织范围、独立人员、授权等级、受管身份和期限'))
      const result = await response.json()
      if (request !== epoch) return false
      notice.value = result.id ? `项目 #${result.id} 已创建` : '组织成员权限已更新'
      const refreshRequest = epoch + 1
      await refresh()
      if (epoch !== refreshRequest) return false
      changed()
      return true
    } catch (failure) {
      if (request === epoch) error.value = failure instanceof Error ? failure.message : '组织操作失败'
      return false
    } finally { if (request === epoch) busy.value = false }
  }

  function editMember(row: any) {
    if (!row.can_manage) return
    const date = row.expires_at ? new Date(row.expires_at) : null
    member.value = { subject_id: row.subject_id, role: row.role, clearance: row.clearance, reason: '',
      expected_version: policyVersion.value,
      expires_at: date ? new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16) : '' }
  }

  async function saveMember() {
    const row = member.value
    try {
      const date = row.expires_at ? new Date(row.expires_at) : null
      if (date && (!Number.isFinite(date.getTime()) || date.getTime() <= Date.now())) throw new Error('请选择未来的到期时间')
      const saved = await mutate('memberships/', { ...row, expires_at: date?.toISOString() ?? null,
        expected_version: row.expected_version || policyVersion.value })
      if (saved && member.value === row) resetMember()
    } catch (failure) { error.value = failure instanceof Error ? failure.message : '组织成员保存失败' }
  }

  async function revoke(row: any) {
    if (!row.can_manage) return
    await mutate(`memberships/${row.subject_id}/`, { expected_version: policyVersion.value, reason: revokeReason.value }, 'DELETE')
  }

  async function createProject() {
    await mutate('projects/', { ...creation.value, expected_version: policyVersion.value })
  }

  return { organizations, organizationId, organization, members, organizationPage, organizationNext,
    memberPage, memberNext, policyVersion, busy, error, notice, member, creation, revokeReason,
    clear, resetMember, refresh, loadMembers, changeOrganization, editMember, saveMember, revoke, createProject }
}
