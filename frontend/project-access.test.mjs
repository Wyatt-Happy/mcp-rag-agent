import { test } from 'node:test'
import assert from 'node:assert/strict'

test('edited library member keeps reviewed versions across refresh and a rejected save keeps input', async () => {
  const { useProjectAccess } = await import('./src/features/access/useProjectAccess.ts')
  const work = useProjectAccess(async () => ({}))
  work.selectedLibrary.value = { id: 4, can_manage_acl: true }
  work.libraryMemberPolicy.value = { library: 7, project: 3 }
  work.editLibraryMember({ subject_id: 8, role: 'reader', clearance: 1, actions: ['read'], can_manage: true })
  work.libraryMember.value.reason = 'reviewed input'
  work.libraryMemberPolicy.value = { library: 8, project: 4 }
  let payload
  globalThis.fetch = async (url, options) => { payload = JSON.parse(options.body); return { ok: false, status: 409 } }
  await work.saveLibraryMember()
  assert.equal(payload.expected_version, 7)
  assert.equal(payload.expected_project_version, 3)
  assert.equal(work.libraryMember.value.reason, 'reviewed input')
  assert.match(work.error.value, /权限已被修改/)
})

test('organization members and project creation use scoped policy and independent appointments', async () => {
  const { useOrganizationAccess } = await import('./src/features/access/useOrganizationAccess.ts')
  const calls = []
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, json: async () => url.startsWith('/api/organizations/?')
      ? { results: [{ id: 3, name: 'Org', policy_version: 4, can_manage: true }] }
      : { results: [], policy_version: 4 } }
  }
  let changed = 0
  const work = useOrganizationAccess(async () => ({}), () => { changed++ })
  await work.refresh()
  work.member.value.subject_id = 8
  work.member.value.reason = 'managed membership'
  await work.saveMember()
  const member = calls.find(call => call.url === '/api/organizations/3/memberships/' && call.options.method === 'POST')
  assert.equal(JSON.parse(member.options.body).expected_version, 4)
  work.creation.value.manager_id = 8
  work.creation.value.security_id = 9
  work.creation.value.name = 'Project'
  work.creation.value.reason = 'managed project'
  await work.createProject()
  const creation = calls.find(call => call.url === '/api/organizations/3/projects/' && call.options.method === 'POST')
  assert.equal(JSON.parse(creation.options.body).manager_id, 8)
  assert.equal(JSON.parse(creation.options.body).security_id, 9)
  assert.equal(changed, 2)
})

test('organization clear rejects late membership responses and no management control sends mutations', async () => {
  const { useOrganizationAccess } = await import('./src/features/access/useOrganizationAccess.ts')
  const work = useOrganizationAccess(async () => ({}), () => {})
  let count = 0
  globalThis.fetch = async () => { count++; throw new Error('must not call') }
  await work.createProject()
  assert.equal(count, 0)
  work.organizations.value = [{ id: 2, can_manage: true }]
  work.organizationId.value = '2'
  let deliver
  globalThis.fetch = () => new Promise(resolve => { deliver = resolve })
  const pending = work.loadMembers()
  work.clear()
  deliver({ ok: true, json: async () => ({ results: [{ username: 'secret' }], policy_version: 1 }) })
  await pending
  assert.deepEqual(work.members.value, [])
})

test('explicit library actions and revocation use the selected library and both current versions', async () => {
  const { useProjectAccess } = await import('./src/features/access/useProjectAccess.ts')
  const calls = []
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, json: async () => ({ results: [], policy_version: 7, project_policy_version: 3 }) }
  }
  const work = useProjectAccess(async () => ({ 'X-CSRFToken': 'test' }))
  work.projects.value = [{ id: 9, can_manage_libraries: true }]
  work.projectId.value = '9'
  await work.selectLibrary({ id: 4, name: 'Restricted', can_manage_acl: true })
  work.libraryMember.value = { subject_id: 8, role: 'reader', clearance: 1, actions: ['read'], expires_at: '', reason: 'grant' }
  await work.saveLibraryMember()
  const grant = calls.find(call => call.url === '/api/knowledge-bases/4/memberships/' && call.options.method === 'POST')
  const payload = JSON.parse(grant.options.body)
  assert.deepEqual(payload.actions, ['read'])
  assert.equal(payload.expected_version, 7)
  assert.equal(payload.expected_project_version, 3)
  assert.equal(payload.expires_at, null)
  await work.selectLibrary({ id: 4, can_manage_acl: true })
  await work.revokeLibraryMember({ subject_id: 8, can_manage: true })
  const revoke = calls.find(call => call.url === '/api/knowledge-bases/4/memberships/8/' && call.options.method === 'DELETE')
  assert.equal(JSON.parse(revoke.options.body).expected_version, 7)
})

