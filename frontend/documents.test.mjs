import { test } from 'node:test'
import assert from 'node:assert/strict'
import { loadAppComponent, prepareAppBrowser, singleIdentity, settle, saveGlobals } from './tests/app-fixture.mjs'

async function setupDocuments(t) {
  saveGlobals(t)
  delete globalThis.window
  delete globalThis.document
  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ results: [] }) })
  globalThis.EventSource = class { addEventListener() {} close() {} }
  prepareAppBrowser({ identity: singleIdentity })
  const { component } = await loadAppComponent('documents')
  const app = component.setup()
  await settle()
  app.libraryId.value = '7'
  return app
}

test('standard scope is shared by search and questions and frozen before CSRF', async t => {
  const app = await setupDocuments(t)
  app.libraries.value = [{ id: 7, project: 31 }]
  app.query.value = 'GB/T 1234'
  app.standardAsOf.value = '2025-01-02'
  app.standardProjectBasis.value = true
  app.standardRegion.value = 'CN-BJ'
  app.standardPurpose.value = 'DESIGN'
  const calls = []
  let releaseCsrf
  globalThis.document.cookie = 'csrftoken=scope-test'
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    if (url.endsWith('/csrf/')) return new Promise(resolve => { releaseCsrf = resolve })
    return { ok: true, status: 200, json: async () => options.method === 'POST' ? { id: 22, conversation_id: 12, status: 'queued' } : { results: [] } }
  }
  await app.search()
  const params = new URL(calls[0].url, 'http://localhost').searchParams
  assert.equal(params.get('as_of'), '2025-01-02')
  assert.equal(params.get('applicable_project_id'), '31')
  assert.equal(params.get('region_code'), 'CN-BJ')
  assert.equal(params.get('purpose_code'), 'DESIGN')
  const question = app.ask()
  await settle(2)
  app.standardAsOf.value = '2026-10-07'; app.standardRegion.value = 'CN-SH'
  releaseCsrf({ ok: true, status: 200 })
  await question
  const body = JSON.parse(calls.find(call => call.url === '/api/conversation/runs/').options.body)
  assert.deepEqual(body, { question: 'GB/T 1234', knowledge_base_id: 7, temporal_mode: 'historical',
    as_of: '2025-01-02', applicable_project_id: 31, region_code: 'CN-BJ', purpose_code: 'DESIGN' })
})

test('empty standard conditions preserve default requests and library changes clear the scope', async t => {
  const app = await setupDocuments(t)
  app.query.value = '默认范围'
  const calls = []
  globalThis.document.cookie = 'csrftoken=scope-test'
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, status: 200, json: async () => options.method === 'POST' ? { id: 22, conversation_id: 12, status: 'queued' } : { results: [] } }
  }
  await app.search(); await app.ask()
  assert.equal(new URL(calls[0].url, 'http://localhost').searchParams.has('as_of'), false)
  assert.deepEqual(JSON.parse(calls.find(call => call.url === '/api/conversation/runs/').options.body),
    { question: '默认范围', knowledge_base_id: 7 })
  app.standardAsOf.value = '2025-01-02'; app.standardProjectBasis.value = true
  app.standardRegion.value = 'CN-BJ'; app.standardPurpose.value = 'DESIGN'
  app.libraryId.value = '8'; app.onLibraryChange()
  assert.equal(app.standardAsOf.value, '')
  assert.equal(app.standardProjectBasis.value, false)
  assert.equal(app.standardRegion.value, '')
  assert.equal(app.standardPurpose.value, '')
})

test('questions reject partial project applicability before sending requests or clearing existing answers', async t => {
  for (const scope of [{ region: 'CN-BJ', purpose: 'DESIGN', project: false },
    { region: '', purpose: '', project: true }, { region: 'CN-BJ', purpose: '', project: true }]) {
    const app = await setupDocuments(t)
    app.libraries.value = [{ id: 7, project: 31 }]
    app.query.value = '标准适用性'
    app.standardRegion.value = scope.region; app.standardPurpose.value = scope.purpose
    app.standardProjectBasis.value = scope.project
    app.answer.value = 'existing answer'
    const calls = []
    globalThis.document.cookie = 'csrftoken=scope-test'
    globalThis.fetch = async (url, options = {}) => {
      calls.push({ url, options })
      return { ok: true, status: 200, json: async () => ({ id: 22, conversation_id: 12, status: 'queued' }) }
    }
    await app.ask()
    assert.equal(calls.length, 0, 'partial applicability must not be posted')
    assert.match(app.error.value, /项目.*地域.*用途/)
    assert.equal(app.answer.value, 'existing answer')
    assert.equal(app.running.value, false)
  }
})

