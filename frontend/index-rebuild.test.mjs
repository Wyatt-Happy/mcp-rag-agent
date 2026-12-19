import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useIndexRebuild } from './src/features/models/useIndexRebuild.ts'

function indexGeneration(generation, status = 'active') {
  return { id: generation + 100, generation, status, embedding_version: 'internal/embedding-v1',
    embedding_dimension: 2, model: 'synthetic-embedding', profile_id: 17, binding_revision: 9, chunk_count: 2, error: '' }
}
function indexState(knowledgeBase, generation = 4) {
  return { knowledge_base_id: knowledgeBase, can_rebuild: true, needs_rebuild: true,
    active: generation ? indexGeneration(generation) : null, latest: generation ? indexGeneration(generation) : null }
}

test('index rebuild freezes the current library and generation and sends CSRF', async () => {
  const calls = []
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, status: 200, json: async () => indexState(9, options.method === 'POST' ? 5 : 4) }
  }
  const work = useIndexRebuild(async () => ({ 'X-CSRFToken': 'synthetic-index-csrf' }))
  await work.open(9)
  assert.equal(calls[0].url, '/api/search/index/?knowledge_base_id=9')
  await work.rebuild()
  assert.deepEqual(JSON.parse(calls[1].options.body), { knowledge_base_id: 9, expected_generation: 4 })
  assert.equal(calls[1].options.credentials, 'same-origin')
  assert.equal(calls[1].options.headers['X-CSRFToken'], 'synthetic-index-csrf')
  assert.equal(work.snapshot.value.active.generation, 5)
  assert.match(work.notice.value, /重建完成/)
  assert.equal(work.error.value, '')
})

test('missing embedding configuration or an active build forbids rebuild; a first index uses generation zero', async () => {
  const calls = []
  let result = { ...indexState(9, 0), can_rebuild: false }
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, status: 200, json: async () => result }
  }
  const work = useIndexRebuild(async () => ({}))
  await work.open(9)
  await work.rebuild()
  assert.equal(calls.length, 1)
  result = { ...indexState(9), latest: indexGeneration(5, 'building') }
  await work.refresh()
  await work.rebuild()
  assert.equal(calls.length, 2)
  result = indexState(9, 0)
  await work.refresh()
  result = indexState(9, 1)
  await work.rebuild()
  assert.deepEqual(JSON.parse(calls[3].options.body), { knowledge_base_id: 9, expected_generation: 0 })
})

test('a stale generation or changed model binding clears the action until refresh', async () => {
  let writes = 0
  globalThis.fetch = async (_url, options = {}) => options.method === 'POST'
    ? (writes += 1, { ok: false, status: 409 })
    : { ok: true, status: 200, json: async () => indexState(9) }
  const work = useIndexRebuild(async () => ({}))
  await work.open(9)
  await work.rebuild()
  assert.equal(work.snapshot.value, null)
  assert.match(work.error.value, /已变更/)
  assert.equal(work.notice.value, '')
  await work.rebuild()
  assert.equal(writes, 1)
})

test('failed rebuild shows the authorized failed generation and retains the old active index', async () => {
  globalThis.fetch = async (_url, options = {}) => options.method === 'POST'
    ? { ok: false, status: 503, json: async () => ({ ...indexState(9), latest: indexGeneration(5, 'failed') }) }
    : { ok: true, status: 200, json: async () => indexState(9) }
  const work = useIndexRebuild(async () => ({}))
  await work.open(9)
  await work.rebuild()
  assert.equal(work.snapshot.value.active.generation, 4)
  assert.equal(work.snapshot.value.latest.status, 'failed')
  assert.match(work.error.value, /旧索引未切换/)
  assert.equal(work.notice.value, '')
  assert.equal(work.busy.value, false)
})

