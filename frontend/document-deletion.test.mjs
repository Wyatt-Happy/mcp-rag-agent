import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useDocumentDeletion } from './src/features/documents/useDocumentDeletion.ts'

const governance = (version = 4, library = 2) => ({ version_id: version, knowledge_base_id: library,
  governance_revision: 3, can_request_deletion: true, legal_hold: false, retention_until: null })
const record = (status = 'pending') => ({ id: 1, version_id: 4, knowledge_base_id: 2, status,
  requested_revision: 3, governance_revision: 3, can_reapprove: false,
  blocked_reason: '', remaining_asset_groups: [], core_purged_at: null })
const emptyDeletion = (version = 4, library = 2) => ({ version_id: version, knowledge_base_id: library,
  governance_revision: 3, deletion: null })

test('explicit deletion binds the selected immutable version, scope, revision and csrf', async () => {
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options })
    if (url.includes('governance')) return { ok: true, json: async () => governance() }
    return options.method === 'POST' ? { ok: true, json: async () => record() }
      : { ok: true, json: async () => emptyDeletion() }
  }
  let cleared = 0
  const form = useDocumentDeletion(async () => ({ 'X-CSRFToken': 'synthetic' }), () => { cleared += 1 })
  await form.open(4, 2)
  await form.request(' explicit disposal ', true)
  const write = calls.find(call => call.options.method === 'POST')
  assert.equal(write.url, '/api/documents/versions/4/deletion/?knowledge_base_id=2')
  assert.equal(write.options.headers['X-CSRFToken'], 'synthetic')
  assert.deepEqual(JSON.parse(write.options.body), { expected_revision: 3, reason: 'explicit disposal' })
  assert.equal(form.record.value.status, 'pending')
  assert.equal(cleared, 2)
})

test('holds, missing confirmation and read-only security authority cannot submit deletion', async () => {
  let writes = 0
  let state = governance()
  globalThis.fetch = async (url, options) => {
    if (options.method === 'POST') writes += 1
    return url.includes('governance') ? { ok: true, json: async () => state }
      : { ok: true, json: async () => emptyDeletion() }
  }
  const form = useDocumentDeletion(async () => ({}), () => {})
  await form.open(4, 2); await form.request('disposal', false)
  state = { ...governance(), legal_hold: true }
  await form.refresh(); await form.request('disposal', true)
  state = { ...governance(), can_request_deletion: false }
  await form.refresh(); await form.request('disposal', true)
  assert.equal(writes, 0)
})

test('closing while csrf is pending cancels the write and clears version state', async () => {
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push(options)
    return url.includes('governance') ? { ok: true, json: async () => governance() }
      : { ok: true, json: async () => emptyDeletion() }
  }
  let resolveCsrf
  const form = useDocumentDeletion(() => new Promise(resolve => { resolveCsrf = resolve }), () => {})
  await form.open(4, 2)
  const pending = form.request('disposal', true)
  form.close(); resolveCsrf({}); await pending
  assert.equal(calls.length, 2)
  assert.equal(form.record.value, null)
  assert.equal(form.governance.value, null)
})

test('conflict clears authorization until reload and unknown server status is rejected', async () => {
  let invalidStatus = false
  globalThis.fetch = async (url, options) => {
    if (options.method === 'POST') return { ok: false, status: 409 }
    return url.includes('governance') ? { ok: true, json: async () => governance() }
      : invalidStatus ? { ok: true, json: async () => record('all_deleted') }
        : { ok: true, json: async () => emptyDeletion() }
  }
  const form = useDocumentDeletion(async () => ({}), () => {})
  await form.open(4, 2); await form.request('disposal', true)
  assert.equal(form.governance.value, null)
  assert.match(form.error.value, /重新加载/)
  invalidStatus = true
  await form.refresh()
  assert.equal(form.record.value, null)
  assert.equal(form.governance.value, null)
  assert.match(form.error.value, /状态/)
})

test('revoked governance clears displayed content and exposes a safe reload error', async () => {
  let revoked = false
  globalThis.fetch = async (url) => revoked ? { ok: false, status: 404 }
    : url.includes('governance') ? { ok: true, json: async () => governance() }
      : { ok: true, json: async () => emptyDeletion() }
  let cleared = 0
  const form = useDocumentDeletion(async () => ({}), () => { cleared += 1 })
  await form.open(4, 2)
  revoked = true
  await form.refresh()
  assert.equal(form.governance.value, null)
  assert.equal(form.record.value, null)
  assert.equal(cleared, 1)
  assert.match(form.error.value, /权限.*重新加载/)
})

test('late deletion response from another selected version cannot clear the current content', async () => {
  let finishOld
  let cleared = 0
  globalThis.fetch = async (url) => {
    if (url.includes('/4/governance')) return { ok: true, json: async () => governance() }
    if (url.includes('/4/deletion')) return new Promise(resolve => { finishOld = resolve })
    return url.includes('governance') ? { ok: true, json: async () => governance(5, 3) }
      : { ok: true, json: async () => emptyDeletion(5, 3) }
  }
  const form = useDocumentDeletion(async () => ({}), () => { cleared += 1 })
  const old = form.open(4, 2)
  while (!finishOld) await new Promise(resolve => setImmediate(resolve))
  await form.open(5, 3)
  finishOld({ ok: true, json: async () => record() })
  await old
  assert.equal(form.governance.value.version_id, 5)
  assert.equal(form.governance.value.knowledge_base_id, 3)
  assert.equal(form.record.value, null)
  assert.equal(cleared, 0)
  assert.equal(form.busy.value, false)
})
