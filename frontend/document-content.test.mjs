import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useDocumentContent } from './src/features/documents/useDocumentContent.ts'

test('parse history is loaded on demand and selection pins content and subsequent pages', async () => {
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    const request = new URL(url, 'http://localhost')
    if (request.pathname.endsWith('/parses/')) return { ok: true, json: async () => ({
      version_id: 9, knowledge_base_id: 7, offset: Number(request.searchParams.get('offset')),
      results: [{ id: 12, generation: 2, published: false }, { id: 11, generation: 1, published: true }], has_next: true }) }
    return { ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 7 },
      artifact: { id: Number(request.searchParams.get('artifact_id') || 12) }, results: [], has_next: true }) }
  }
  const content = useDocumentContent()
  await content.open(9, 7)
  assert.equal(calls.length, 1)
  await content.loadHistory()
  assert.equal(content.history.value.length, 2)
  await content.selectArtifact(99)
  assert.equal(calls.length, 2)
  await content.selectArtifact(11); await content.changePage(1)
  assert.equal(content.data.value.artifact.id, 11)
  assert.equal(new URL(calls.at(-1), 'http://localhost').searchParams.get('artifact_id'), '11')
  await content.loadHistory(10)
  assert.equal(content.historyOffset.value, 10)
  content.close()
  assert.deepEqual(content.history.value, [])
  assert.equal(content.historyVisible.value, false)
})

test('failed or mismatched history clears both historical metadata and displayed evidence', async () => {
  for (const invalid of ['denied', 'scope']) {
    const content = useDocumentContent()
    globalThis.fetch = async () => ({ ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 7 },
      artifact: { id: 12 }, results: [{ chunk_id: 'evidence:3' }] }) })
    await content.open(9, 7)
    globalThis.fetch = async () => invalid === 'denied' ? { ok: false } : { ok: true, json: async () => ({
      version_id: 9, knowledge_base_id: 8, offset: 0, results: [] }) }
    await content.loadHistory()
    assert.equal(content.data.value, null)
    assert.deepEqual(content.history.value, [])
    assert.equal(content.historyLoading.value, false)
    assert.ok(content.error.value)
  }
})

test('history response after closing or switching workspaces cannot repopulate old metadata', async () => {
  const content = useDocumentContent()
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 7 },
    artifact: { id: 12 }, results: [] }) })
  await content.open(9, 7)
  let resolve; let signal
  globalThis.fetch = (url, options) => { signal = options.signal; return new Promise(done => { resolve = done }) }
  const pending = content.loadHistory()
  content.close()
  assert.equal(signal.aborted, true)
  resolve({ ok: true, json: async () => ({ version_id: 9, knowledge_base_id: 7, offset: 0,
    results: [{ id: 12, generation: 2, published: true }] }) })
  await pending
  assert.deepEqual(content.history.value, [])
  assert.equal(content.historyVisible.value, false)
})

test('task inspection pins its requested artifact on the first request and rejects another generation', async () => {
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    return { ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 7 },
      artifact: { id: 12 }, results: [], has_next: false }) }
  }
  const content = useDocumentContent()
  await content.open(9, 7, 13)
  assert.equal(new URL(calls[0], 'http://localhost').searchParams.get('artifact_id'), '13')
  assert.equal(content.data.value, null)
  assert.match(content.error.value, /解析代次/)
  await content.open(9, 7, 12)
  assert.equal(content.data.value.artifact.id, 12)
  await content.open(9, 7, -1)
  assert.equal(content.data.value, null)
  assert.equal(calls.length, 2)
})

