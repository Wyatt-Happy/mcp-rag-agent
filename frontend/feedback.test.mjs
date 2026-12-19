import { test } from 'node:test'
import assert from 'node:assert/strict'

const csrf = async () => ({ 'X-CSRFToken': 'feedback-csrf' })

test('feedback queue drops previous library responses and clears revoked evidence', async () => {
  const { useEvidenceFeedback } = await import('./src/features/reviews/useEvidenceFeedback.ts')
  const pending = []
  globalThis.fetch = (url, options) => new Promise(resolve => pending.push({ url, options, resolve }))
  const feedback = useEvidenceFeedback(csrf)
  const old = feedback.openLibrary(7)
  const current = feedback.openLibrary(8)
  pending[1].resolve({ ok: true, json: async () => ({ results: [{ id: 2, knowledge_base_id: 8 }], has_next: false }) })
  await current
  pending[0].resolve({ ok: true, json: async () => ({ results: [{ id: 1, knowledge_base_id: 7 }], has_next: true }) })
  await old
  assert.deepEqual(feedback.rows.value, [{ id: 2, knowledge_base_id: 8 }])
  assert.equal(feedback.hasNext.value, false)
  globalThis.fetch = async () => ({ ok: false, status: 404 })
  await feedback.refresh()
  assert.deepEqual(feedback.rows.value, [])
  assert.ok(feedback.error.value)
})

test('feedback decision uses expected revision and CSRF and does not update a new workspace', async () => {
  const { useEvidenceFeedback } = await import('./src/features/reviews/useEvidenceFeedback.ts')
  const calls = []
  let release
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, ...options })
    if (options.method === 'POST') return new Promise(resolve => { release = resolve })
    return { ok: true, json: async () => ({ results: [{ id: 1, knowledge_base_id: 7, revision: 1, status: 'pending' }], has_next: false }) }
  }
  const feedback = useEvidenceFeedback(csrf)
  await feedback.openLibrary(7)
  const row = feedback.rows.value[0]
  const decision = feedback.decide(row, 'accepted', 'Checked against the source.')
  await new Promise(resolve => setImmediate(resolve))
  const request = calls.find(call => call.method === 'POST')
  assert.equal(request.headers['X-CSRFToken'], 'feedback-csrf')
  assert.deepEqual(JSON.parse(request.body), { decision: 'accepted', expected_revision: 1, notes: 'Checked against the source.' })
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ results: [], has_next: false }) })
  await feedback.openLibrary(8)
  release({ ok: true, json: async () => ({ ...row, status: 'accepted', revision: 2 }) })
  await decision
  assert.deepEqual(feedback.rows.value, [])
  assert.equal(feedback.pending.value, null)
})

test('feedback pagination respects boundaries and rejects cross-library rows', async () => {
  const { useEvidenceFeedback } = await import('./src/features/reviews/useEvidenceFeedback.ts')
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    return { ok: true, json: async () => ({ results: [], has_next: true }) }
  }
  const feedback = useEvidenceFeedback(csrf)
  await feedback.openLibrary(7)
  await feedback.changePage(-1)
  await feedback.changePage(2)
  assert.equal(calls.length, 1)
  await feedback.changePage(1)
  assert.equal(new URL(calls[1], 'http://localhost').searchParams.get('offset'), '20')
  feedback.offset.value = 1000000
  await feedback.changePage(1)
  assert.equal(calls.length, 2)
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ results: [{ id: 1, knowledge_base_id: 8 }], has_next: true }) })
  await feedback.openLibrary(7)
  assert.deepEqual(feedback.rows.value, [])
  assert.equal(feedback.hasNext.value, false)
  assert.ok(feedback.error.value)
})

test('feedback response loss retries the same immutable input and key', async () => {
  const { useFeedbackSubmission } = await import('./src/features/reviews/useEvidenceFeedback.ts')
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push({ url, ...options })
    if (calls.length === 1) throw new Error('Lost response')
    return { ok: true, json: async () => ({ id: 5, knowledge_base_id: 7, chunk_id: 'evidence:12' }) }
  }
  const submission = useFeedbackSubmission(csrf)
  submission.open(7, 'evidence:12')
  await submission.submit('quality', 'Check the source.')
  assert.ok(submission.error.value)
  assert.equal(submission.inputFrozen.value, true)
  await submission.submit('other', 'Cannot replace pending input.')
  assert.equal(submission.submittedId.value, 5)
  assert.equal(calls[0].headers['Idempotency-Key'], calls[1].headers['Idempotency-Key'])
  assert.equal(calls[0].body, calls[1].body)
  assert.equal(calls[1].headers['X-CSRFToken'], 'feedback-csrf')
})

test('closing or switching an evidence form ignores a late submitted receipt', async () => {
  const { useFeedbackSubmission } = await import('./src/features/reviews/useEvidenceFeedback.ts')
  let release
  globalThis.fetch = () => new Promise(resolve => { release = resolve })
  const submission = useFeedbackSubmission(csrf)
  submission.open(7, 'evidence:12')
  const pending = submission.submit('content', 'Check the source.')
  await new Promise(resolve => setImmediate(resolve))
  submission.open(8, 'evidence:13')
  release({ ok: true, json: async () => ({ id: 5, knowledge_base_id: 7, chunk_id: 'evidence:12' }) })
  await pending
  assert.equal(submission.submittedId.value, null)
  assert.equal(submission.busy.value, false)
  assert.equal(submission.error.value, '')
})
