import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useStandardGovernance } from './src/features/documents/useStandardGovernance.ts'

const hash = 'a'.repeat(64)
const standard = { standard_number: 'GB 123-2020', effective_from: '2020-01-01T00:00:00Z',
  effective_to: '2021-01-01T00:00:00Z', region_codes: ['CN'], purpose_codes: ['DESIGN'] }
const record = (changes = {}) => ({ id: 10, version_id: 4, status: 'pending', record_revision: 2,
  source_sha256: hash, source_metadata_sha256: hash, proposed_standard_sha256: hash,
  approved_metadata_sha256: '', standard, reason: 'source', decision_reason: '', revocation_reason: '',
  current: false, can_approve: true, can_reject: true, can_revoke: false, can_request_adoption: false, ...changes })
const revisions = (changes = {}) => ({ version_id: 4, knowledge_base_id: 2, source_sha256: hash,
  governance_revision: 3, source_metadata_sha256: hash, can_request: true, results: [record()], next_before: null, ...changes })
const adoptions = (changes = {}) => ({ version_id: 4, knowledge_base_id: 2, source_sha256: hash,
  can_request: true, request_projects: [{ id: 8, name: '管线项目' }], results: [], next_before: null, ...changes })
const reply = value => ({ ok: true, status: 200, json: async () => value })
const setup = () => useStandardGovernance(async () => ({ 'X-CSRFToken': 'synthetic' }))
function install(history = revisions(), adoptionHistory = adoptions(), posts = reply(record())) {
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options })
    if (options.method === 'POST') return posts
    return reply(url.includes('standard-adoptions') ? adoptionHistory : history)
  }
  return calls
}

test('proposal and independent decision use source/record revisions and csrf; reload after mutation', async () => {
  const calls = install(); const form = setup(); await form.open(4, 2, hash)
  await form.propose(standard, ' propose ')
  const proposal = calls.find(call => call.options.method === 'POST')
  assert.equal(proposal.url, '/api/documents/versions/4/standard-governance/')
  assert.deepEqual(JSON.parse(proposal.options.body), { expected_revision: 3, standard, reason: 'propose' })
  assert.equal(proposal.options.headers['X-CSRFToken'], 'synthetic')
  await form.decide('standard-governance', form.revisions.value.results[0], 'approve', ' reviewed ')
  const decisions = calls.filter(call => call.options.method === 'POST')
  assert.equal(decisions[1].url, '/api/documents/standard-governance/10/approve/')
  assert.deepEqual(JSON.parse(decisions[1].options.body), { expected_revision: 2, reason: 'reviewed' })
  assert.equal(form.saved.value, true)
})

test('missing capability never creates controls or issues writes, forged record cannot select actions', async () => {
  const calls = install(revisions({ can_request: undefined, results: [record({ can_approve: undefined })] }))
  const form = setup(); await form.open(4, 2, hash)
  await form.propose(standard, 'source')
  await form.decide('standard-governance', record(), 'approve', 'source')
  await form.decide('standard-governance', form.revisions.value.results[0], 'approve', 'source')
  assert.equal(calls.length, 2)
  assert.match(form.error.value, /权限|重新加载/)
})

test('obsolete adoption binds a current approved record and server-provided project and scope', async () => {
  const current = record({ status: 'approved', current: true, approved_metadata_sha256: hash, can_request_adoption: true })
  const calls = install(revisions({ results: [current] }), adoptions(), reply({ id: 11, version_id: 4 }))
  const form = setup(); await form.open(4, 2, hash)
  const payload = { standard_revision_id: 10, project_id: 8, purpose_code: 'DESIGN', region_code: 'CN',
    valid_from: '2026-01-01T00:00:00Z', valid_to: '2027-01-01T00:00:00Z', reason: 'project basis' }
  await form.adopt({ ...payload, project_id: 99 })
  await form.adopt({ ...payload, region_code: 'OTHER' })
  assert.equal(calls.length, 2)
  await form.adopt(payload)
  const posted = calls.find(call => call.options.method === 'POST')
  assert.deepEqual(JSON.parse(posted.options.body), payload)
  assert.equal(posted.url, '/api/documents/versions/4/standard-adoptions/')
})

test('revision/scope conflict and uncertain write clear old actions and require a reload', async () => {
  for (const status of [401, 403, 404, 409, 503]) {
    const calls = install(revisions(), adoptions(), { ok: false, status })
    const form = setup(); await form.open(4, 2, hash)
    await form.propose(standard, 'source')
    assert.equal(form.revisions.value, null); assert.equal(form.adoptions.value, null)
    assert.ok(form.error.value); assert.equal(form.saved.value, false)
    await form.propose(standard, 'source')
    assert.equal(calls.filter(call => call.options.method === 'POST').length, 1)
  }
})

test('late version responses and csrf waiting writes cannot cross immutable selection', async () => {
  const pending = []
  globalThis.fetch = (url, options) => new Promise(resolve => pending.push({ url, options, resolve }))
  let finishCsrf
  const form = useStandardGovernance(() => new Promise(resolve => { finishCsrf = resolve }))
  const old = form.open(4, 2, hash); const next = form.open(5, 3, hash)
  assert.equal(pending[0].options.signal.aborted, true)
  pending[2].resolve(reply(revisions({ version_id: 5, knowledge_base_id: 3, results: [] })))
  pending[3].resolve(reply(adoptions({ version_id: 5, knowledge_base_id: 3 }))); await next
  pending[0].resolve(reply(revisions())); pending[1].resolve(reply(adoptions())); await old
  assert.equal(form.revisions.value.version_id, 5)
  const write = form.propose(standard, 'source'); form.close(); finishCsrf({}); await write
  assert.equal(pending.length, 4); assert.equal(form.revisions.value, null)
})

