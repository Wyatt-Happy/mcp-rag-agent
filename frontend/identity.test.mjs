import { test } from 'node:test'
import assert from 'node:assert/strict'
import { loadAppComponent, prepareAppBrowser, singleIdentity, settle, saveGlobals } from './tests/app-fixture.mjs'

async function mountApp(t, { identity = singleIdentity, fetchHandler, EventSourceClass } = {}) {
  saveGlobals(t)
  delete globalThis.window
  delete globalThis.document
  if (EventSourceClass) globalThis.EventSource = EventSourceClass
  else globalThis.EventSource = class { addEventListener() {} close() {} }
  globalThis.fetch = fetchHandler || (async () => ({ ok: true, status: 200, json: async () => ({ results: [] }) }))
  prepareAppBrowser({ identity })
  const { component, descriptor } = await loadAppComponent('identity')
  const app = component.setup()
  await settle()
  return { app, descriptor }
}

test('history selection reuses the conversation and drops stale workspace replies', async t => {
  const calls = []
  const { app } = await mountApp(t, {
    fetchHandler: async (url, options = {}) => {
      calls.push({ url, options })
      if (url.includes('/history/12/')) return { ok: true, status: 200, json: async () => ({ id: 12, knowledge_base_id: 7, results: [{ id: 5, available: true, question: '旧问题', answer: '旧回答', citations: [] }], next_before: null }) }
      if (url === '/api/conversation/runs/') return { ok: true, status: 200, json: async () => ({ id: 6, conversation_id: 12, status: 'queued' }) }
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })
  globalThis.document.cookie = 'csrftoken=history-token'
  app.libraryId.value = '7'
  await app.loadHistory(12)
  assert.equal(app.conversationId.value, 12)
  assert.equal(app.historyTurns.value[0].answer, '旧回答')
  app.query.value = '下一问'
  await app.ask()
  assert.equal(JSON.parse(calls.find(call => call.url === '/api/conversation/runs/').options.body).conversation_id, 12)
  app.running.value = false; app.runStatus.value = 'completed'
  let release
  globalThis.fetch = () => new Promise(resolve => { release = resolve })
  const pending = app.loadHistory(12)
  const resolveHistory = release
  app.libraryId.value = '8'
  app.onLibraryChange()
  resolveHistory({ ok: true, status: 200, json: async () => ({ id: 12, knowledge_base_id: 7, results: [{ answer: 'late secret' }] }) })
  await pending
  assert.equal(app.conversationId.value, null)
  assert.deepEqual(app.historyTurns.value, [])
})

test('download permission request stays scoped and does not request a role upgrade', async t => {
  const calls = []
  const { app } = await mountApp(t, {
    fetchHandler: async (url, options = {}) => {
      calls.push({ url, options })
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })
  globalThis.document.cookie = 'csrftoken=permission-token'
  app.libraries.value = [{ id: 7, project: 3, security_level: 1 }]
  app.libraryId.value = '7'
  await app.requestActionAccess()
  const call = calls.find(call => call.url === '/api/knowledge-bases/7/access-requests/')
  assert.deepEqual(JSON.parse(call.options.body), { project_id: 3, action: 'download', requested_role: 'reader', clearance: 1 })
  assert.equal(call.options.headers['X-CSRFToken'], 'permission-token')
  app.accessHasNext.value = true
  await app.changeAccessPage(1)
  assert.ok(calls.some(call => call.url === '/api/access-requests/?knowledge_base_id=7&page=2'))
})

test('run status is translated for Chinese users and announced as live status', async t => {
  const { app, descriptor } = await mountApp(t)
  app.runStatus.value = 'retrieving'
  assert.equal(app.runStatusLabel.value, '正在检索证据')
  app.runStatus.value = 'future-state'
  assert.equal(app.runStatusLabel.value, 'future-state')
  assert.match(descriptor.template.content, /class="run-chip"[^>]*role="status"[^>]*aria-live="polite"/)
  assert.match(descriptor.template.content, /class="run-chip"[^>]*>[\s\S]*?{{\s*runStatusLabel\s*}}/)
})

test('parse actions send decisions with CSRF and suppress duplicate submissions', async t => {
  const calls = []
  const { app } = await mountApp(t, {
    fetchHandler: async (url, options = {}) => {
      calls.push({ url, options })
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })
  globalThis.document.cookie = 'csrftoken=parse-token'
  app.libraryId.value = '7'
  const task = { id: 12, actions: ['review', 'publish', 'cancel'], reviewNotes: '核对原文' }
  await Promise.all([app.actOnParse(task, 'approve'), app.actOnParse(task, 'approve')])
  const reviews = calls.filter(call => call.url === '/api/ingestion/tasks/12/review/')
  assert.equal(reviews.length, 1)
  assert.equal(reviews[0].options.headers['X-CSRFToken'], 'parse-token')
  assert.deepEqual(JSON.parse(reviews[0].options.body), { approved: true, notes: '核对原文' })
  await app.actOnParse(task, 'cancel')
  assert.equal(calls.find(call => call.url === '/api/ingestion/tasks/12/').options.method, 'DELETE')
  assert.equal(app.parsePending.value, null)
})

test('login initializes CSRF, sends credentials, clears password and loads libraries', async t => {
  const calls = []
  const testerIdentity = { id: 71, username: 'tester', role: 'user', conversation_mode: 'single', must_change_password: false }
  const { app } = await mountApp(t, {
    identity: null,
    fetchHandler: async (url, options = {}) => {
      calls.push({ url, options })
      if (url === '/api/identity/me/') return { ok: true, status: 200, json: async () => testerIdentity }
      if (url === '/api/identity/login/') return { ok: true, status: 200, json: async () => ({}) }
      if (url.includes('knowledge-bases')) return { ok: true, status: 200, json: async () => ({ results: [{ id: 2, name: '库' }] }) }
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })
  globalThis.document.cookie = 'csrftoken=fresh-token'
  assert.equal(typeof app.signIn, 'function')
  assert.equal(app.authenticatedUsername.value, 'tester')
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  await app.signIn()
  const login = calls.find(call => call.url === '/api/identity/login/')
  assert.equal(login.options.headers['X-CSRFToken'], 'fresh-token')
  assert.deepEqual(JSON.parse(login.options.body), { username: 'tester', password: 'secret' })
  assert.equal(app.password.value, '')
  assert.equal(app.authenticatedUsername.value, 'tester')
  assert.equal(app.libraryId.value, '2')
  app.loginUsername.value = 'other-user'
  assert.equal(app.authenticatedUsername.value, 'tester')
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, status: 200 }
  }
  globalThis.document.cookie = ''
  const count = calls.length
  await assert.rejects(app.csrfHeaders(), /CSRF/)
  assert.equal(calls.length, count + 1)
  globalThis.document.cookie = 'csrftoken=fresh-token'
  globalThis.fetch = async url => ({ ok: url === '/api/identity/csrf/', status: url === '/api/identity/csrf/' ? 200 : 401 })
  app.password.value = 'wrong'
  await app.signIn()
  assert.equal(app.password.value, '')
  assert.ok(app.error.value)
  assert.equal(app.authenticatedUsername.value, '')
})

test('question creates a persistent run and cancellation targets that run', async t => {
  const calls = []
  const streams = []
  class TrackingStream {
    constructor(url) { this.url = url; streams.push(this) }
    addEventListener() {}
    close() { this.closed = true }
  }
  const { app } = await mountApp(t, {
    EventSourceClass: TrackingStream,
    fetchHandler: async (url, options = {}) => {
      calls.push({ url, options })
      if (url === '/api/conversation/runs/') return { ok: true, status: 200, json: async () => ({ id: 41, conversation_id: 12, status: 'queued' }) }
      if (url === '/api/conversation/runs/41/cancel/') return { ok: true, status: 200, json: async () => ({ id: 41, status: 'cancelled' }) }
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })
  globalThis.document.cookie = 'csrftoken=stream-token'
  app.query.value = '活动时长是多少？'
  app.libraryId.value = '7'
  await app.ask()
  const create = calls.find(call => call.url === '/api/conversation/runs/')
  assert.deepEqual(JSON.parse(create.options.body), { question: '活动时长是多少？', knowledge_base_id: 7 })
  assert.equal(streams[0].url, '/api/conversation/stream/?run_id=41&after=0')
  assert.equal(typeof app.cancelAsk, 'function')
  await app.cancelAsk()
  assert.ok(calls.some(call => call.url === '/api/conversation/runs/41/cancel/'))
  assert.equal(app.runStatus.value, 'cancelled')
})

test('run recovery clears revoked evidence and ignores responses for a previous run', async t => {
  const { app } = await mountApp(t)
  assert.equal(app.conversationMode.value, 'single')
  app.runId.value = 41
  app.answer.value = 'old evidence'
  app.citations.value = [{ chunk_id: 'restricted' }]
  globalThis.fetch = async () => ({ ok: false, status: 404 })
  await app.recoverRun()
  assert.equal(app.answer.value, '')
  assert.deepEqual(app.citations.value, [])
  assert.equal(app.runStatus.value, 'failed')

  let release
  globalThis.fetch = () => new Promise(resolve => { release = resolve })
  const recovery = app.recoverRun()
  app.runId.value = 42
  app.answer.value = 'new run'
  release({ ok: true, status: 200, json: async () => ({ id: 41, answer: 'stale run', citations: [], status: 'completed', last_event_sequence: 1 }) })
  await recovery
  assert.equal(app.answer.value, 'new run')

  const previewCalls = []
  app.libraryId.value = '7'
  const previewHash = 'a'.repeat(64)
  const previewSnapshot = 'b'.repeat(64)
  globalThis.fetch = async url => {
    previewCalls.push(url)
    if (url.includes('representation=image')) return { ok: true, status: 200,
      headers: new Headers({ 'Content-Type': 'image/png', 'X-MCP-Preview-Snapshot': previewSnapshot }),
      blob: async () => new Blob(['synthetic PNG'], { type: 'image/png' }) }
    return { ok: true, status: 200, json: async () => ({
      id: 9, knowledge_base_id: 7, source_sha256: previewHash, preview_available: true,
      artifact: { id: 12, generation: 2, parser_version: 'fixture/v1' }, snapshot_sha256: previewSnapshot,
      content_type: 'application/pdf', page_count: 3, pages: [{ page: 3 }],
      focus: { page: 3, bbox: [0.1, 0.2, 0.7, 0.8] },
    }) }
  }
  const previewBinding = { artifact_id: 12, generation: 2, source_sha256: previewHash, knowledge_base_id: 7 }
  await app.previewVersion(9, { page: 3, source_spans: [{ bbox: [0.1, 0.2, 0.7, 0.8] }], preview_binding: previewBinding })
  assert.match(previewCalls[0], /page=3&bbox=0.1%2C0.2%2C0.7%2C0.8/)
  assert.match(app.preview.value.imageUrl, /^blob:/)
  const imageParams = new URL(previewCalls[1], 'http://localhost').searchParams
  assert.equal(imageParams.get('artifact_id'), '12')
  assert.equal(imageParams.get('snapshot_sha256'), previewSnapshot)
  assert.equal(app.preview.value.currentPage, 3)
  globalThis.fetch = () => new Promise(resolve => { release = resolve })
  const pendingPreview = app.previewVersion(9, { page: 2, preview_binding: previewBinding })
  app.closePreview()
  release({ ok: true, status: 200, json: async () => ({ id: 9, text: 'closed preview' }) })
  await pendingPreview
  assert.equal(app.preview.value, null)
})

test('entity search and relation requests stay in selected library and clear denied graphs', async t => {
  const calls = []
  const { app } = await mountApp(t, {
    fetchHandler: async url => {
      calls.push(url)
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })
  app.libraryId.value = '7'
  app.entityQuery.value = 'A-101'
  await app.searchEntities()
  assert.ok(calls.includes('/api/entities/?q=A-101&knowledge_base_id=7'))
  await app.openEntity(12, 2)
  assert.ok(calls.includes('/api/entities/12/?hops=2&knowledge_base_id=7'))
  app.relationType.value = 'connects'
  app.changeRelationType()
  assert.equal(app.entityGraph.value, null)
  await app.openEntity(12, 2)
  assert.ok(calls.includes('/api/entities/12/?hops=2&knowledge_base_id=7&relation_type=connects'))
  app.entityGraph.value = { nodes: [{ id: 12 }], edges: [] }
  globalThis.fetch = async () => ({ ok: false, status: 404 })
  await app.openEntity(12)
  assert.equal(app.entityGraph.value, null)
  assert.ok(app.error.value)
  app.entityGraph.value = { nodes: [{ id: 12, name: 'A-101', type: '设备' }], edges: [] }
  assert.deepEqual(app.nodePoint(12), { x: 50, y: 42 })
})

test('switching libraries rejects late search, list and run creation responses', async t => {
  const { app } = await mountApp(t)
  globalThis.document.cookie = 'csrftoken=test'
  for (const operation of ['search', 'refreshSection', 'ask']) {
    let release
    app.libraryId.value = '7'; app.query.value = 'old question'
    globalThis.fetch = async url => url === '/api/identity/csrf/'
      ? { ok: true, status: 200 } : new Promise(resolve => { release = resolve })
    const pending = operation === 'refreshSection' ? app.refreshSection('documents') : app[operation]()
    await new Promise(resolve => setImmediate(resolve))
    const oldResponse = release
    globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ results: [] }) })
    app.libraryId.value = '8'; app.onLibraryChange()
    oldResponse({ ok: true, status: 200, json: async () => ({ results: [{ id: 'old' }], complete: false, id: 41, conversation_id: 12, status: 'queued' }) })
    await pending
    assert.deepEqual(app.results.value, [])
    assert.deepEqual(app.documents.value, [])
    assert.equal(app.runId.value, null)
    assert.equal(app.running.value, false)
    assert.equal(app.searchNotice.value, '')
    assert.equal(app.searchPending.value, false)
  }
})

