import { prepareAppBrowser } from './tests/app-fixture.mjs'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { compileTemplate, parse } from '@vue/compiler-sfc'
import { stripTypeScriptTypes } from 'node:module'
import * as Vue from 'vue'

async function setupRecovery({ autoAsk = true } = {}) {
  const calls = []; const streams = []
  let nextRunId = 41
  const previewPayload = { id: 17, knowledge_base_id: 7, source_sha256: 'f'.repeat(64),
    name: '压力资料.txt', version: 3, content_type: 'text/plain', preview_available: true,
    text: '压力为10 MPa。', artifact: { id: 9, generation: 1 } }
  let status = () => ({ id: 41, status: 'running', answer: '', citations: [], last_event_sequence: 5 })
  globalThis.document = { cookie: 'csrftoken=recovery-test' }
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    if (url === '/api/identity/me/') return { ok: true, json: async () => ({ id: 1, username: 'local-test', role: 'user', conversation_mode: 'single', must_change_password: false }) }
    if (url === '/api/conversation/runs/') {
      const id = nextRunId++
      return { ok: true, json: async () => ({ id, conversation_id: 501, status: 'queued' }) }
    }
    if (url.startsWith('/api/documents/versions/17/preview/?')) return { ok: true, json: async () => previewPayload }
    if (url.startsWith('/api/search')) return { ok: true, json: async () => ({ results: [] }) }
    if (url === '/api/conversation/runs/41/cancel/') return { ok: true, json: async () => ({ id: 41, status: 'cancelled' }) }
    if (url === '/api/conversation/runs/41/') {
      const payload = await status(options)
      return payload?.response || { ok: true, json: async () => payload }
    }
    return { ok: true, json: async () => ({ results: [{ id: 7, name: 'test-library' }] }) }
  }
  globalThis.EventSource = class {
    constructor(url) { this.url = url; this.handlers = {}; streams.push(this) }
    addEventListener(name, handler) { (this.handlers[name] ||= []).push(handler) }
    emit(name, sequence = '', payload = undefined) {
      for (const handler of this.handlers[name] || []) handler({ lastEventId: String(sequence),
        data: payload === undefined ? '' : JSON.stringify(payload) })
    }
    close() { this.closed = true }
  }
  prepareAppBrowser()
  const { descriptor } = parse(await readFile(new URL('./src/App.vue', import.meta.url), 'utf8'))
  const source = descriptor.script.content.replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
    .replace("from './features/conversation/turnTasks'", `from '${new URL('./src/features/conversation/turnTasks.ts', import.meta.url).href}'`)
    .replace("from './features/documents/useDocumentPreview'", `from '${new URL('./src/features/documents/useDocumentPreview.ts', import.meta.url).href}'`)
    .replace("from './features/access/accessErrors'", `from '${new URL('./src/features/access/accessErrors.ts', import.meta.url).href}'`)
    .replace(/^import (\w+) from ['"].+\.vue['"]$/gm, 'const $1 = {}')
    .replace(/from (['"])([^'"]+)\1/g, (all, quote, specifier) => specifier.startsWith('.')
      ? `from '${new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, new URL('./src/App.vue', import.meta.url)).href}'` : all)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source)).toString('base64')}`)).default
  const app = component.setup()
  await new Promise(resolve => setImmediate(resolve))
  app.libraryId.value = '7'; app.query.value = '测试压力'
  if (autoAsk) {
    await app.ask()
    streams[0].emit('retrieval', 1, { status: 'complete' })
    streams[0].emit('answer', 2, { text: '压力为' })
  }
  return { app, calls, streams, component, template: descriptor.template.content,
    setStatus(value) { status = typeof value === 'function' ? value : () => value } }
}

const settle = () => new Promise(resolve => setImmediate(resolve))

// Execute the real compiled template and handlers without claiming browser/DOM coverage.
async function questionView({ app, component, template }) {
  const compiled = compileTemplate({ source: template, filename: 'App.vue', id: 'question-regression',
    compilerOptions: { expressionPlugins: ['typescript'] } })
  assert.deepEqual(compiled.errors, [])
  const code = stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))
  const { render } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)
  return () => {
    let tree
    const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} })
    const host = renderer.createApp({ components: component.components,
      render() { tree = render(Vue.proxyRefs(app), []); return null } })
    host.mount({}); host.unmount()
    const path = []
    function findForm(node, parents = []) {
      if (!node || typeof node !== 'object') return false
      if (node.type === 'form' && node.props?.onSubmit) { path.push(...parents, node); return true }
      return Array.isArray(node.children) && node.children.some(child => findForm(child, [...parents, node]))
    }
    assert.equal(findForm(tree), true, 'The visible question area must have a submit form')
    return path.slice(0, -1).reverse().find(node => ['article', 'section'].includes(node.type))
  }
}

function questionNodes(node) {
  if (!node || typeof node !== 'object') return []
  return [node, ...(Array.isArray(node.children) ? node.children.flatMap(questionNodes) : [])]
}

function questionText(node) {
  if (typeof node === 'string') return node
  if (!node || typeof node !== 'object') return ''
  return typeof node.children === 'string' ? node.children
    : Array.isArray(node.children) ? node.children.map(questionText).join(' ') : ''
}

for (const section of ['workspace', 'search']) {
  test(`${section} question submit streams one run with progress, answer and clickable evidence`, async () => {
    const fixture = await setupRecovery({ autoAsk: false })
    const { app, calls, streams } = fixture
    app.activeSection.value = section
    const view = await questionView(fixture)
    const area = view()
    const input = questionNodes(area).find(node => node.type === 'input' && node.props?.['onUpdate:modelValue'])
    assert.ok(input, 'The question must be entered through the compiled input binding')
    input.props['onUpdate:modelValue']('设计压力是多少？')
    const form = questionNodes(area).find(node => node.type === 'form')
    let prevented = false
    await form.props.onSubmit({ preventDefault() { prevented = true } })
    assert.equal(prevented, true)
    const creates = calls.filter(call => call.url === '/api/conversation/runs/' && call.options.method === 'POST')
    assert.equal(creates.length, 1, 'Submitting the question must create one conversation run')
    assert.equal(calls.filter(call => call.url.startsWith('/api/search')).length, 0)
    assert.deepEqual(JSON.parse(creates[0].options.body), { question: '设计压力是多少？', knowledge_base_id: 7 })
    assert.equal(streams.length, 1)
    assert.equal(streams[0].url, '/api/conversation/stream/?run_id=41&after=0')
    streams[0].emit('retrieval', 1, { status: 'complete' })
    assert.match(questionText(view()), /正在检索证据/)
    streams[0].emit('answer', 2, { text: '压力为' })
    assert.match(questionText(view()), /压力为/)
    streams[0].emit('answer', 3, { text: '10 MPa。' })
    const citation = { chunk_id: 'evidence:3', version_id: 17, locator: {
      artifact_id: 9, generation: 1, source_sha256: 'f'.repeat(64), knowledge_base_id: 7, section: '3.2' } }
    streams[0].emit('citation', 4, { citations: [citation] })
    const evidence = questionNodes(view()).find(node => node.type === 'button' && questionText(node).includes('evidence:3'))
    assert.ok(evidence, 'Evidence must be visible in the question area before completion')
    await evidence.props.onClick()
    const previewCall = calls.find(call => call.url.startsWith('/api/documents/versions/17/preview/?'))
    assert.ok(previewCall, 'The compiled evidence click must invoke the existing preview helper')
    const params = new URL(previewCall.url, 'http://fixture.invalid').searchParams
    assert.equal(params.get('artifact_id'), '9'); assert.equal(params.get('generation'), '1')
    assert.equal(params.get('knowledge_base_id'), '7'); assert.equal(params.get('source_sha256'), 'f'.repeat(64))
    assert.equal(previewCall.options.credentials, 'same-origin')
    assert.equal(app.preview.value?.id, 17); assert.equal(app.previewError.value, '')
    streams[0].emit('complete', 5, { answer: '压力为10 MPa。', citations: [citation] })
    assert.match(questionText(view()), /压力为10 MPa。/)
    assert.match(questionText(view()), /已完成/)
    assert.match(questionText(view()), /evidence:3/)
    assert.equal(calls.filter(call => call.url === '/api/conversation/runs/').length, 1)
    assert.equal(streams[0].closed, true)
    app.closePreview()
  })
}

test('a new question after a completed run clears the previous evidence preview', async () => {
  const { app, calls, streams } = await setupRecovery()
  streams[0].emit('complete', 3, { answer: '压力为10 MPa。', citations: [] })
  await app.previewVersion(17, {})
  assert.equal(app.preview.value?.id, 17, 'The previous preview must have opened successfully')
  assert.equal(app.previewError.value, '')
  app.query.value = '下一份资料的压力是多少？'
  await app.ask()
  assert.equal(calls.filter(call => call.url === '/api/conversation/runs/').length, 2)
  assert.equal(streams.length, 2)
  assert.equal(streams[1].url, '/api/conversation/stream/?run_id=42&after=0')
  assert.equal(app.preview.value, null, 'The new run must not retain the old run evidence preview')
})

test('recovery reconnects the same run from received cursor and retains partial Chinese text', async () => {
  const { app, calls, streams } = await setupRecovery()
  streams[0].emit('error')
  await settle()
  assert.equal(streams.length, 2, 'Disconnected stream must reconnect to the existing run')
  assert.equal(streams[0].closed, true)
  assert.equal(streams[1].url, '/api/conversation/stream/?run_id=41&after=2')
  assert.equal(app.answer.value, '压力为', 'Running status must not replace text with its incomplete database snapshot')
  streams[1].emit('answer', 3, { text: '10 MPa。' })
  streams[1].emit('answer', 3, { text: '10 MPa。' })
  streams[1].emit('complete', 5, { answer: '压力为10 MPa。', citations: [] })
  assert.equal(app.answer.value, '压力为10 MPa。')
  assert.equal(app.runStatus.value, 'completed')
  assert.equal(calls.filter(call => call.url === '/api/conversation/runs/').length, 1)
})

test('running replays reconnect silently without resume buttons or b-badge kicker', async () => {
  const { app, calls, streams, template } = await setupRecovery()
  for (let attempt = 0; attempt < 5; attempt += 1) {
    streams.at(-1).emit('error')
    await settle()
  }
  assert.equal(streams.length, 3, 'Only two synchronous reconnects follow the initial stream before backoff')
  assert.equal(streams.at(-1).closed, true)
  assert.equal(app.runStatus.value, 'disconnected')
  assert.equal(app.answer.value, '压力为')
  assert.equal(app.error.value, '')
  const statusCalls = calls.filter(call => call.url === '/api/conversation/runs/41/').length
  assert.equal(statusCalls, 2)
  await app.ask()
  assert.equal(calls.filter(call => call.url === '/api/conversation/runs/').length, 1,
    'A disconnected unfinished run cannot silently become a second generation')
  assert.doesNotMatch(template, /恢复同一次问答/)
  assert.doesNotMatch(template, /问答仍在服务器执行/)
  assert.doesNotMatch(template, /查询运行状态/)
  assert.doesNotMatch(template, /重试加载对话/)
  assert.doesNotMatch(template, /attentionLabel\(runStatus\)/)
  const projectSidebarSource = await readFile(new URL('./src/features/conversation/ConversationProjectSidebar.vue', import.meta.url), 'utf8')
  assert.doesNotMatch(projectSidebarSource, />重试</)
  const css = await readFile(new URL('./src/workspace.css', import.meta.url), 'utf8')
  assert.doesNotMatch(css, /\.conversation-answer > \.panel-kicker::before/)
  await app.cancelAsk()
  assert.equal(app.error.value, '')
})

test('status queries retain active stream and cursor while terminal status calibrates the full answer', async () => {
  const { app, streams, setStatus } = await setupRecovery()
  await app.recoverRun(false)
  assert.equal(streams.length, 1)
  assert.notEqual(streams[0].closed, true)
  assert.equal(app.answer.value, '压力为')
  streams[0].emit('answer', 3, { text: '10 MPa。' })
  assert.equal(app.answer.value, '压力为10 MPa。')
  setStatus({ id: 41, status: 'completed', answer: '压力为10 MPa（校准）。', citations: [], last_event_sequence: 6 })
  await app.recoverRun(false)
  assert.equal(app.answer.value, '压力为10 MPa（校准）。')
  assert.equal(app.runStatus.value, 'completed')
  assert.equal(streams[0].closed, true)
})

test('cancellation aborts pending same-run recovery and its late reply cannot reopen the stream', async () => {
  const { app, streams, setStatus } = await setupRecovery()
  let release; let signal
  setStatus(options => { signal = options.signal; return new Promise(resolve => { release = resolve }) })
  const recovery = app.recoverRun()
  await app.cancelAsk()
  assert.equal(app.runStatus.value, 'cancelled')
  assert.equal(signal?.aborted, true)
  release({ id: 41, status: 'running', answer: 'late secret', citations: [], last_event_sequence: 8 })
  await recovery
  assert.equal(app.runStatus.value, 'cancelled')
  assert.equal(streams.length, 1)
  assert.notEqual(app.answer.value, 'late secret')
})

test('workspace change and logout abort recovery and suppress delayed prior-run responses', async () => {
  for (const change of ['workspace', 'logout']) {
    const { app, setStatus } = await setupRecovery()
    let release; let signal
    setStatus(options => { signal = options.signal; return new Promise(resolve => { release = resolve }) })
    const recovery = app.recoverRun()
    if (change === 'workspace') { app.libraryId.value = '8'; app.onLibraryChange() }
    else await app.signOut()
    assert.equal(signal?.aborted, true, `${change} must cancel the status request`)
    release({ id: 41, status: 'completed', answer: 'old workspace secret', citations: [], last_event_sequence: 9 })
    await recovery
    assert.equal(app.runId.value, null)
    assert.equal(app.answer.value, '')
  }
})

test('transient status failure preserves received evidence but revocation clears it', async () => {
  const { app, setStatus } = await setupRecovery()
  app.citations.value = [{ chunk_id: 'evidence:3' }]
  setStatus(() => { throw new TypeError('connection lost') })
  await app.recoverRun(false)
  assert.equal(app.answer.value, '压力为')
  assert.equal(app.citations.value.length, 1)
  assert.equal(app.runStatus.value, 'disconnected')
  setStatus({ response: { ok: false, status: 404 } })
  await app.recoverRun(false)
  assert.equal(app.answer.value, '')
  assert.deepEqual(app.citations.value, [])
  assert.equal(app.runStatus.value, 'failed')
})

test('a persisted access revocation event clears displayed evidence and closes the stream', async () => {
  for (const reason of ['access_revoked', 'cancelled_or_access_revoked']) {
    const { app, streams } = await setupRecovery()
    app.citations.value = [{ chunk_id: 'evidence:3' }]
    streams[0].emit('cancelled', 3, { reason })
    assert.equal(app.answer.value, '')
    assert.deepEqual(app.citations.value, [])
    assert.equal(app.runStatus.value, 'cancelled')
    assert.equal(streams[0].closed, true)
  }
})

test('a cancellation rejection that reports revoked access hides the old evidence', async () => {
  const { app, streams } = await setupRecovery()
  const previous = globalThis.fetch
  globalThis.fetch = async (url, options) => url.endsWith('/cancel/')
    ? { ok: false, status: 404 } : previous(url, options)
  app.citations.value = [{ chunk_id: 'evidence:3' }]
  await app.cancelAsk()
  assert.equal(app.answer.value, '')
  assert.deepEqual(app.citations.value, [])
  assert.equal(app.runStatus.value, 'failed')
  assert.equal(streams[0].closed, true)
})

test('malformed successful status is rejected rather than treated as a transient connection failure', async () => {
  const { app, setStatus } = await setupRecovery()
  setStatus(() => null)
  await app.recoverRun(false)
  assert.equal(app.answer.value, '')
  assert.equal(app.runStatus.value, 'failed')
  assert.match(app.error.value, /当前问答不一致/)
})

test('unconfirmed stop reconciles a terminal run that completed while disconnected', async () => {
  const { app, calls, streams, setStatus } = await setupRecovery()
  setStatus({ response: { ok: false, status: 503 } })
  streams[0].emit('error')
  await settle()
  const previous = globalThis.fetch
  globalThis.fetch = async (...args) => args[0].endsWith('/cancel/')
    ? { ok: false, status: 409 } : previous(...args)
  setStatus({ id: 41, status: 'completed', answer: '压力为10 MPa。', citations: [], last_event_sequence: 6 })
  await app.cancelAsk()
  await settle()
  assert.equal(app.runStatus.value, 'completed')
  assert.equal(app.answer.value, '压力为10 MPa。')
  assert.equal(streams.length, 1)
  assert.equal(calls.filter(call => call.url === '/api/conversation/runs/').length, 1)
})

test('unconfirmed stop returns to recovery when the cancel and status endpoints both return 503', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const { app, calls, streams, setStatus } = await setupRecovery()
  setStatus({ response: { ok: false, status: 503 } })
  streams[0].emit('error')
  await settle()
  const previous = globalThis.fetch
  globalThis.fetch = async (...args) => args[0].endsWith('/cancel/')
    ? { ok: false, status: 503 } : previous(...args)
  await app.cancelAsk()
  await settle()
  assert.equal(app.runStatus.value, 'disconnected')
  assert.equal(app.answer.value, '压力为')
  setStatus({ id: 41, status: 'running', answer: '', citations: [], last_event_sequence: 2,
    stream_prefix: { answer: '压力为', citations: [] } })
  t.mock.timers.tick(1500)
  await settle()
  assert.equal(streams[1]?.url, '/api/conversation/stream/?run_id=41&after=2')
  assert.equal(calls.filter(call => call.url === '/api/conversation/runs/').length, 1)
  streams[1].emit('complete', 6, {answer: '压力为10 MPa。', citations: []})
})
