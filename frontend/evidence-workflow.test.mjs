import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useEvidenceWorkflow } from './src/features/agents/useEvidenceWorkflow.ts'

const csrf = async () => ({ 'X-CSRFToken': 'synthetic-workflow-token' })
const response = data => ({ ok: true, json: async () => data })

test('workflow response loss reuses its creation key and executes with CSRF', async () => {
  const calls = []
  let lost = true
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options })
    if (url.includes('?')) return response({ enabled: true, results: [] })
    if (url === '/api/agents/workflows/') {
      if (lost) { lost = false; throw new Error('synthetic response loss') }
      return response({ id: 3, knowledge_base_id: 7, status: 'pending', query: 'pipeline' })
    }
    return response({ id: 3, knowledge_base_id: 7, status: 'completed', evidence: [], groups: [] })
  }
  const work = useEvidenceWorkflow(csrf)
  await work.openLibrary(7); work.query.value = 'pipeline'
  await work.start(); await work.start()
  const creates = calls.filter(call => call.url === '/api/agents/workflows/')
  assert.equal(creates.length, 2)
  assert.equal(creates[0].options.headers['Idempotency-Key'], creates[1].options.headers['Idempotency-Key'])
  assert.equal(calls.at(-1).options.headers['X-CSRFToken'], 'synthetic-workflow-token')
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), { action: 'execute' })
  assert.equal(work.run.value.status, 'completed')
})

test('cancellation discards a late completed execute response', async () => {
  let finish
  let executing
  const started = new Promise(resolve => { executing = resolve })
  globalThis.fetch = async (url, options) => {
    if (url.includes('?')) return response({ enabled: true, results: [] })
    if (url === '/api/agents/workflows/') return response({ id: 3, knowledge_base_id: 7, status: 'pending' })
    if (JSON.parse(options.body).action === 'cancel') return response({ id: 3, knowledge_base_id: 7, status: 'cancelled' })
    return new Promise(resolve => { finish = resolve; executing() })
  }
  const work = useEvidenceWorkflow(csrf)
  await work.openLibrary(7); work.query.value = 'pipeline'
  const running = work.start()
  await started
  await work.act('cancel')
  finish(response({ id: 3, knowledge_base_id: 7, status: 'completed', evidence: [{ text: 'late' }] }))
  await running
  assert.equal(work.run.value.status, 'cancelled')
  assert.equal(work.busy.value, false)
  assert.equal(work.run.value.evidence, undefined)
})

test('library switch discards old detail and closing clears all evidence', async () => {
  let finish
  globalThis.fetch = async url => url.includes('?') ? response({ enabled: true, results: [] })
    : new Promise(resolve => { finish = resolve })
  const work = useEvidenceWorkflow(csrf)
  await work.openLibrary(7)
  const previous = work.inspect(3)
  await work.openLibrary(8)
  finish(response({ id: 3, knowledge_base_id: 7, status: 'completed', evidence: [{ text: 'old library' }] }))
  await previous
  assert.equal(work.run.value, null)
  assert.deepEqual(work.recent.value, [])
  work.close()
  assert.equal(work.enabled.value, false)
})

test('cross-library detail fails closed and cannot retain recent content', async () => {
  globalThis.fetch = async url => url.includes('?') ? response({ enabled: true, results: [] })
    : response({ id: 3, knowledge_base_id: 8, status: 'completed', evidence: [{ text: 'wrong scope' }] })
  const work = useEvidenceWorkflow(csrf)
  await work.openLibrary(7); await work.inspect(3)
  assert.equal(work.run.value, null)
  assert.match(work.error.value, /知识库/)
  assert.deepEqual(work.recent.value, [])
})