test('late library member results are discarded on another selection and clear', async () => {
  const { useProjectAccess } = await import('./src/features/access/useProjectAccess.ts')
  const work = useProjectAccess(async () => ({}))
  const deliveries = []
  globalThis.fetch = () => new Promise(resolve => deliveries.push(resolve))
  const first = work.selectLibrary({ id: 1, can_manage_acl: true })
  const second = work.selectLibrary({ id: 2, can_manage: true })
  deliveries[0]({ ok: true, json: async () => ({ results: [{ username: 'old secret' }], policy_version: 9 }) })
  await first
  assert.deepEqual(work.libraryMembers.value, [])
  work.clear()
  deliveries[1]({ ok: true, json: async () => ({ results: [{ username: 'new secret' }], policy_version: 10 }) })
  await second
  assert.deepEqual(work.libraryMembers.value, [])
  assert.equal(work.selectedLibrary.value, null)
})

test('library creation stays draft and metadata updates carry both policy versions', async () => {
  const { useProjectAccess } = await import('./src/features/access/useProjectAccess.ts')
  const calls = []
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, json: async () => ({ results: [], next: null }) }
  }
  const work = useProjectAccess(async () => ({ 'X-CSRFToken': 'test' }))
  work.projects.value = [{ id: 9, can_manage_members: true, policy_version: 4 }]
  work.projectId.value = '9'
  work.libraryDraft.value.name = 'New library'
  work.libraryDraft.value.reason = 'Project documents'
  await work.createLibrary()
  const creation = calls.find(call => call.url === '/api/projects/9/knowledge-bases/' && call.options.method === 'POST')
  assert.equal(JSON.parse(creation.options.body).expected_project_version, 4)
  assert.equal(JSON.parse(creation.options.body).published, undefined)
  work.projects.value = [{ id: 9, can_manage_members: true, policy_version: 5 }]
  work.projectId.value = '9'
  work.editLibrary({ id: 2, policy_version: 3, name: 'Draft', security_level: 1,
    access_scope: 'project', published: false, can_manage: true, can_manage_acl: false })
  work.libraryEdit.value.published = true
  await work.saveLibrary()
  const update = calls.find(call => call.url === '/api/projects/9/knowledge-bases/2/' && call.options.method === 'PATCH')
  const payload = JSON.parse(update.options.body)
  assert.equal(payload.expected_version, 3)
  assert.equal(payload.expected_project_version, 5)
  assert.equal(payload.published, true)
  assert.equal(payload.security_level, undefined)
})

test('late library data is discarded on project switch and clear', async () => {
  const { useProjectAccess } = await import('./src/features/access/useProjectAccess.ts')
  const work = useProjectAccess(async () => ({}))
  let deliver
  globalThis.fetch = () => new Promise(resolve => { deliver = resolve })
  work.projects.value = [{ id: 1, can_manage_members: true }]
  work.projectId.value = '1'
  const pending = work.loadLibraries()
  work.clear()
  deliver({ ok: true, json: async () => ({ results: [{ name: 'private' }] }) })
  await pending
  assert.deepEqual(work.libraries.value, [])
})

test('project request works without a readable library and approval carries both versions', async () => {
  const { useProjectAccess } = await import('./src/features/access/useProjectAccess.ts')
  const calls = []
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, json: async () => ({ results: [], next: null, previous: null }) }
  }
  const work = useProjectAccess(async () => ({ 'X-CSRFToken': 'test' }))
  work.projectId.value = '9'
  await work.apply()
  const application = calls.find(call => call.url === '/api/projects/9/access-requests/')
  assert.equal(JSON.parse(application.options.body).action, 'read')
  assert.equal(JSON.parse(application.options.body).knowledge_base_id, null)
  await work.decide({ id: 7, policy_version: 3, project_policy_version: 8, can_approve: true }, 'approve')
  const approval = calls.find(call => call.url === '/api/access-requests/7/approve/')
  assert.equal(JSON.parse(approval.options.body).expected_version, 3)
  assert.equal(JSON.parse(approval.options.body).expected_project_version, 8)
  assert.equal(approval.options.headers['X-CSRFToken'], 'test')
})

test('project access refuses unavailable controls and clears late member results', async () => {
  const { useProjectAccess } = await import('./src/features/access/useProjectAccess.ts')
  const work = useProjectAccess(async () => ({}))
  let count = 0
  globalThis.fetch = async () => { count++; throw new Error('must not call') }
  await work.decide({ id: 7, can_approve: false }, 'approve')
  assert.equal(count, 0)
  let deliver
  globalThis.fetch = () => new Promise(resolve => { deliver = resolve })
  work.projects.value = [{ id: 1, can_manage_members: true }]
  work.projectId.value = '1'
  const pending = work.loadMembers()
  work.clear()
  deliver({ ok: true, json: async () => ({ results: [{ username: 'private' }], policy_version: 2 }) })
  await pending
  assert.deepEqual(work.members.value, [])
})
