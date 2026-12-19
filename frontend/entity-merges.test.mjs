import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useEntityMerges } from './src/features/knowledgeGraph/useEntityMerges.ts'

const row = { id: 5, source: { id: 1, name: 'A', type: 'equipment' }, target: { id: 2, name: 'B', type: 'equipment' },
  evidence: { version_id: 3, document_name: 'source.pdf', version: 1, locator: { page: 2 } },
  merge_id: null, merge_status: 'unmerged', can_merge: true, can_revoke: false }
const ok = (data) => ({ ok: true, json: async () => data })

test('merge needs explicit selection and confirmation and sends frozen evidence with csrf', async () => {
  const calls = []; let cleared = 0
  globalThis.fetch = async (url, options) => { calls.push({ url, ...options }); return ok({ results: [row], has_next: false }) }
  const work = useEntityMerges(async () => ({ 'X-CSRFToken': 'synthetic' }), () => cleared++)
  work.setScope('7'); await work.refresh(); await work.confirm()
  assert.equal(calls.length, 1)
  work.prepare(work.rows.value[0], 'merge'); assert.equal(calls.length, 1)
  await work.confirm()
  const post = calls.find(call => call.method === 'POST')
  assert.deepEqual(JSON.parse(post.body), { source_id: 1, target_id: 2, evidence_id: 5 })
  assert.equal(post.headers['X-CSRFToken'], 'synthetic')
  assert.equal(cleared, 1); assert.equal(work.selected.value, null)
})

test('read-only rows cannot prepare mutations and revoked state sends exact merge id', async () => {
  const calls = []
  let record = { ...row, can_merge: false }
  globalThis.fetch = async (url, options) => { calls.push({ url, ...options }); return ok({ results: [record] }) }
  const work = useEntityMerges(async () => ({}), () => {})
  work.setScope('7'); await work.refresh(); work.prepare(work.rows.value[0], 'merge'); await work.confirm()
  assert.equal(calls.length, 1)
  record = { ...row, merge_id: 8, can_merge: false, can_revoke: true, merge_status: 'confirmed' }
  await work.refresh(); work.prepare(work.rows.value[0], 'revoke'); await work.confirm()
  assert.equal(calls.find(call => call.method === 'POST').url, '/api/entities/merges/8/revoke/')
})

test('scope change during csrf cancels mutation and old reads cannot repopulate data', async () => {
  let resolveCsrf; let resolveRead; const calls = []
  globalThis.fetch = async (url, options) => { calls.push(options); return ok({ results: [row] }) }
  const work = useEntityMerges(() => new Promise(resolve => { resolveCsrf = resolve }), () => {})
  work.setScope('7'); await work.refresh(); work.prepare(work.rows.value[0], 'merge')
  const post = work.confirm(); work.setScope('8'); resolveCsrf({}); await post
  assert.equal(calls.length, 1); assert.deepEqual(work.rows.value, [])
  globalThis.fetch = () => new Promise(resolve => { resolveRead = resolve })
  const read = work.refresh(); work.setScope('9'); resolveRead(ok({ results: [row] })); await read
  assert.deepEqual(work.rows.value, []); assert.equal(work.selected.value, null)
})

test('revocation or unknown mutation result clears graph, selection and rows without retry', async () => {
  let fail = false; let cleared = 0; let writes = 0
  globalThis.fetch = async (url, options) => {
    if (options.method === 'POST') { writes++; throw new Error('连接中断，请刷新核对') }
    return fail ? { ok: false, status: 404 } : ok({ results: [row] })
  }
  const work = useEntityMerges(async () => ({}), () => cleared++)
  work.setScope('7'); await work.refresh(); work.prepare(work.rows.value[0], 'merge'); await work.confirm(); await work.confirm()
  assert.equal(writes, 1); assert.equal(cleared, 1); assert.deepEqual(work.rows.value, []); assert.ok(work.error.value)
  await work.refresh(); work.prepare(work.rows.value[0], 'merge'); fail = true; await work.refresh()
  assert.equal(cleared, 2); assert.equal(work.selected.value, null); assert.deepEqual(work.rows.value, [])
})

test('pending mutation forbids duplicate posts, refresh and page changes', async () => {
  let resolvePost; const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push({ url, ...options })
    if (options.method === 'POST') return new Promise(resolve => { resolvePost = resolve })
    return ok({ results: [row], has_next: true })
  }
  const work = useEntityMerges(async () => ({}), () => {})
  work.setScope('7'); await work.refresh(); work.prepare(work.rows.value[0], 'merge')
  const post = work.confirm(); await Promise.resolve()
  await work.refresh(); await work.page(1); await work.confirm()
  assert.equal(calls.length, 2); assert.equal(work.offset.value, 0)
  resolvePost(ok({ id: 8 })); await post; assert.equal(calls.length, 3)
})
