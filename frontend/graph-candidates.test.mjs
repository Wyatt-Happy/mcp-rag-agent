import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useGraphCandidates } from './src/features/knowledgeGraph/useGraphCandidates.ts'

const csrf = async () => ({ 'X-CSRFToken': 'candidate-token' })
const draft = { chunk_id: 'evidence:1', kind: 'entity', evidence_quote: 'P-001', rationale: '核对原文', payload: { canonical_name: 'P-001', entity_type: 'equipment', identifier: 'P-001', context: 'A 管线' } }

test('candidate retry preserves the exact key and selected library after a lost response', async () => {
  const calls = []; let lost = true
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, ...options })
    if (options.method === 'POST' && lost) { lost = false; throw new Error('lost response') }
    return { ok: true, json: async () => options.method === 'POST' ? { id: 5 } : { results: [], has_next: false } }
  }
  const work = useGraphCandidates(csrf); work.setScope('7')
  await work.submit(draft); await work.submit(draft)
  const posts = calls.filter(call => call.method === 'POST')
  assert.equal(posts.length, 2)
  assert.equal(posts[0].headers['Idempotency-Key'], posts[1].headers['Idempotency-Key'])
  assert.equal(JSON.parse(posts[0].body).knowledge_base_id, 7)
  assert.equal(posts[0].headers['X-CSRFToken'], 'candidate-token')
})

test('old-library evidence and candidate responses cannot enter the new scope', async () => {
  let release
  globalThis.fetch = () => new Promise(resolve => { release = resolve })
  const work = useGraphCandidates(csrf); work.setScope('7')
  const pending = work.searchEvidence('P-001'); work.setScope('8')
  release({ ok: true, json: async () => ({ results: [{ chunk_id: 'evidence:1', text: 'old' }] }) })
  await pending; assert.deepEqual(work.sources.value, [])
})

test('revocation clears source and candidate metadata', async () => {
  const work = useGraphCandidates(csrf); work.setScope('7')
  work.rows.value = [{ id: 3 }]; work.sources.value = [{ text: 'restricted' }]
  globalThis.fetch = async () => ({ ok: false, status: 404 })
  await work.refresh(); assert.deepEqual(work.rows.value, []); assert.deepEqual(work.sources.value, [])
  assert.ok(work.error.value)
})

test('review sends the frozen revision and cannot submit for a non-reviewable row', async () => {
  const calls = []
  globalThis.fetch = async (url, options = {}) => { calls.push({ url, ...options }); return { ok: true, json: async () => ({ results: [] }) } }
  const work = useGraphCandidates(csrf); work.setScope('7')
  await work.review({ id: 9, revision: 2, can_review: false }, 'confirmed', '核对原文')
  assert.equal(calls.length, 0)
  await work.review({ id: 9, revision: 2, can_review: true }, 'confirmed', '核对原文')
  const post = calls.find(call => call.method === 'POST')
  assert.deepEqual(JSON.parse(post.body), { decision: 'confirmed', expected_revision: 2, notes: '核对原文' })
})