test('file search shows incomplete retrieval distinctly from a confirmed empty result', async t => {
  const { app } = await mountApp(t)
  app.libraryId.value = '7'; app.query.value = '压力'
  let requested
  globalThis.fetch = async url => { requested = url; return { ok: true, status: 200, json: async () => ({ results: [{ chunk_id: 'visible' }], complete: false }) } }
  await app.search()
  assert.equal(new URL(requested, 'http://localhost').searchParams.get('fusion'), 'true')
  assert.equal(app.results.value.length, 1)
  assert.match(app.searchNotice.value, /未全部完成/)
  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ results: [], complete: false }) })
  await app.search()
  assert.match(app.searchNotice.value, /不能据此判断/)
  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ results: [], complete: true }) })
  await app.search()
  assert.match(app.searchNotice.value, /未找到符合/)
  globalThis.fetch = async () => ({ ok: false, status: 503 })
  await app.search()
  assert.deepEqual(app.results.value, [])
  assert.equal(app.searchNotice.value, '')
  assert.match(app.error.value, /暂不可用/)
  assert.equal(app.searchPending.value, false)
})

test('review queue binds requests and pagination to the selected library', async t => {
  const calls = []
  const reviewerIdentity = { id: 1, username: 'reviewer', role: 'user', conversation_mode: 'single', must_change_password: false }
  const { app } = await mountApp(t, {
    identity: null,
    fetchHandler: async (url, options = {}) => {
      calls.push({ url, options })
      if (url === '/api/identity/me/') return { ok: true, status: 200, json: async () => reviewerIdentity }
      if (url === '/api/knowledge-bases/') return { ok: true, status: 200, json: async () => ({ results: [] }) }
      return { ok: true, status: 200, json: async () => ({ results: [{ id: 3, knowledge_base_id: 7, decision: 'pending' }], has_next: true }) }
    },
  })
  globalThis.document.cookie = 'csrftoken=review-token'
  app.libraryId.value = '7'
  await app.refreshSection('reviews')
  assert.ok(calls.some(call => call.url === '/api/reviews/?knowledge_base_id=7&limit=20&offset=0'))
  assert.equal(app.reviews.value.length, 1)
  await app.changeReviewPage(1)
  assert.ok(calls.some(call => call.url === '/api/reviews/?knowledge_base_id=7&limit=20&offset=20'))
  globalThis.fetch = async url => url.startsWith('/api/reviews/')
    ? { ok: true, status: 200, json: async () => ({ results: [{ id: 4, knowledge_base_id: 8 }], has_next: false }) }
    : { ok: true, status: 200, json: async () => ({ results: [] }) }
  await app.refreshSection('reviews')
  assert.deepEqual(app.reviews.value, [])
  assert.match(app.error.value, /不一致/)
})

