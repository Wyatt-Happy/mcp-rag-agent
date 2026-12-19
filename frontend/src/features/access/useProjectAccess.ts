import { computed, ref } from 'vue'
import { accessFailureMessage } from './accessErrors.ts'

export const accessActions: Record<string, string> = {
  read: '查询', upload: '上传', review: '审核', download: '下载', export: '导出许可',
  manage: '管理', manage_acl: '授权管理', operate: '运维',
}
export const accessRoles: Record<string, string> = {
  reader: '查询者', uploader: '上传者', reviewer: '资料审核者', manager: '管理员',
  security: '安全管理员', operations: '运维人员',
}
export const roleActions: Record<string, string[]> = {
  reader: ['read', 'download', 'export'], uploader: ['read', 'upload', 'download', 'export'],
  reviewer: ['read', 'review', 'download', 'export'], manager: ['read', 'upload', 'download', 'export', 'manage'],
  security: ['manage_acl'], operations: ['operate'],
}

export function useProjectAccess(getCsrf: () => Promise<Record<string, string>>) {
  const projects = ref<any[]>([])
  const requests = ref<any[]>([])
  const members = ref<any[]>([])
  const libraries = ref<any[]>([])
  const libraryPage = ref(1)
  const libraryNext = ref(false)
  const libraryDraft = ref({ name: '', security_level: 1, reason: '' })
  const libraryEdit = ref<any>(null)
  const selectedLibrary = ref<any>(null)
  const libraryMembers = ref<any[]>([])
  const libraryMemberPage = ref(1)
  const libraryMemberNext = ref(false)
  const libraryMemberPolicy = ref({ library: 0, project: 0 })
  const libraryMemberEditPolicy = ref({ library: 0, project: 0 })
  const libraryMember = ref({ subject_id: 0, role: 'reader', clearance: 1, actions: ['read'], expires_at: '', reason: '' })
  const projectId = ref('')
  const project = computed(() => projects.value.find(row => String(row.id) === projectId.value))
  const busy = ref(false)
  const error = ref('')
  const notice = ref('')
  const projectPage = ref(1)
  const requestPage = ref(1)
  const memberPage = ref(1)
  const projectNext = ref(false)
  const requestNext = ref(false)
  const memberNext = ref(false)
  const policyVersion = ref(0)
  const application = ref({ action: 'read', requested_role: 'reader', clearance: 1, expires_at: '', reason: '' })
  const member = ref({ subject_id: 0, role: 'reader', clearance: 1, actions: ['read'], expires_at: '', reason: '' })
  const decisionReason = ref('')
  let epoch = 0
  let memberEpoch = 0
  let libraryEpoch = 0
  let libraryMemberEpoch = 0

  function clearLibraryMembers() {
    libraryMemberEpoch++; selectedLibrary.value = null; libraryMembers.value = []
    libraryMemberPolicy.value = { library: 0, project: 0 }; libraryMemberNext.value = false
    newLibraryMember()
  }

  function newLibraryMember() {
    libraryMemberEditPolicy.value = { library: 0, project: 0 }
    libraryMember.value = { subject_id: 0, role: 'reader', clearance: 1, actions: ['read'], expires_at: '', reason: '' }
  }

  function clear() {
    epoch++; memberEpoch++; libraryEpoch++; projects.value = []; requests.value = []; members.value = []
    libraries.value = []; libraryEdit.value = null
    clearLibraryMembers()
    projectId.value = ''; policyVersion.value = 0; busy.value = false
  }

  async function read(url: string) {
    const response = await fetch(url, { credentials: 'same-origin' })
    if (!response.ok) throw new Error('数据不可用，请检查登录和当前项目权限')
    return response.json()
  }

  async function refresh() {
    const request = ++epoch
    busy.value = true; error.value = ''; projects.value = []; requests.value = []; members.value = []; libraries.value = []
    try {
      const [directory, applications] = await Promise.all([
        read(`/api/projects/?page=${projectPage.value}`), read(`/api/access-requests/?page=${requestPage.value}`),
      ])
      if (request !== epoch) return
      projects.value = directory.results ?? []; projectNext.value = Boolean(directory.next)
      requests.value = applications.results ?? []; requestNext.value = Boolean(applications.next)
      if (!project.value) projectId.value = String(projects.value[0]?.id ?? '')
      await Promise.all([loadMembers(), loadLibraries()])
    } catch (failure) {
      if (request === epoch) error.value = failure instanceof Error ? failure.message : '加载失败'
    } finally { if (request === epoch) busy.value = false }
  }

  async function loadMembers() {
    const request = ++memberEpoch
    const scope = epoch
    members.value = []; policyVersion.value = 0
    if (!project.value?.can_manage_members) return
    try {
      const data = await read(`/api/projects/${projectId.value}/memberships/?page=${memberPage.value}`)
      if (request !== memberEpoch || scope !== epoch) return
      members.value = data.results ?? []; policyVersion.value = data.policy_version
      memberNext.value = Boolean(data.next)
    } catch (failure) {
      if (request === memberEpoch && scope === epoch) error.value = failure instanceof Error ? failure.message : '成员加载失败'
    }
  }

  async function changeProject() {
    epoch++; libraryEdit.value = null; libraryPage.value = 1
    clearLibraryMembers()
    memberPage.value = 1
    member.value = { subject_id: 0, role: 'reader', clearance: 1, actions: ['read'], expires_at: '', reason: '' }
    await Promise.all([loadMembers(), loadLibraries()])
  }

  async function loadLibraries() {
    const request = ++libraryEpoch
    const scope = epoch
    libraries.value = []; libraryNext.value = false
    if (!project.value?.can_manage_members && !project.value?.can_manage_libraries) { clearLibraryMembers(); return }
    try {
      const data = await read(`/api/projects/${projectId.value}/knowledge-bases/?page=${libraryPage.value}`)
      if (request !== libraryEpoch || scope !== epoch) return
      libraries.value = data.results ?? []; libraryNext.value = Boolean(data.next)
      if (selectedLibrary.value) {
        const row = libraries.value.find(row => row.id === selectedLibrary.value.id)
        if (row) { selectedLibrary.value = row; await loadLibraryMembers() }
        else clearLibraryMembers()
      }
    } catch (failure) {
      if (request === libraryEpoch && scope === epoch) {
        clearLibraryMembers(); error.value = failure instanceof Error ? failure.message : '知识库加载失败'
      }
    }
  }

  async function selectLibrary(row: any) {
    if (busy.value || !row.can_manage && !row.can_manage_acl) return
    clearLibraryMembers(); selectedLibrary.value = row; libraryMemberPage.value = 1
    await loadLibraryMembers()
  }

  async function loadLibraryMembers() {
    const row = selectedLibrary.value
    const request = ++libraryMemberEpoch
    const scope = epoch
    libraryMembers.value = []; libraryMemberPolicy.value = { library: 0, project: 0 }; libraryMemberNext.value = false
    if (!row) return
    try {
      const data = await read(`/api/knowledge-bases/${row.id}/memberships/?page=${libraryMemberPage.value}`)
      if (request !== libraryMemberEpoch || scope !== epoch || selectedLibrary.value?.id !== row.id) return
      libraryMembers.value = data.results ?? []; libraryMemberNext.value = Boolean(data.next)
      libraryMemberPolicy.value = { library: data.policy_version, project: data.project_policy_version }
    } catch (failure) {
      if (request === libraryMemberEpoch && scope === epoch) {
        clearLibraryMembers(); error.value = failure instanceof Error ? failure.message : '库授权加载失败'
      }
    }
  }

  function editLibraryMember(row: any) {
    if (!row.can_manage) return
    libraryMemberEditPolicy.value = { ...libraryMemberPolicy.value }
    const date = row.expires_at ? new Date(row.expires_at) : null
    libraryMember.value = { subject_id: row.subject_id, role: row.role, clearance: row.clearance,
      actions: [...row.actions], expires_at: date ? new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16) : '', reason: '' }
  }

  async function saveLibraryMember() {
    if (!selectedLibrary.value || !libraryMemberPolicy.value.library) return
    const row = libraryMember.value
    try {
      const saved = await mutate(`/api/knowledge-bases/${selectedLibrary.value.id}/memberships/`, {
        ...row, expires_at: expiry(row.expires_at),
        expected_version: libraryMemberEditPolicy.value.library || libraryMemberPolicy.value.library,
        expected_project_version: libraryMemberEditPolicy.value.project || libraryMemberPolicy.value.project,
      })
      if (saved && libraryMember.value === row) newLibraryMember()
    } catch (failure) { error.value = failure instanceof Error ? failure.message : '库授权保存失败' }
  }

  async function revokeLibraryMember(row: any) {
    if (!selectedLibrary.value || !row.can_manage || !libraryMemberPolicy.value.library) return
    await mutate(`/api/knowledge-bases/${selectedLibrary.value.id}/memberships/${row.subject_id}/`, {
      expected_version: libraryMemberPolicy.value.library, expected_project_version: libraryMemberPolicy.value.project,
      reason: decisionReason.value,
    }, 'DELETE')
  }

  async function createLibrary() {
    if (!project.value?.can_manage_members) return
    await mutate(`/api/projects/${projectId.value}/knowledge-bases/`, {
      ...libraryDraft.value, expected_project_version: project.value.policy_version,
    })
  }

  function editLibrary(row: any) {
    if (!row.can_manage && !row.can_manage_acl) return
    libraryEdit.value = { ...row, reason: '' }
  }

  async function saveLibrary() {
    const row = libraryEdit.value
    if (!row || !project.value) return
    const payload: Record<string, unknown> = {
      expected_version: row.policy_version, expected_project_version: project.value.policy_version, reason: row.reason,
    }
    if (row.can_manage) Object.assign(payload, { name: row.name, published: row.published })
    if (row.can_manage_acl) Object.assign(payload, { security_level: row.security_level, access_scope: row.access_scope })
    const saved = await mutate(`/api/projects/${projectId.value}/knowledge-bases/${row.id}/`, payload, 'PATCH')
    if (saved && libraryEdit.value === row) libraryEdit.value = null
  }

  async function mutate(url: string, payload: unknown, method = 'POST') {
    if (busy.value) return
    const request = epoch
    busy.value = true; error.value = ''; notice.value = ''
    try {
      const headers = await getCsrf()
      if (request !== epoch) return
      const response = await fetch(url, { method, credentials: 'same-origin',
        headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
      if (request !== epoch) return
      if (!response.ok) throw new Error(await accessFailureMessage(response, response.status === 409
        ? '权限已被修改，请刷新后重新核对再提交' : '操作未完成，请检查权限、角色与动作、期限或成员所属组织'))
      notice.value = '操作已完成'
      await refresh()
      return true
    } catch (failure) {
      if (request === epoch) error.value = failure instanceof Error ? failure.message : '操作失败'
      return false
    } finally { if (request === epoch) busy.value = false }
  }

  function expiry(value: string) {
    if (!value) return null
    const date = new Date(value)
    if (!Number.isFinite(date.getTime()) || date.getTime() <= Date.now()) throw new Error('请选择未来的到期时间')
    return date.toISOString()
  }

  async function apply() {
    if (!projectId.value) return
    try {
      await mutate(`/api/projects/${projectId.value}/access-requests/`, {
        ...application.value, knowledge_base_id: null, expires_at: expiry(application.value.expires_at),
      })
    } catch (failure) { error.value = failure instanceof Error ? failure.message : '申请失败' }
  }

  async function decide(row: any, action: 'approve' | 'reject' | 'cancel') {
    if (!row[`can_${action}`]) return
    await mutate(`/api/access-requests/${row.id}/${action}/`, {
      expected_version: row.policy_version, expected_project_version: row.project_policy_version,
      reason: decisionReason.value,
    })
  }

  function editMember(row: any) {
    if (!row.can_manage) return
    const date = row.expires_at ? new Date(row.expires_at) : null
    member.value = { subject_id: row.subject_id, role: row.role, clearance: row.clearance,
      actions: [...row.actions], expires_at: date ? new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16) : '', reason: '' }
  }

  async function saveMember() {
    if (!project.value?.can_manage_members || !policyVersion.value) return
    try {
      await mutate(`/api/projects/${projectId.value}/memberships/`, { ...member.value,
        expires_at: expiry(member.value.expires_at), expected_version: policyVersion.value })
    } catch (failure) { error.value = failure instanceof Error ? failure.message : '保存失败' }
  }

  async function revoke(row: any) {
    if (!row.can_manage || !policyVersion.value) return
    await mutate(`/api/projects/${projectId.value}/memberships/${row.subject_id}/`, {
      expected_version: policyVersion.value, reason: decisionReason.value,
    }, 'DELETE')
  }

  return { projects, requests, members, libraries, libraryPage, libraryNext, libraryDraft, libraryEdit,
    selectedLibrary, libraryMembers, libraryMemberPage, libraryMemberNext, libraryMember,
    libraryMemberPolicy, selectLibrary, loadLibraryMembers, editLibraryMember, saveLibraryMember, revokeLibraryMember,
    newLibraryMember,
    loadLibraries, createLibrary, editLibrary, saveLibrary, projectId, project, busy, error, notice, application, member,
    projectPage, requestPage, memberPage, projectNext, requestNext, memberNext, policyVersion, decisionReason,
    refresh, loadMembers, changeProject, apply, decide, editMember, saveMember, revoke, clear }
}
