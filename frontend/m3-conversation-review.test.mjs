import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { isConversationClarification, isConversationComparison, isConversationRunArtifacts } from './src/features/conversation/conversationArtifacts.ts'

const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate) }
const children = tree => Array.isArray(tree.children) ? tree.children : tree.children && typeof tree.children === 'object' ? Object.values(tree.children).filter(value => typeof value === 'function').flatMap(slot => slot()) : []
const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : !tree || typeof tree !== 'object' ? [] : [tree, ...children(tree).flatMap(nodes)]
const text = tree => Array.isArray(tree) ? tree.map(text).join(' ') : typeof tree === 'string' ? tree : !tree || typeof tree !== 'object' ? '' : typeof tree.children === 'string' ? tree.children : text(children(tree))
const event = fields => ({ preventDefault() {}, stopPropagation() {}, ...fields })
const invoke = (fn, value) => Array.isArray(fn) ? Promise.all(fn.map(f => f(value))) : fn?.(value)
const button = (view, name) => nodes(view.tree()).find(node => node.type === 'button' && (node.props?.['aria-label'] || text(node)).trim() === name)
async function click(node) { assert.ok(node, 'Actual rendered action required'); assert.ok(node.props?.disabled !== true && node.props?.disabled !== ''); await invoke(node.props?.onClick, event()); await settle() }
const reply = (data, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const comparison = { schema_version: 1, coverage: 'retrieved_excerpt_only', status: 'completed', message: 'Only retrieved excerpts', rows: [{ item: '<script>ITEM</script>', classification: 'different', left: { evidence_id: 'evidence:11', quote: '<img src=x onerror=evil()> LEFT', version_id: 11, locator: { section: 'L' } }, right: { evidence_id: 'evidence:12', quote: 'RIGHT', version_id: 12, locator: { section: 'R' } }, note: 'Human review' }] }
let serial = 0
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `m3-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8')), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true }).content : descriptor.script.content
  source = source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`).replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '').replace(/from (['"])([^'"]+)\1/g, (_, quote, specifier) => `from '${specifier.startsWith('.') ? new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, url).href : import.meta.resolve(specifier)}'`)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// ${serial++}`).toString('base64')}`)).default
  let render
  if (!inline) { const compiled = compileTemplate({ source: descriptor.template.content, filename: relative, id, compilerOptions: { expressionPlugins: ['typescript'] } }); assert.deepEqual(compiled.errors, []); render = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))).toString('base64')}`)).render }
  return { component, render }
}
async function fixture(t) {
  const keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage', 'HTMLElement'], saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]), owned = [], calls = [], streams = []
  const values = new Map(), storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} }), classes = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.HTMLElement = class {}; globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=m3-review', hidden: false, activeElement: null, documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classes(), setAttribute() {} }, body: { style: style(), classList: classes() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'), history: { replaceState() {} }, navigator: { userAgent: 'M3 component review' }, matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  const state = { status: 'completed', extra: null }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), method = options.method || 'GET'; calls.push({ url, method, options })
    if (state.extra) { const response = await state.extra(url, options); if (response) return response }
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/') return reply({ id: 71, username: 'm3-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false })
    if (url === '/api/identity/csrf/') return reply({})
    if (url === '/api/conversation/history/' || url.startsWith('/api/conversation/history/?view=sidebar')) return reply({ results: [], next_cursor: null })
    if (url === '/api/conversation/history/501/scope/') return reply({ version: 'conversation-scope/v1', conversation_id: 501, conversation_revision: 3, project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'all' } })
    if (url === '/api/conversation/runs/' && method === 'POST') return reply({ id: 701, conversation_id: 501, scope_mode: 'auto', knowledge_base_id: null, status: 'queued' })
    if (url === '/api/conversation/runs/701/cancel/') return reply({ id: 701, status: 'cancelled' })
    if (url === '/api/conversation/runs/701/') return reply({ id: 701, status: state.status, answer: 'DELIVERED', citations: [], last_event_sequence: 4 })
    if (url.includes('/preview/')) return reply({ id: 11, knowledge_base_id: 1, source_sha256: 'a'.repeat(64), name: 'source.txt', version: 1, content_type: 'text/plain', preview_available: true, text: 'ACTUAL PREVIEW', truncated: false })
    throw new Error(`Unexpected controlled request: ${method} ${url}`)
  }
  globalThis.EventSource = class { constructor(url) { this.url = url; this.listeners = {}; this.closed = false; streams.push(this) } addEventListener(kind, fn) { this.listeners[kind] = fn } close() { this.closed = true } async emit(kind, payload, id) { await this.listeners[kind]?.({ data: JSON.stringify(payload), lastEventId: String(id) }); await settle() } }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  async function mount(relative, props = {}) {
    const d = await definition(relative), reactiveProps = Vue.reactive(props), treeRef = Vue.shallowRef(); let state
    const component = { ...d.component, setup(p, context) { const instance = Vue.getCurrentInstance(); state = d.component.setup(p, context); return () => { treeRef.value = typeof state === 'function' ? state(instance.proxy, []) : d.render(Vue.proxyRefs(state), []); return null } } }
    const app = renderer.createApp({ setup: () => () => Vue.h(component, reactiveProps) }); app.mount({}); let alive = true
    const unmount = () => { if (alive) { alive = false; app.unmount(); treeRef.value = null } }; owned.push(unmount); await settle()
    return { tree: () => treeRef.value, props: reactiveProps, state: () => state, unmount }
  }
  t.after(async () => { for (const dispose of owned.reverse()) dispose(); await settle(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const app = await mount('./src/App.vue'); await click(button(app, '新聊天'))
  const picker = nodes(app.tree()).find(node => node.type?.__reviewStub === 'ConversationModelPicker')
  assert.ok(picker); await invoke(picker.props.onSelect, { profile_id: 7, revision: 2 }); await invoke(picker.props.onReady, true); await settle()
  const send = async (question = 'Compare authorized evidence') => {
    const input = nodes(app.tree()).find(node => node.type === 'textarea' && node.props?.id === 'conversation-question')
    assert.ok(input); await invoke(input.props['onUpdate:modelValue'], question)
    const form = nodes(app.tree()).find(node => node.type === 'form' && String(node.props?.class).includes('conversation-composer'))
    await invoke(form.props.onSubmit, event()); await settle(); return streams.at(-1)
  }
  return { app, calls, streams, state, mount, send }
}

test('long comparison rows survive live and history, malformed final rows are rejected', async t => {
  const f = await fixture(t), stream = await f.send()
  const row = comparison.rows[0]
  const rows = Array.from({ length: 21 }, (_, i) => ({ ...row, item: '核对'.repeat(110) + i,
    left: { ...row.left, quote: '适用条件。'.repeat(420) }, note: '详细说明。'.repeat(210) + '末项' + i }))
  const data = { ...comparison, rows }
  assert.equal(isConversationRunArtifacts({ steps: [], comparison: data, reasoning_deferred: false }), true)
  await stream.emit('comparison', data, 1)
  assert.equal(f.app.state().runComparison.value?.rows.at(-1).note, rows.at(-1).note)
  for (const change of [{ item: ' ' }, { note: 1 }, { left: row.right }, { left: { ...row.left, quote: '' } }]) {
    const invalid = { ...data, rows: [...rows.slice(0, -1), { ...rows.at(-1), ...change }] }
    assert.equal(isConversationComparison(invalid), false)
  }
})

test('long generated clarification must still be a nonblank question', () => {
  const request = { schema_version: 1, request_id: '12345678-1234-1234-1234-123456789abc', revision: 1,
    kind: 'missing_condition', question: '还需要确认的条件。'.repeat(300), options: [],
    selection_min: 0, selection_max: 0, expires_at: '2030-01-01T00:00:00Z' }
  assert.equal(isConversationClarification(request), true)
  assert.equal(isConversationClarification({ ...request, question: ' ' }), false)
  assert.equal(isConversationClarification({ ...request, question: 0 }), false)
})

test('M3 actual App comparison omits retired kind selector renders evidence cards and keeps original preview', async t => {
  const f = await fixture(t), stream = await f.send()
  const create = f.calls.find(call => call.method === 'POST')
  assert.deepEqual(JSON.parse(create.options.body), { question: 'Compare authorized evidence', model_choice: { profile_id: 7, revision: 2 } })
  assert.equal(nodes(f.app.tree()).some(node => node.type === 'select' && nodes(node).some(option => option.props?.value === 'compare')), false)
  let id = 0
  for (const step_id of ['scope_resolution', 'retrieval', 'evidence_validation', 'answer_generation']) {
    await stream.emit('step', { step_id, status: 'started', elapsed_ms: 0 }, ++id)
    await stream.emit('step', { step_id, status: 'completed', elapsed_ms: 2 }, ++id)
  }
  await stream.emit('comparison', comparison, ++id)
  await stream.emit('complete', { answer: 'DELIVERED', citations: [] }, ++id)
  assert.equal(f.app.state().runStatus.value, 'completed'); assert.equal(stream.closed, true)
  const child = nodes(f.app.tree()).find(node => node.type?.__reviewStub === 'ConversationRunArtifacts')
  assert.ok(child); const cards = await f.mount('./src/features/conversation/ConversationRunArtifacts.vue', { ...child.props })
  assert.match(text(cards.tree()), /模型建议.*待人工核对/); assert.match(text(cards.tree()), /<img src=x onerror=evil\(\)> LEFT/)
  assert.equal(nodes(cards.tree()).some(node => node.type === 'script' || node.type === 'img'), false)
  await click(button(cards, '查看引用 · 版本 11'))
  assert.ok(f.calls.some(call => call.url.includes('/11/preview/')))
  assert.equal(f.app.state().preview.value.text, 'ACTUAL PREVIEW')
})

test('M3 actual App explicit stop settles active trace and discards old stream events', async t => {
  const f = await fixture(t), stream = await f.send()
  await stream.emit('step', { step_id: 'scope_resolution', status: 'started', elapsed_ms: 0 }, 1)
  assert.equal(f.app.state().runSteps.value[0].status, 'started')
  await click(button(f.app, '停止生成'))
  assert.equal(f.app.state().runStatus.value, 'cancelled')
  assert.equal(f.app.state().runSteps.value[0].status, 'cancelled', 'Confirmed explicit stop must not leave the actual task trace showing in progress')
  await stream.emit('comparison', comparison, 2)
  assert.equal(f.app.state().runComparison.value, null)
  await click(button(f.app, '新聊天')); await f.send('Find authorized evidence')
  assert.deepEqual(JSON.parse(f.calls.filter(call => call.url === '/api/conversation/runs/').at(-1).options.body), { question: 'Find authorized evidence', model_choice: { profile_id: 7, revision: 2 } })
})

const savedStep = { step_id: 'answer_generation', status: 'completed', elapsed_ms: 3000,
  reasoning: 'PRIVATE SYNTHETIC REASON', reasoning_status: 'done', reasoning_elapsed_ms: 2000 }
const savedTurn = { id: 701, status: 'completed', available: true, answer_visible: true, question: 'FIXTURE QUESTION',
  answer: 'DELIVERED', citations: [], last_event_sequence: 6,
  artifacts: { steps: [savedStep], comparison, reasoning_deferred: false } }
const historyPage = (id, results) => reply({ id, results, next_before: null })
const timeline = app => nodes(app.tree()).find(node => node.type?.__reviewStub === 'ConversationRunArtifacts')

test('M3 actual history directly renders authorized artifacts and ignores a deferred reply from the previous conversation', async t => {
  const f = await fixture(t), state = f.app.state()
  let resolve
  const pending = new Promise(done => { resolve = done })
  const { reasoning, reasoning_status, reasoning_elapsed_ms, ...skeleton } = savedStep
  const deferred = { ...savedTurn, artifacts: { steps: [skeleton], comparison: null, reasoning_deferred: true } }
  f.state.extra = url => {
    if (url === '/api/conversation/history/501/') return historyPage(501, [savedTurn, { ...deferred, id: 700 }])
    if (url === '/api/conversation/history/502/') return historyPage(502, [])
    if (url === '/api/conversation/runs/700/artifacts/') return pending
  }
  await state.loadHistory(501); await settle()
  const cards = nodes(f.app.tree()).filter(node => node.type?.__reviewStub === 'ConversationRunArtifacts')
  assert.equal(cards.length, 2)
  assert.deepEqual(cards[1].props.comparison, comparison)
  assert.deepEqual(cards[1].props.steps, [{ ...skeleton, reasoning, reasoningStatus: 'done', reasoningElapsedMs: 2000 }])
  assert.equal(button(f.app, '查看执行轨迹与比较'), undefined)
  assert.equal(f.streams.length, 0)
  assert.equal(f.calls.some(call => call.url.includes('/runs/')), false)
  const read = cards[0].props.onLoadReasoning()
  await state.loadHistory(502)
  resolve(reply({}, 401)); await read; await settle()
  assert.equal(state.isAuthenticated.value, true)
  assert.equal(timeline(f.app), undefined)
  assert.equal(f.streams.length, 0)
})

test('M3 recovering an active history snapshot resumes after its watermark without losing text or mixing reasoning', async t => {
  const f = await fixture(t), state = f.app.state()
  const liveStep = { step_id: 'answer_generation', status: 'started', elapsed_ms: 0,
    reasoning: 'PREFIX-THOUGHT', reasoning_status: 'streaming' }
  f.state.extra = url => url === '/api/conversation/history/501/' ? historyPage(501, [{
    ...savedTurn, status: 'running', answer: '', stream_prefix: { answer: 'PREFIX', citations: [] },
    artifacts: { steps: [liveStep], comparison: null, reasoning_deferred: false },
  }]) : undefined
  await state.loadHistory(501); await settle()
  const stream = f.streams.at(-1)
  assert.equal(stream.url, '/api/conversation/stream/?run_id=701&after=6')
  assert.equal(state.answer.value, 'PREFIX')
  await stream.emit('reasoning', { step_id: 'answer_generation', status: 'delta', text: '+DETAIL' }, 7)
  await stream.emit('reasoning', { step_id: 'answer_generation', status: 'delta', text: 'DUPLICATE' }, 7)
  await stream.emit('reasoning', { step_id: 'answer_generation', status: 'done', elapsed_ms: 40 }, 8)
  await stream.emit('answer', { text: '+BODY' }, 9)
  assert.equal(state.answer.value, 'PREFIX+BODY')
  assert.equal(state.runSteps.value[0].reasoning, 'PREFIX-THOUGHT+DETAIL')
  await stream.emit('cancelled', { reason: 'access_revoked' }, 10)
  assert.equal(state.answer.value, '')
  assert.deepEqual(state.runSteps.value, [])
  await stream.emit('reasoning', { step_id: 'answer_generation', status: 'delta', text: 'LATE' }, 11)
  assert.deepEqual(state.runSteps.value, [])
})

test('manual refresh removal M3 actual App keeps unknown busy same-run query stream recovery and clarification recheck', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  const creates = () => f.calls.filter(call => call.url === '/api/conversation/runs/' && call.method === 'POST')
  const reads = () => f.calls.filter(call => call.url === '/api/conversation/runs/701/' && call.method === 'GET')
  const noConstantControls = () => {
    for (const label of ['刷新当前对话', '查询运行状态', '恢复同一次问答', '重试加载对话']) {
      assert.equal(button(f.app, label), undefined)
    }
  }
  noConstantControls(); assert.equal(state.runStatus.value, 'queued')
  const oldNewChat = button(f.app, '新聊天')
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({}, 404) : undefined
  await invoke(stream.listeners.error, event()); await settle()
  assert.equal(state.runStatus.value, 'unknown'); assert.equal(state.conversationBusy.value, true)
  assert.equal(button(f.app, '新聊天').props.disabled, undefined); assert.ok(button(f.app, '停止生成'))
  noConstantControls()
  await f.send('KEEP-UNTIL-RESOLVED')
  assert.equal(state.runId.value, 701); assert.equal(state.conversationId.value, 501); assert.equal(creates().length, 1)
  let finish
  const pending = new Promise(resolve => { finish = resolve })
  f.state.extra = url => url === '/api/conversation/runs/701/' ? pending : undefined
  const beforeQuery = reads().length, query = state.recoverRun(false); await settle()
  assert.equal(reads().length, beforeQuery + 1); assert.equal(state.recovering.value, true)
  finish(reply({ id: 701, status: 'completed', answer: 'CONFIRMED SAME RUN', citations: [], last_event_sequence: 4 })); await query
  assert.equal(state.runStatus.value, 'completed'); assert.equal(state.conversationBusy.value, false)
  assert.equal(state.answer.value, 'CONFIRMED SAME RUN'); assert.equal(state.query.value, 'KEEP-UNTIL-RESOLVED')
  assert.equal(creates().length, 1); assert.equal(f.streams.length, 1); noConstantControls()

  const second = await f.send('EXPLICIT NEXT QUESTION')
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({}, 503) : undefined
  await invoke(second.listeners.error, event()); await settle()
  assert.equal(state.runStatus.value, 'disconnected'); assert.equal(state.error.value, '')
  noConstantControls()
  f.state.extra = null; f.state.status = 'running'
  await state.recoverRun(true); await settle()
  const resumed = f.streams.at(-1)
  assert.notEqual(resumed, second); assert.match(resumed.url, /run_id=701/)
  assert.equal(creates().length, 2); noConstantControls()
  const request = { schema_version: 1, request_id: '12345678-1234-1234-1234-123456789abc', revision: 1,
    kind: 'missing_condition', question: 'Which condition?', options: [], selection_min: 0, selection_max: 0, expires_at: '2030-01-01T00:00:00Z' }
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ id: 701, status: 'awaiting_input', answer: '', citations: [], last_event_sequence: 5, pending_clarification: request }) : undefined
  await resumed.emit('clarification', request, 5)
  const clarification = nodes(f.app.tree()).find(node => node.type?.__reviewStub === 'ConversationClarification')
  assert.ok(clarification); assert.equal(state.runStatus.value, 'awaiting_input'); noConstantControls()
  let confirmed; const beforeClarification = reads().length
  await invoke(clarification.props.onRefresh, value => { confirmed = value }); await settle()
  assert.deepEqual(confirmed, request); assert.equal(reads().length, beforeClarification + 1); assert.equal(creates().length, 2)

  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({}, 404) : undefined
  await invoke(clarification.props.onRefresh); await settle(); assert.equal(state.runStatus.value, 'unknown')
  const late = new Promise(resolve => { finish = resolve })
  f.state.extra = url => url === '/api/conversation/runs/701/' ? late : undefined
  const oldQuery = state.recoverRun(false); await settle()
  await invoke(clarification.props.onIdentityExpired); await settle()
  finish(reply({ id: 701, status: 'completed', answer: 'OLD SESSION RESULT', citations: [], last_event_sequence: 6 })); await oldQuery
  assert.equal(state.isAuthenticated.value, false); assert.equal(state.runId.value, null)
  assert.equal(state.answer.value, ''); assert.equal(creates().length, 2)
})