test('parent focus uses server pagination and child pages retain the frozen artifact and parent', async () => {
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    const params = new URL(url, 'http://localhost').searchParams
    const focused = params.get('focus_chunk_id')
    const parent = params.get('parent_chunk_id')
    return { ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 7 }, artifact: { id: 12 },
      results: [{ chunk_id: focused ? `evidence:${focused}` : 'evidence:3' }], has_next: true,
      offset: focused ? 40 : Number(params.get('offset')), focus_chunk_id: focused ? `evidence:${focused}` : null,
      parent_chunk_id: parent ? `evidence:${parent}` : null }) }
  }
  const content = useDocumentContent()
  await content.open(9, 7); await content.goToChunk('evidence:80')
  assert.equal(content.offset.value, 40)
  assert.equal(content.data.value.focus_chunk_id, 'evidence:80')
  assert.equal(new URL(calls[1], 'http://localhost').searchParams.get('artifact_id'), '12')
  await content.showChildren('evidence:80'); await content.changePage(1)
  const children = new URL(calls.at(-1), 'http://localhost').searchParams
  assert.equal(children.get('parent_chunk_id'), '80'); assert.equal(children.get('offset'), '20')
  await content.showAll()
  assert.equal(content.offset.value, 0)
  assert.equal(new URL(calls.at(-1), 'http://localhost').searchParams.has('parent_chunk_id'), false)
})

test('wrong artifact or missing focused target fails closed rather than jumping to unrelated evidence', async () => {
  let invalid = false
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 7 },
    artifact: { id: invalid ? 99 : 12 }, results: [{ chunk_id: 'evidence:3' }], offset: 0, has_next: false }) })
  const content = useDocumentContent()
  await content.open(9, 7); invalid = true; await content.goToChunk('evidence:80')
  assert.equal(content.data.value, null); assert.match(content.error.value, /解析代次/)
  invalid = false; await content.open(9, 7); await content.goToChunk('evidence:80')
  assert.equal(content.data.value, null); assert.match(content.error.value, /目标证据/)
})

test('content pagination remains bound to the selected immutable artifact', async () => {
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    return { ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 7 },
      artifact: { id: 12 }, results: [{ chunk_id: 'evidence:3' }], has_next: true }) }
  }
  const content = useDocumentContent()
  await content.open(9, 7)
  assert.equal(calls.length, 1)
  await content.changePage(-1)
  assert.equal(calls.length, 1)
  await content.changePage(1)
  const params = new URL(calls[1], 'http://localhost').searchParams
  assert.equal(params.get('offset'), '20')
  assert.equal(params.get('artifact_id'), '12')
  assert.equal(params.get('knowledge_base_id'), '7')
  assert.equal(content.offset.value, 20)
  content.offset.value = 1_000_000
  await content.changePage(1)
  assert.equal(calls.length, 2)
})

test('changing a content version or closing the drawer ignores late responses', async () => {
  const pending = []
  globalThis.fetch = (url, options) => new Promise(resolve => pending.push({ url, options, resolve }))
  const content = useDocumentContent()
  const old = content.open(9, 7)
  const current = content.open(10, 8)
  assert.equal(pending[0].options.signal.aborted, true)
  pending[1].resolve({ ok: true, json: async () => ({ version: { id: 10, knowledge_base_id: 8 },
    artifact: { id: 13 }, results: [{ chunk_id: 'evidence:4' }], has_next: false }) })
  await current
  pending[0].resolve({ ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 7 },
    artifact: { id: 12 }, results: [{ chunk_id: 'evidence:3' }], has_next: true }) })
  await old
  assert.equal(content.data.value.version.id, 10)
  assert.equal(content.hasNext.value, false)
  const closed = content.open(11, 8)
  content.close()
  pending[2].resolve({ ok: true, json: async () => ({ version: { id: 11, knowledge_base_id: 8 }, results: [] }) })
  await closed
  assert.equal(content.data.value, null)
  assert.equal(content.loading.value, false)
})

test('content rejection clears old evidence and rejects a response outside the requested library', async () => {
  const content = useDocumentContent()
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 7 },
    artifact: { id: 12 }, results: [{ chunk_id: 'evidence:3' }], has_next: true }) })
  await content.open(9, 7)
  globalThis.fetch = async () => ({ ok: false, status: 404 })
  await content.changePage(1)
  assert.equal(content.data.value, null)
  assert.equal(content.hasNext.value, false)
  assert.equal(content.loading.value, false)
  assert.ok(content.error.value)
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ version: { id: 9, knowledge_base_id: 8 }, results: [] }) })
  await content.open(9, 7)
  assert.equal(content.data.value, null)
  assert.ok(content.error.value)
})