test('logout revokes the workspace and closes the authenticated view', async t => {
  const calls = []
  const testerIdentity = { id: 1, username: 'tester', role: 'user', conversation_mode: 'single', must_change_password: false }
  const { app } = await mountApp(t, {
    identity: null,
    fetchHandler: async (url, options = {}) => {
      calls.push({ url, options })
      if (url === '/api/identity/me/') return { ok: true, status: 200, json: async () => testerIdentity }
      if (url === '/api/knowledge-bases/') return { ok: true, status: 200, json: async () => ({ results: [{ id: 7, name: '库' }] }) }
      if (url === '/api/identity/logout/') return { ok: true, status: 200 }
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })
  globalThis.document.cookie = 'csrftoken=logout-token'
  assert.equal(app.isAuthenticated.value, true)
  assert.equal(app.conversationMode.value, 'single')
  assert.equal(app.libraryId.value, '7')
  app.answer.value = '受限内容'; app.runId.value = 11
  await app.signOut()
  assert.equal(app.authenticatedUsername.value, '')
  assert.equal(app.isAuthenticated.value, false)
  assert.equal(app.libraryId.value, '')
  assert.equal(app.answer.value, '')
  assert.equal(app.runId.value, null)
  const logout = calls.find(call => call.url === '/api/identity/logout/')
  assert.equal(logout.options.headers['X-CSRFToken'], 'logout-token')
})

test('stream events advance the cursor and duplicate answer events are ignored', async t => {
  const streams = []
  class StreamStub {
    constructor(url) { this.url = url; this.handlers = {}; streams.push(this) }
    addEventListener(type, handler) { (this.handlers[type] ||= []).push(handler) }
    dispatch(type, id, data = '') {
      for (const handler of this.handlers[type] || []) handler({ lastEventId: String(id), data })
    }
    close() { this.closed = true }
  }
  const { app } = await mountApp(t, {
    EventSourceClass: StreamStub,
    fetchHandler: async url => {
      if (url === '/api/conversation/runs/') return {
        ok: true, status: 200, json: async () => ({ id: 91, conversation_id: 12, status: 'queued' }),
      }
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })
  globalThis.document.cookie = 'csrftoken=stream-token'
  app.libraryId.value = '7'; app.query.value = '活动时长'
  await app.ask()
  const stream = streams[0]
  stream.dispatch('retrieval', 1, JSON.stringify({ status: 'complete' }))
  stream.dispatch('answer', 2, JSON.stringify({ text: '活动时长为10分钟。' }))
  stream.dispatch('answer', 2, JSON.stringify({ text: '活动时长为10分钟。' }))
  assert.equal(app.answer.value, '活动时长为10分钟。')
  stream.dispatch('citation', 3, JSON.stringify({ citations: [{ chunk_id: 'e1' }] }))
  stream.dispatch('complete', 4, JSON.stringify({ answer: '活动时长为10分钟。', citations: [{ chunk_id: 'e1' }] }))
  assert.equal(app.answer.value, '活动时长为10分钟。')
  assert.equal(app.runStatus.value, 'completed')
  assert.equal(app.running.value, false)
  assert.equal(stream.closed, true)
  assert.equal(stream.url, '/api/conversation/stream/?run_id=91&after=0')
})

test('malformed stream payload fails closed and closes the connection', async t => {
  const streams = []
  class StreamStub {
    constructor(url) { this.url = url; this.handlers = {}; streams.push(this) }
    addEventListener(type, handler) { (this.handlers[type] ||= []).push(handler) }
    dispatch(type, id, data = '') {
      for (const handler of this.handlers[type] || []) handler({ lastEventId: String(id), data })
    }
    close() { this.closed = true }
  }
  const { app } = await mountApp(t, {
    EventSourceClass: StreamStub,
    fetchHandler: async url => url === '/api/conversation/runs/'
      ? { ok: true, status: 200, json: async () => ({ id: 92, conversation_id: 12, status: 'queued' }) }
      : { ok: true, status: 200, json: async () => ({ results: [] }) },
  })
  globalThis.document.cookie = 'csrftoken=stream-token'
  app.libraryId.value = '7'; app.query.value = '活动时长'
  await app.ask()
  streams[0].dispatch('answer', 1, '{not-json')
  assert.equal(app.runStatus.value, 'failed')
  assert.equal(app.running.value, false)
  assert.equal(streams[0].closed, true)
  assert.match(app.error.value, /事件无效/)
})

test('session initialization ignores an old catalog after successful logout', async t => {
  let releaseCatalog
  let catalogRequests = 0
  const catalogGate = new Promise(resolve => { releaseCatalog = resolve })
  const sessionA = { id: 101, username: 'session-A', role: 'user', conversation_mode: 'single', must_change_password: false }
  const { app } = await mountApp(t, {
    identity: null,
    fetchHandler: async url => {
      if (url === '/api/identity/csrf/') return { ok: true, status: 200 }
      if (url === '/api/identity/me/') return { ok: true, status: 200, json: async () => sessionA }
      if (url === '/api/knowledge-bases/') { catalogRequests++; return catalogGate }
      if (url === '/api/identity/logout/') return { ok: true, status: 200 }
      throw new Error(`Unexpected session request: ${url}`)
    },
  })
  globalThis.document.cookie = 'csrftoken=session-regression'
  assert.equal(catalogRequests, 1)
  assert.equal(app.authenticatedUsername.value, 'session-A')
  assert.equal(app.conversationMode.value, 'single')
  await app.signOut()
  assert.equal(app.authenticatedUsername.value, '')
  assert.equal(app.authenticatedUserId.value, 0)
  assert.deepEqual(app.libraries.value, [])
  assert.equal(app.libraryId.value, '')
  app.activeSection.value = 'documents'
  app.error.value = 'current signed-out notice'
  releaseCatalog({ ok: true, status: 200, json: async () => ({ results: [{ id: 7, name: 'A library' }] }) })
  await settle()
  assert.equal(app.authenticatedUsername.value, '')
  assert.equal(app.authenticatedUserId.value, 0)
  assert.deepEqual(app.libraries.value, [])
  assert.equal(app.libraryId.value, '')
  assert.equal(app.activeSection.value, 'documents')
  assert.equal(app.error.value, 'current signed-out notice')
  assert.equal(catalogRequests, 1)
})

test('session initialization ignores an old identity after replacement login', async t => {
  let releaseIdentity
  let identityRequests = 0
  let catalogRequests = 0
  const identityGate = new Promise(resolve => { releaseIdentity = resolve })
  const sessionA = { id: 101, username: 'session-A', role: 'user', conversation_mode: 'single', must_change_password: false }
  const sessionB = { id: 202, username: 'session-B', role: 'user', conversation_mode: 'single', must_change_password: false }
  const { app } = await mountApp(t, {
    identity: null,
    fetchHandler: async url => {
      if (url === '/api/identity/csrf/') return { ok: true, status: 200 }
      if (url === '/api/identity/me/') {
        identityRequests++
        return identityRequests === 1 ? identityGate : { ok: true, status: 200, json: async () => sessionB }
      }
      if (url === '/api/identity/login/') return { ok: true, status: 200 }
      if (url === '/api/knowledge-bases/') { catalogRequests++; return { ok: true, status: 200, json: async () => ({ results: [{ id: 8, name: 'B library' }] }) } }
      throw new Error(`Unexpected session request: ${url}`)
    },
  })
  globalThis.document.cookie = 'csrftoken=session-regression'
  assert.equal(identityRequests, 1)
  assert.equal(catalogRequests, 0)
  app.loginUsername.value = 'session-B'
  app.password.value = 'synthetic-password'
  await app.signIn()
  assert.equal(app.authenticatedUsername.value, 'session-B')
  assert.equal(app.authenticatedUserId.value, 202)
  assert.deepEqual(app.libraries.value, [{ id: 8, name: 'B library' }])
  assert.equal(app.libraryId.value, '8')
  assert.equal(catalogRequests, 1)
  app.activeSection.value = 'documents'
  app.error.value = 'current B notice'
  releaseIdentity({ ok: true, status: 200, json: async () => sessionA })
  await settle()
  assert.equal(app.authenticatedUsername.value, 'session-B')
  assert.equal(app.authenticatedUserId.value, 202)
  assert.deepEqual(app.libraries.value, [{ id: 8, name: 'B library' }])
  assert.equal(app.libraryId.value, '8')
  assert.equal(app.activeSection.value, 'documents')
  assert.equal(app.error.value, 'current B notice')
  assert.equal(catalogRequests, 1)
})