test('document pagination refuses invalid directions and boundary requests', async t => {
  const app = await setupDocuments(t)
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    return { ok: true, status: 200, json: async () => ({ results: [], has_next: false }) }
  }
  await app.changeDocumentPage(-1)
  await app.changeDocumentPage(1)
  await app.changeDocumentPage(2)
  assert.equal(calls.length, 0)
  app.documentOffset.value = 1_000_000
  app.documentHasNext.value = true
  await app.changeDocumentPage(1)
  assert.equal(calls.length, 0)
  app.documentOffset.value = 0
  app.documentHasNext.value = true
  await app.changeDocumentPage(1)
  assert.equal(new URL(calls[0], 'http://localhost').searchParams.get('offset'), '50')
  assert.equal(app.documentOffset.value, 50)
  assert.equal(app.documentHasNext.value, false)
})

test('applying document filters resets pagination and ignores a late previous page', async t => {
  const app = await setupDocuments(t)
  const pending = []
  globalThis.fetch = url => new Promise(resolve => pending.push({ url, resolve }))
  app.documentOffset.value = 100
  const oldPage = app.refreshSection('documents')
  app.documentQuery.value = '投影仪 & A-101'
  app.documentStatus.value = 'review'
  const newPage = app.applyDocumentFilters()
  assert.equal(app.documentOffset.value, 0)
  const params = new URL(pending[1].url, 'http://localhost').searchParams
  assert.equal(params.get('q'), '投影仪 & A-101')
  assert.equal(params.get('status'), 'review')
  assert.equal(params.get('knowledge_base_id'), '7')
  pending[1].resolve({ ok: true, status: 200, json: async () => ({ results: [{ id: 2 }], has_next: false }) })
  await newPage
  pending[0].resolve({ ok: true, status: 200, json: async () => ({ results: [{ id: 1 }], has_next: true }) })
  await oldPage
  assert.deepEqual(app.documents.value, [{ id: 2 }])
  assert.equal(app.documentHasNext.value, false)
  assert.equal(app.loadingSection.value, false)
})

test('document refresh failure clears rows and pagination and switching libraries resets filters', async t => {
  const app = await setupDocuments(t)
  app.documents.value = [{ id: 1 }]
  app.documentHasNext.value = true
  globalThis.fetch = async () => ({ ok: false, status: 403 })
  await app.refreshSection('documents')
  assert.deepEqual(app.documents.value, [])
  assert.equal(app.documentHasNext.value, false)
  assert.equal(app.loadingSection.value, false)
  assert.ok(app.error.value)
  app.documentOffset.value = 100
  app.documentQuery.value = 'old filter'
  app.documentStatus.value = 'review'
  app.libraryId.value = '8'
  app.onLibraryChange()
  assert.equal(app.documentOffset.value, 0)
  assert.equal(app.documentQuery.value, '')
  assert.equal(app.documentStatus.value, '')
})

test('export sends only selected immutable versions with CSRF and suppresses duplicates', async t => {
  const app = await setupDocuments(t)
  app.libraries.value = [{ id: 7 }]
  const calls = [], downloads = []
  globalThis.document.cookie = 'csrftoken=export-token'
  globalThis.document.createElement = () => ({ click() { downloads.push(this.download) } })
  globalThis.window.setTimeout = callback => callback()
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/zip', 'Content-Length': '3' }), blob: async () => new Blob(['zip']) }
  }
  await Promise.all([app.exportDocuments([12, 13, 12]), app.exportDocuments([12])])
  const request = calls.find(call => call.url === '/api/documents/exports/')
  assert.deepEqual(JSON.parse(request.options.body), { knowledge_base_id: 7, version_ids: [12, 13] })
  assert.equal(request.options.headers['X-CSRFToken'], 'export-token')
  assert.equal(calls.filter(call => call.url === '/api/documents/exports/').length, 1)
  assert.deepEqual(downloads, ['knowledge-base-7.zip'])
  assert.equal(app.exportPending.value, false)
})

test('export rejects incomplete responses and never downloads after a workspace change', async t => {
  const app = await setupDocuments(t)
  app.libraries.value = [{ id: 7 }, { id: 8 }]
  const downloads = []
  globalThis.document.cookie = 'csrftoken=export-token'
  globalThis.document.createElement = () => ({ click: () => downloads.push(true) })
  globalThis.window.setTimeout = callback => callback()
  globalThis.fetch = async () => ({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/zip', 'Content-Length': '100' }), blob: async () => new Blob(['truncated']) })
  await app.exportDocuments([12])
  assert.deepEqual(downloads, [])
  assert.match(app.error.value, /不完整/)
  let release, signal
  globalThis.fetch = async (url, options = {}) => {
    if (url !== '/api/documents/exports/') return { ok: true, status: 200, json: async () => ({ results: [] }) }
    signal = options.signal
    return new Promise(resolve => { release = resolve })
  }
  const pending = app.exportDocuments([12])
  await settle(2)
  app.libraryId.value = '8'; app.onLibraryChange()
  assert.equal(signal.aborted, true)
  release({ ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/zip', 'Content-Length': '3' }), blob: async () => new Blob(['zip']) })
  await pending
  assert.deepEqual(downloads, [])
  assert.equal(app.exportPending.value, false)
})