test('an unavailable rebuild without a status receipt clears controls and requests refresh', async () => {
  globalThis.fetch = async (_url, options = {}) => options.method === 'POST'
    ? { ok: false, status: 503, json: async () => ({ detail: 'Internal embedding pipeline unavailable' }) }
    : { ok: true, status: 200, json: async () => indexState(9) }
  const work = useIndexRebuild(async () => ({}))
  await work.open(9)
  await work.rebuild()
  assert.equal(work.snapshot.value, null)
  assert.match(work.error.value, /暂不可用/)
  assert.equal(work.notice.value, '')
  assert.equal(work.busy.value, false)
})

test('access loss or a response from another library clears index state and controls', async () => {
  let response = { ok: true, status: 200, json: async () => indexState(9) }
  globalThis.fetch = async () => response
  const work = useIndexRebuild(async () => ({}))
  await work.open(9)
  response = { ok: false, status: 404 }
  await work.refresh()
  assert.equal(work.snapshot.value, null)
  assert.match(work.error.value, /无管理权限/)
  response = { ok: true, status: 200, json: async () => indexState(10) }
  await work.refresh()
  assert.equal(work.snapshot.value, null)
  assert.match(work.error.value, /当前知识库不一致/)
  assert.equal(work.busy.value, false)
})

test('switching library while CSRF is pending cancels the old mutation', async () => {
  const calls = []
  let resolveCsrf
  const csrf = new Promise(resolve => { resolveCsrf = resolve })
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, status: 200, json: async () => indexState(Number(url.split('=').at(-1))) }
  }
  const work = useIndexRebuild(() => csrf)
  await work.open(9)
  const rebuilding = work.rebuild()
  await work.open(10)
  resolveCsrf({ 'X-CSRFToken': 'synthetic-index-csrf' })
  await rebuilding
  assert.equal(calls.some(call => call.options.method === 'POST'), false)
  assert.equal(work.snapshot.value.knowledge_base_id, 10)
  assert.equal(work.error.value, '')
})

test('a late rebuild result cannot cross scopes and closing aborts the active request', async () => {
  let resolveBuild
  let buildSent
  let buildSignal
  const ready = new Promise(resolve => { buildSent = resolve })
  const build = new Promise(resolve => { resolveBuild = resolve })
  globalThis.fetch = async (url, options = {}) => {
    if (options.method === 'POST') { buildSignal = options.signal; buildSent(); return build }
    return { ok: true, status: 200, json: async () => indexState(Number(url.split('=').at(-1))) }
  }
  const work = useIndexRebuild(async () => ({}))
  await work.open(9)
  const rebuilding = work.rebuild()
  await ready
  await work.open(10)
  assert.equal(buildSignal.aborted, true)
  resolveBuild({ ok: true, status: 200, json: async () => indexState(9, 5) })
  await rebuilding
  assert.equal(work.snapshot.value.knowledge_base_id, 10)
  assert.equal(work.notice.value, '')
  work.close()
  assert.equal(work.snapshot.value, null)
  assert.equal(work.error.value, '')
  assert.equal(work.busy.value, false)
})

test('duplicate rebuild requests are suppressed and invalid results never claim completion', async () => {
  let writes = 0
  let resolveBuild
  let buildSent
  const ready = new Promise(resolve => { buildSent = resolve })
  const build = new Promise(resolve => { resolveBuild = resolve })
  globalThis.fetch = async (_url, options = {}) => {
    if (options.method === 'POST') { writes += 1; buildSent(); return build }
    return { ok: true, status: 200, json: async () => indexState(9) }
  }
  const work = useIndexRebuild(async () => ({}))
  await work.open(9)
  const rebuilding = work.rebuild()
  await ready
  await work.rebuild()
  assert.equal(writes, 1)
  resolveBuild({ ok: true, status: 200, json: async () => ({ ...indexState(9, 5), latest: indexGeneration(5, 'unknown') }) })
  await rebuilding
  assert.equal(work.snapshot.value, null)
  assert.equal(work.notice.value, '')
  assert.ok(work.error.value)
})
