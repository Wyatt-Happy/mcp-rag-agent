import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useDocumentGovernance } from './src/features/documents/useDocumentGovernance.ts'

const record = (version = 4, library = 2, revision = 1) => ({ version_id: version, knowledge_base_id: library,
  governance_revision: revision, retention_until: null, legal_hold: false, legal_hold_reason: '',
  legal_hold_set_by: null, legal_hold_set_at: null, can_change_legal_hold: false })

test('retention save binds immutable version, scope, current revision and csrf', async () => {
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options }); return { ok: true, json: async () => record(4, 2, calls.length) }
  }
  const form = useDocumentGovernance(async () => ({ 'X-CSRFToken': 'synthetic' }))
  await form.open(4, 2)
  await form.save('2027-01-01T00:00:00Z', false, ' source retention ')
  assert.equal(calls[1].url, '/api/documents/versions/4/governance/?knowledge_base_id=2')
  assert.equal(calls[1].options.headers['X-CSRFToken'], 'synthetic')
  assert.deepEqual(JSON.parse(calls[1].options.body), { expected_revision: 1,
    retention_until: '2027-01-01T00:00:00Z', legal_hold: false, reason: 'source retention' })
  assert.equal(form.data.value.governance_revision, 2)
  assert.equal(form.saved.value, true)
})

test('late responses cannot cross selected versions and close cancels csrf-pending writes', async () => {
  const pending = []
  globalThis.fetch = (url, options) => new Promise(resolve => pending.push({ url, options, resolve }))
  let resolveCsrf
  const form = useDocumentGovernance(() => new Promise(resolve => { resolveCsrf = resolve }))
  const old = form.open(4, 2)
  const current = form.open(5, 3)
  assert.equal(pending[0].options.signal.aborted, true)
  pending[1].resolve({ ok: true, json: async () => record(5, 3) }); await current
  pending[0].resolve({ ok: true, json: async () => record() }); await old
  assert.equal(form.data.value.version_id, 5)
  const saving = form.save(null, false, '')
  form.close(); resolveCsrf({ 'X-CSRFToken': 'synthetic' }); await saving
  assert.equal(pending.length, 2)
  assert.equal(form.data.value, null)
  assert.equal(form.busy.value, false)
})

test('conflict clears stale governance and requires reload before any subsequent write', async () => {
  let calls = 0
  globalThis.fetch = async (_url, options) => {
    calls += 1
    return options.method === 'PUT' ? { ok: false, status: 409 } : { ok: true, json: async () => record() }
  }
  const form = useDocumentGovernance(async () => ({}))
  await form.open(4, 2); await form.save(null, false, '')
  assert.equal(form.data.value, null)
  assert.match(form.error.value, /已被修改/)
  await form.save(null, false, '')
  assert.equal(calls, 2)
  await form.refresh()
  assert.equal(form.data.value.version_id, 4)
})

test('reader has no governance controls; mismatched scope and revoked save clear records', async () => {
  const form = useDocumentGovernance(async () => ({}))
  globalThis.fetch = async () => ({ ok: false, status: 404 })
  await form.open(4, 2)
  assert.equal(form.data.value, null); assert.equal(form.error.value, '')
  globalThis.fetch = async () => ({ ok: true, json: async () => record(4, 9) })
  await form.refresh()
  assert.equal(form.data.value, null); assert.ok(form.error.value)
  globalThis.fetch = async () => ({ ok: true, json: async () => record() })
  await form.refresh()
  globalThis.fetch = async () => ({ ok: false, status: 403 })
  await form.save(null, false, '')
  assert.equal(form.data.value, null); assert.match(form.error.value, /权限已变化/)
})

test('security hold needs reason and held manager cannot change retention', async () => {
  let writes = 0
  globalThis.fetch = async (_url, options) => {
    if (options.method === 'PUT') writes += 1
    return { ok: true, json: async () => ({ ...record(), legal_hold: true }) }
  }
  const form = useDocumentGovernance(async () => ({}))
  await form.open(4, 2)
  await form.save(null, true, 'case')
  assert.equal(writes, 0); assert.match(form.error.value, /安全管理员/)
  form.data.value.can_change_legal_hold = true
  await form.save(null, false, '')
  assert.equal(writes, 0); assert.match(form.error.value, /说明/)
})

test('invalid release after a successful hold does not retain a misleading success status', async () => {
  let writes = 0
  globalThis.fetch = async (_url, options) => {
    if (options.method === 'PUT') writes += 1
    return { ok: true, json: async () => ({ ...record(), legal_hold: true, can_change_legal_hold: true }) }
  }
  const form = useDocumentGovernance(async () => ({}))
  await form.open(4, 2)
  await form.save(null, true, 'case')
  assert.equal(form.saved.value, true)
  await form.save(null, false, '')
  assert.equal(writes, 1)
  assert.equal(form.saved.value, false)
  assert.match(form.error.value, /说明/)
})

test('purged source governance is read-only and cannot issue a new retention write', async () => {
  let calls = 0
  globalThis.fetch = async () => {
    calls += 1
    return { ok: true, json: async () => ({ ...record(), governance_locked: true }) }
  }
  const form = useDocumentGovernance(async () => ({}))
  await form.open(4, 2)
  await form.save(null, false, '')
  assert.equal(calls, 1)
  assert.match(form.error.value, /只读/)
})