test('source hash, library, record version, cursor and duplicate codes are checked', async () => {
  for (const change of [{ source_sha256: 'b'.repeat(64) }, { knowledge_base_id: 9 },
    { results: [record({ version_id: 9 })] }, { next_before: 0 }]) {
    install(revisions(change)); const form = setup(); await form.open(4, 2, hash)
    assert.equal(form.revisions.value, null); assert.ok(form.error.value)
  }
  const calls = install(); const form = setup(); await form.open(4, 2, hash)
  await form.propose({ ...standard, region_codes: ['CN', 'CN'] }, 'source')
  await form.propose({ ...standard, effective_from: '2020-01-01' }, 'source')
  assert.equal(calls.length, 2)
})

test('initial governance denial permits reader adoption history but never proposal', async () => {
  globalThis.fetch = async url => url.includes('standard-governance')
    ? { ok: false, status: 404 } : reply(adoptions({ can_request: false, request_projects: [] }))
  const form = setup(); await form.open(4, 2, hash)
  assert.equal(form.revisions.value, null); assert.ok(form.adoptions.value); assert.equal(form.error.value, '')
})

test('server-provided options allow target-project upload without source governance access', async () => {
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options })
    if (options.method === 'POST') return reply({})
    return url.includes('standard-governance') ? { ok: false, status: 404 }
      : reply(adoptions({ available_standard_revisions: [{ id: 10, source_sha256: hash, approved_metadata_sha256: hash, standard }] }))
  }
  const form = setup(); await form.open(4, 2, hash)
  await form.adopt({ standard_revision_id: 10, project_id: 8, purpose_code: 'DESIGN', region_code: 'CN',
    valid_from: '2026-01-01T00:00:00Z', valid_to: '2027-01-01T00:00:00Z', reason: 'project basis' })
  assert.equal(calls.filter(call => call.options.method === 'POST').length, 1)
  assert.equal(form.saved.value, true)
  install(revisions(), adoptions({ available_standard_revisions: [{ id: 10, source_sha256: 'b'.repeat(64), approved_metadata_sha256: hash, standard }] }))
  await form.refresh(); assert.equal(form.adoptions.value, null); assert.ok(form.error.value)
})

test('bounded history pages send only returned cursors and decisions on adoption use its revision', async () => {
  const adoptionRecord = record({ id: 12, standard: undefined, standard_revision_id: 10, project_id: 8,
    purpose_code: 'DESIGN', region_code: 'CN', valid_from: '2026-01-01T00:00:00Z', valid_to: '2027-01-01T00:00:00Z' })
  const calls = install(revisions({ next_before: 10 }), adoptions({ results: [adoptionRecord] }))
  const form = setup(); await form.open(4, 2, hash)
  await form.refresh({ domain: 'standard-governance', cursor: 99 }); assert.equal(calls.length, 2)
  await form.refresh({ domain: 'standard-governance', cursor: 10 })
  assert.ok(calls.some(call => call.url === '/api/documents/versions/4/standard-governance/?before=10'))
  await form.decide('standard-adoptions', form.adoptions.value.results[0], 'approve', 'independent review')
  const posted = calls.find(call => call.options.method === 'POST')
  assert.equal(posted.url, '/api/documents/standard-adoptions/12/approve/')
  assert.deepEqual(JSON.parse(posted.options.body), { expected_revision: 2, reason: 'independent review' })
})

test('proposal snapshot freezes mutable fields before csrf and invalid input clears successful status', async () => {
  let finishCsrf
  const calls = install()
  const form = useStandardGovernance(() => new Promise(resolve => { finishCsrf = resolve }))
  await form.open(4, 2, hash)
  const selected = { ...standard, region_codes: ['CN'] }
  const posting = form.propose(selected, 'source')
  selected.region_codes.push('OTHER'); finishCsrf({}); await posting
  assert.deepEqual(JSON.parse(calls.find(call => call.options.method === 'POST').options.body).standard.region_codes, ['CN'])
  assert.equal(form.saved.value, true)
  await form.propose(standard, '')
  assert.equal(form.saved.value, false); assert.ok(form.error.value)
})

test('mutation reload cannot report success after the document closes or switches version', async () => {
  for (const switchVersion of [false, true]) {
    install()
    const form = setup(); await form.open(4, 2, hash)
    const pending = []
    globalThis.fetch = async (url, options) => options.method === 'POST' ? reply({})
      : new Promise(resolve => pending.push({ url, options, resolve }))
    const posting = form.propose(standard, 'source')
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(pending.length, 2)
    form.close()
    if (switchVersion) {
      install(revisions({ version_id: 5, knowledge_base_id: 3, results: [] }),
        adoptions({ version_id: 5, knowledge_base_id: 3 }))
      await form.open(5, 3, hash)
    }
    assert.equal(pending[0].options.signal.aborted, true)
    pending[0].resolve(reply(revisions())); pending[1].resolve(reply(adoptions()))
    await posting
    assert.equal(form.saved.value, false, switchVersion ? 'old write must not report success in new version' : 'closed form must stay cleared')
    assert.equal(form.revisions.value?.version_id ?? null, switchVersion ? 5 : null)
  }
})
