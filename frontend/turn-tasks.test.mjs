import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { pathToFileURL } from 'node:url'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { applyTurnTask, validTaskId, validTurnTask, validTurnTasks } from './src/features/conversation/turnTasks.ts'
import {
  computeConversationCollapsePlan, isConversationClarification, resolveSummarySectionTaskId,
} from './src/features/conversation/conversationArtifacts.ts'

test('a newly discovered fifth task must follow the existing contiguous plan', () => {
  const pending = id => ({ task_id: id, title: 'Tray ' + id, question: 'Check tray ' + id,
    intent: 'retrieve', status: 'pending' })
  const plan = [1, 2, 3, 4].map(pending)
  assert.equal(validTurnTasks(applyTurnTask(plan, pending(5))), true)
  assert.equal(applyTurnTask(plan, pending(6)), null)
  assert.equal(validTurnTasks([...plan, pending(4)]), false)
  assert.equal(validTaskId(32767), true)
  for (const id of [0, -1, 1.5, '5', 32768]) assert.equal(validTaskId(id), false)
})

test('the terminal task accepts long prose and validates every citation record', () => {
  const task = { task_id: 1, title: '长说明', question: '展开说明', status: 'completed',
    intent: 'retrieve', message_id: 1, citations: [], answer: 'a'.repeat(250_000) }
  assert.equal(validTurnTask(task), true)
  const citations = Array.from({ length: 150 }, (_, i) => ({ version_id: i + 1 }))
  assert.equal(validTurnTask({ ...task, answer: 'a'.repeat(1024 * 1024 + 1) }), true)
  assert.equal(validTurnTask({ ...task, citations }), true)
  assert.equal(validTurnTask({ ...task, citations: [...citations, null] }), false)
  assert.equal(validTurnTask({ ...task, answer: null }), false)
})

const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate) }
const children = tree => tree.type?.__answerRenderer ? [tree.type.setup({ ...tree.props, citationNode: tree.props.citationNode ?? tree.props['citation-node'] })()] : Array.isArray(tree.children) ? tree.children : tree.children && typeof tree.children === 'object' ? Object.values(tree.children).filter(value => typeof value === 'function').flatMap(slot => slot()) : []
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
  const url = new URL(relative, process.env.TURN_TASK_APP_ROOT ? pathToFileURL(process.env.TURN_TASK_APP_ROOT.replace(/\\/g, '/') + '/').href : import.meta.url), id = `m3-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8')), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true }).content : descriptor.script.content
  if (source.includes("from './AnswerContent.vue'")) {
    const child = parse(await readFile(new URL('./AnswerContent.vue', url), 'utf8')).descriptor
    const childCode = compileScript(child, { id: 'answer-content' }).content.replaceAll("from 'vue'", `from '${import.meta.resolve('vue')}'`)
      .replace("from '../../mathText'", `from '${new URL('../../mathText.ts', new URL('./AnswerContent.vue', url)).href}'`)
    const childUrl = `data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(childCode)).toString('base64')}`
    source = source.replace("import AnswerContent from './AnswerContent.vue'", `import AnswerContent from '${childUrl}'; AnswerContent.__answerRenderer = true`)
  }
  source = source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`).replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '').replace(/from (['"])([^'"]+)\1/g, (_, quote, specifier) => `from '${specifier.startsWith('.') ? new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, url).href : import.meta.resolve(specifier)}'`)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// ${serial++}`).toString('base64')}`)).default
  let render
  if (!inline) { const compiled = compileTemplate({ source: descriptor.template.content, filename: relative, id, compilerOptions: { expressionPlugins: ['typescript'] } }); assert.deepEqual(compiled.errors, []); render = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))).toString('base64')}`)).render }
  return { component, render }
}
async function fixture(t) {
  const keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage', 'HTMLElement', 'ResizeObserver'], saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]), owned = [], calls = [], streams = []
  const values = new Map(), storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} }), classes = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.HTMLElement = class {}; globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=m3-review', hidden: false, activeElement: null, documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classes(), setAttribute() {} }, body: { style: style(), classList: classes() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  const schemeListeners = new Set()
  const scheme = { matches: true, addEventListener(type, listener) { if (type === 'change') schemeListeners.add(listener) }, removeEventListener(type, listener) { if (type === 'change') schemeListeners.delete(listener) } }
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'), history: { replaceState() {} }, navigator: { userAgent: 'M3 component review' }, matchMedia: () => scheme })
  const observers = []; globalThis.ResizeObserver = class { constructor(callback) { this.callback = callback; observers.push(this) } observe(target) { this.target = target } disconnect() { this.target = null } }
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
  return { app, calls, streams, state, mount, send, observers, schemeListeners }
}

const task = (task_id, status = 'pending', extra = {}) => ({ task_id, title: `任务 ${task_id}`, question: `问题 ${task_id}`, intent: 'retrieve', status, ...extra })
const citation = version_id => ({ version_id, source_chunk_id: `chunk:${version_id}`, locator: { page: version_id, preview_binding: { artifact_id: version_id + 100, generation: 2, knowledge_base_id: 1, source_sha256: 'a'.repeat(64) } } })
const componentNode = (view, name) => nodes(view.tree()).find(node => node.type?.__reviewStub === name)

test('only a completed, visible last task with the server marker can replace the individual replies', () => {
  const first = task(1, 'completed', { message_id: 901, answer: 'First result', citations: [] })
  const last = task(2, 'completed', { message_id: 902, title: 'Summary', answer: 'Both results', citations: [] })
  const summary = { ...last, final_summary: true }
  const resolve = (...tasks) => resolveSummarySectionTaskId(tasks.map(task => ({ task })))
  assert.equal(validTurnTasks([first, summary]), true)
  assert.equal(resolve(first, summary), 2)
  assert.equal(resolve({ ...first, final_summary: true }), null)
  assert.equal(resolve({ ...first, final_summary: true }, last), null)
  for (const change of [{ final_summary: false }, { answer: '  ' }, { status: 'failed' }, { status: 'running' }]) {
    assert.equal(resolve(first, { ...summary, ...change }), null)
  }
  for (const final_summary of [1, 'true', null]) {
    assert.equal(validTurnTask({ ...last, final_summary }), false)
    assert.equal(resolve(first, { ...last, final_summary }), null)
  }
})

test('continuation chains follow explicit earlier anchors and never absorb unrelated or unavailable runs', () => {
  const original = { key: 'original', runId: 1, status: 'cancelled' }
  const other = { key: 'other', runId: 2, status: 'failed' }
  const retry = { key: 'retry', runId: 3, anchorRunId: 1, status: 'disconnected' }
  const end = { key: 'end', runId: 4, anchorRunId: 3, status: 'completed', hasFinalAnswer: true }
  for (const anchorRunId of [1, 3]) {
    const plan = computeConversationCollapsePlan([original, other, retry, { ...end, anchorRunId }])
    assert.deepEqual(plan.end.absorbedKeys, ['original', 'retry'])
    assert.equal(plan.original.absorbedByKey, 'end')
    assert.equal(plan.retry.mode, 'absorbed_interrupted')
    assert.equal(plan.other.mode, 'interrupted_steps')
  }
  for (const change of [{ anchorRunId: null }, { anchorRunId: '3' }, { anchorRunId: 4 }, { anchorRunId: 5 },
    { status: 'failed' }, { status: 'awaiting_input' }, { hasFinalAnswer: false }, { answerVisible: false }]) {
    const plan = computeConversationCollapsePlan([original, retry, { ...end, ...change }])
    assert.deepEqual(plan.end.absorbedKeys, [])
    assert.equal(plan.original.mode, 'interrupted_steps')
    assert.equal(plan.retry.mode, 'interrupted_steps')
  }
  const hidden = computeConversationCollapsePlan([{ ...original, answerVisible: false }, { ...end, anchorRunId: 1 }])
  assert.deepEqual(hidden.end.absorbedKeys, [])
})

test('task App unmount closes its active stream and disconnects measured layout observers', async t => {
  const f = await fixture(t), stream = await f.send()
  assert.equal(stream.closed, false)
  f.app.unmount(); await settle()
  assert.equal(stream.closed, true)
  assert.ok(f.observers.every(observer => observer.target == null))
})

test('task App unmount aborts status recovery and rejects its late response', async t => {
  const f = await fixture(t), stream = await f.send()
  let release
  f.state.extra = url => url === '/api/conversation/runs/701/'
    ? new Promise(resolve => { release = resolve }) : null
  const recovery = invoke(stream.listeners.error, event()); await settle()
  const request = f.calls.find(call => call.url === '/api/conversation/runs/701/')
  assert.ok(request && release)
  assert.equal(request.options.signal.aborted, false)
  f.app.unmount(); await settle()
  assert.equal(request.options.signal.aborted, true)
  assert.equal(stream.closed, true)
  release(reply({ id: 701, status: 'completed', answer: 'UNMOUNTED-LATE', citations: [], last_event_sequence: 8 }))
  await recovery
  assert.equal(f.streams.length, 1)
  assert.doesNotMatch(f.app.state().answer.value, /UNMOUNTED-LATE/)
})

test('single-task citations remain clickable across aggregate completion and authorized recovery', async t => {
  const f = await fixture(t), stream = await f.send()
  const source = citation(13), answer = '适用范围[1]', completed = task(1, 'completed', { message_id: 901, answer, citations: [source] })
  await stream.emit('task', task(1), 1)
  await stream.emit('task', task(1, 'running'), 2)
  await stream.emit('answer', { task_id: 1, text: answer }, 3)
  await stream.emit('citation', { task_id: 1, citations: [source] }, 4)
  const live = () => componentNode(f.app, 'LiveAnswerText').props
  const inline = await f.mount('./src/features/conversation/InlineCitedAnswer.vue', {
    text: answer, citations: live().citations, historical: false, contextKey: 'single-run-701', onCitation: live().onCitation,
  })
  assert.ok(button(inline, '查看来源 1'))
  await stream.emit('task', completed, 5)
  await stream.emit('complete', { answer, citations: [{ ...source, task_id: 1 }], tasks: [completed] }, 6)
  inline.props.citations = live().citations; await settle()
  assert.ok(button(inline, '查看来源 1'), 'Aggregate task_id metadata must not invalidate the unchanged source')
  await click(button(inline, '查看来源 1'))
  assert.ok(f.calls.some(call => call.url.includes('/13/preview/')))
  // Recovery returns current availability inside each task, not only the aggregate list.
  const revoked = { ...source, source_available: false }
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ id: 701, status: 'completed', answer, citations: [{ ...revoked, task_id: 1 }], tasks: [{ ...completed, citations: [revoked] }], last_event_sequence: 6 }) : undefined
  await f.app.state().recoverRun(false); await settle()
  inline.props.citations = live().citations; await settle()
  assert.equal(button(inline, '查看来源 1'), undefined)
})

test('business only answers use the document disclaimer in live and authorized history only', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  const answer = '已取得设备状态'
  await stream.emit('business_tool', { task_id: 1, tool: 'assets.lookup', status: 'ok' }, 1)
  await stream.emit('answer', { text: answer }, 2)
  await stream.emit('complete', { answer, citations: [] }, 3)
  const badges = () => nodes(f.app.tree()).filter(n => n.props?.class === 'answer-uncited').map(text)
  assert.deepEqual(badges(), ['未引用文档'])
  const activities = state.runActivities.value
  const turn = { id: 700, status: 'completed', question: '先前状态', answer_visible: true,
    answer, citations: [], artifacts: { steps: [], activities, comparison: null } }
  state.historyTurns.value = [turn]
  state.runActivities.value = []
  await settle()
  assert.deepEqual(badges(), ['未引用文档', '未引用资料'])
  state.historyTurns.value = [{ ...turn, artifacts: { ...turn.artifacts, activities: [] } }]
  await settle()
  assert.deepEqual(badges(), ['未引用资料', '未引用资料'])
  state.historyTurns.value = [{ ...turn, citations: [citation(13)] }]
  await settle()
  assert.deepEqual(badges(), ['未引用资料'])
})

test('redacted completed tasks clear their business traces, dependent refresh and old clarification', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  const hidden = task(1, 'completed', { message_id: 901, answer: '', citations: [] })
  const independent = task(2, 'completed', { message_id: 902, answer: '保留独立答复', citations: [] })
  const original = { ...hidden, answer: '已撤权答复' }
  await stream.emit('task', task(1), 1)
  await stream.emit('task', task(2), 2)
  await stream.emit('task', task(1, 'running'), 3)
  await stream.emit('business_tool', { task_id: 1, tool: 'tickets.get_ticket', status: 'ok' }, 4)
  await stream.emit('task', original, 5)
  await stream.emit('task', task(2, 'running'), 6)
  await stream.emit('business_refresh', { task_id: 2, source_task_id: 1, tool: 'tickets.get_ticket', status: 'ok' }, 7)
  await stream.emit('business_tool', { task_id: 2, tool: 'assets.get_asset', status: 'ok' }, 8)
  await stream.emit('task', independent, 9)
  assert.equal(state.runActivities.value.length, 3)
  state.clarificationReply.value = '已撤权补充'
  await stream.emit('complete', { answer: independent.answer, citations: [], tasks: [hidden, independent] }, 10)
  assert.equal(state.runStatus.value, 'completed')
  assert.deepEqual(state.runActivities.value.map(item => item.tool_name), ['assets.get_asset'])
  assert.equal(state.clarificationReply.value, '')
  assert.equal(state.answer.value, independent.answer)

  state.clarificationReply.value = '旧补充缓存'
  state.historyTurns.value = [{ id: 701, status: 'completed', question: '原问题', answer_visible: true,
    clarification_reply: '旧补充缓存', answer: original.answer, citations: [], tasks: [original] }]
  const authorized = { action_id: 'bt:2:8', task_id: 2, kind: 'mcp', role: 'mcp', status: 'completed',
    label: '已核验独立动作', tool_name: 'assets.get_asset' }
  f.state.extra = (url, options) => {
    if (url !== '/api/conversation/runs/701/') return
    assert.equal(options.headers['X-MCP-Conversation-Activities'], '1')
    return reply({ id: 701, status: 'completed', answer: independent.answer, citations: [], last_event_sequence: 10,
      tasks: [hidden, independent], clarification_reply: null, artifacts: { steps: [], comparison: null,
        reasoning_deferred: false, activities: [authorized] } })
  }
  await state.recoverRun(false)
  assert.equal(state.runStatus.value, 'completed')
  assert.deepEqual(state.runActivities.value, [authorized])
  assert.equal(state.clarificationReply.value, '')
  assert.equal(state.historyTurns.value[0].clarification_reply, null)
  assert.equal(state.historyTurns.value[0].answer, independent.answer)
  assert.equal(state.historyTurns.value[0].tasks[0].answer, '')
})

const report = (seq, extra = {}) => ({ action_id: `report:${seq}`, kind: 'narration', role: 'verify',
  label: `进度-${seq}`, status: 'completed', ...extra })

test('SSE binds each report to its event, resets on restart, and ignores stale streams', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  await stream.emit('task', task(1), 1)
  await stream.emit('task', task(1, 'running'), 2)
  await stream.emit('activity', report(3), 3)
  await stream.emit('activity', report(4, { task_id: 1 }), 4)
  await stream.emit('activity', report(4, { label: '伪造更新' }), 4)
  await stream.emit('activity', report(4, { label: '错误序号' }), 5)
  await stream.emit('activity', report(6, { reasoning: '私密思维' }), 6)
  assert.deepEqual(state.runActivities.value, [report(3), report(4, { task_id: 1 })])
  await stream.emit('task', task(1, 'awaiting_input'), 7)
  await stream.emit('task', task(1, 'running', { restart: true }), 8)
  assert.deepEqual(state.runActivities.value, [report(3)])
  await stream.emit('activity', report(9, { task_id: 1 }), 9)
  await click(button(f.app, '新聊天'))
  await stream.emit('activity', report(10), 10)
  assert.deepEqual(state.runActivities.value, [])
})

test('live events retain the latest forty tools and latest forty reports independently', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  for (let i = 1; i <= 41; i++) await stream.emit('business_tool', { task_id: 1, tool: 'assets.lookup', status: 'ok' }, i)
  for (let i = 42; i <= 82; i++) await stream.emit('activity', report(i), i)
  assert.equal(state.runActivities.value.length, 80)
  assert.equal(state.runActivities.value[0].action_id, 'bt:1:2')
  assert.equal(state.runActivities.value[39].action_id, 'bt:1:41')
  assert.equal(state.runActivities.value[40].action_id, 'report:43')
  assert.equal(state.runActivities.value[79].action_id, 'report:82')
  await stream.emit('activity', report(83, { task_id: 1 }), 83)
  assert.equal(state.runActivities.value.length, 81)
  assert.equal(state.runActivities.value.at(-1).action_id, 'report:83')
})

test('terminal redaction removes global and restricted reports but preserves the other task', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  const first = task(1, 'completed', { message_id: 901, answer: '临时答复', citations: [] })
  const second = task(2, 'completed', { message_id: 902, answer: '独立答复', citations: [] })
  await stream.emit('task', task(1), 1)
  await stream.emit('task', task(2), 2)
  await stream.emit('activity', report(3), 3)
  await stream.emit('task', task(1, 'running'), 4)
  await stream.emit('activity', report(5, { task_id: 1 }), 5)
  await stream.emit('task', first, 6)
  await stream.emit('task', task(2, 'running'), 7)
  await stream.emit('activity', report(8, { task_id: 2 }), 8)
  await stream.emit('task', second, 9)
  await stream.emit('complete', { answer: second.answer, citations: [], tasks: [{ ...first, answer: '' }, second] }, 10)
  assert.deepEqual(state.runActivities.value, [report(8, { task_id: 2 })])
})

test('recovery replaces old labels, rejects replay and hides reports on revocation', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  await stream.emit('activity', report(1), 1)
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ id: 701, status: 'running',
    answer: '', citations: [], tasks: [], last_event_sequence: 2,
    stream_prefix: { answer: '', citations: [] },
    artifacts: { steps: [], comparison: null, reasoning_deferred: false, activities: [report(2)] } }) : undefined
  await state.recoverRun(true)
  const resumed = f.streams.at(-1)
  assert.notEqual(resumed, stream)
  await resumed.emit('activity', report(2, { label: '旧内容' }), 2)
  await stream.emit('activity', report(3), 3)
  assert.deepEqual(state.runActivities.value, [report(2)])
  await resumed.emit('cancelled', { reason: 'source_deleted' }, 4)
  assert.deepEqual(state.runActivities.value, [])
})

test('activity updates retain complete reasoning and task ownership when optional fields are omitted', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  const started = { kind: 'mcp', role: 'mcp', label: '业务调用', status: 'started', reasoning: 'a'.repeat(16384), task_id: 1 }
  for (let index = 1; index <= 4; index++) {
    await stream.emit('activity', { ...started, action_id: String(index) }, index)
  }
  const completed = { action_id: '1', kind: 'mcp', role: 'mcp', label: '调用完成', status: 'completed' }
  await stream.emit('activity', completed, 5)
  assert.equal(state.runActivities.value[0].reasoning, started.reasoning)
  assert.equal(state.runActivities.value[0].status, 'completed')
  await stream.emit('activity', { ...completed, label: '错误任务', task_id: 2 }, 6)
  assert.equal(state.runActivities.value[0].task_id, 1)
  assert.equal(state.runActivities.value[0].label, '调用完成')
  await stream.emit('activity', { ...started, action_id: 'tail', reasoning: '核对'.repeat(9000) }, 7)
  assert.equal(state.runActivities.value.length, 5)
  assert.equal(state.runActivities.value.at(-1).reasoning.length, 18000)
})

test('task completion and recovery preserve long SSE reasoning, answer and more than 100 references', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  const step = { step_id: 'answer_generation', task_id: 1 }
  const reasoning = '核对😀'.repeat(1600)
  const sources = Array.from({ length: 150 }, (_, i) => citation(i + 1))
  const answer = '文'.repeat(1024 * 1024 + 1) + '末尾[150]'
  const completed = task(1, 'completed', { message_id: 901, answer, citations: sources })
  let id = 0
  await stream.emit('task', task(1), ++id)
  await stream.emit('task', task(1, 'running'), ++id)
  await stream.emit('step', { ...step, status: 'started', elapsed_ms: 0 }, ++id)
  for (let i = 0; i < 18; i++) await stream.emit('reasoning', { ...step, status: 'delta', text: reasoning }, ++id)
  assert.equal(stream.closed, false)
  await stream.emit('reasoning', { ...step, status: 'done', elapsed_ms: 3600123 }, ++id)
  await stream.emit('answer', { task_id: 1, text: answer }, ++id)
  await stream.emit('citation', { task_id: 1, citations: sources }, ++id)
  await stream.emit('step', { ...step, status: 'completed', elapsed_ms: 3600456 }, ++id)
  await stream.emit('task', completed, ++id)
  const terminal = { answer, citations: sources.map(source => ({ ...source, task_id: 1 })), tasks: [completed] }
  await stream.emit('complete', terminal, ++id)
  const check = () => {
    assert.equal(state.runStatus.value, 'completed')
    assert.equal(state.runSteps.value[0].reasoning.length, reasoning.length * 18)
    assert.ok(state.answer.value === answer)
    assert.equal(componentNode(f.app, 'LiveAnswerText').props.citations.at(-1).number, 150)
  }
  check()
  const snapshot = { ...step, status: 'completed', elapsed_ms: 3600456, reasoning: reasoning.repeat(18),
    reasoning_status: 'done', reasoning_elapsed_ms: 3600123 }
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ id: 701, status: 'completed',
    ...terminal, last_event_sequence: id, artifacts: { steps: [snapshot], comparison: null, reasoning_deferred: false } }) : undefined
  state.answer.value = ''
  await state.recoverRun(false)
  check()
})

test('the end of a long answer still opens its own authorized source outside code and formulas', async t => {
  const f = await fixture(t), clicks = []
  const citations = Array.from({ length: 150 }, (_, index) => ({ ...citation(index + 1), number: index + 1, source_available: true }))
  const inline = await f.mount('./src/features/conversation/InlineCitedAnswer.vue', {
    text: '文'.repeat(150000) + '\n```\n[1]\n```\n$[2]$\n末项[150]', citations, historical: true,
    contextKey: 'long-authorized', onCitation: source => clicks.push(source.version_id),
  })
  assert.equal(button(inline, '查看来源 1'), undefined)
  assert.equal(button(inline, '查看来源 2'), undefined)
  await click(button(inline, '查看来源 150'))
  assert.deepEqual(clicks, [150])
  inline.props.citations.at(-1).source_available = false
  await settle()
  assert.equal(button(inline, '查看来源 150'), undefined)
})

test('task App consumes real task events, scopes repeated citation numbers, measures tail and hides only after run completion', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  assert.equal(componentNode(f.app, 'TurnTaskChecklist'), undefined)
  await stream.emit('task', task(1), 1); await stream.emit('task', task(2), 2)
  assert.ok(componentNode(f.app, 'TurnTaskChecklist'), 'Real multi-task plan must appear inside the composer')
  const compose = nodes(f.app.tree()).find(node => String(node.props?.class).includes('conversation-compose-area'))
  assert.doesNotMatch(String(compose.props.class), /conversation-compose-floating/, 'Task appearance must not replace the centered composer positioning')
  const overlay = nodes(compose).find(node => String(node.props?.class).includes('conversation-task-overlay'))
  assert.ok(overlay, 'Only the task list overlays chat above the stable composer anchor')
  assert.ok(nodes(overlay).some(node => node.type?.__reviewStub === 'TurnTaskChecklist'))
  assert.equal(nodes(overlay).some(node => node.type === 'form'), false, 'Measured temporary scroll tail excludes the stable input form')
  assert.equal(state.showTaskList.value, true)
  let height = 186
  state.composerOverlay.value = { getBoundingClientRect: () => ({ height }) }; await settle()
  assert.equal(state.composerTail.value, 210)
  height = 240; f.observers.at(-1).callback(); await settle(); assert.equal(state.composerTail.value, 264)
  await stream.emit('task', task(1, 'running'), 3)
  await stream.emit('answer', { task_id: 1, text: '第一答 [1]' }, 4)
  await stream.emit('citation', { task_id: 1, citations: [citation(11)] }, 5)
  const one = task(1, 'completed', { message_id: 901, answer: '第一答 [1]', citations: [citation(11)] })
  await stream.emit('task', one, 6)
  await stream.emit('task', task(2, 'running', { intent: 'reuse' }), 7)
  await stream.emit('answer', { task_id: 2, text: '第二答【1】' }, 8)
  await stream.emit('citation', { task_id: 2, citations: [citation(12)] }, 9)
  const two = task(2, 'completed', { intent: 'reuse', message_id: 902, answer: '第二答【1】', citations: [citation(12)] })
  await stream.emit('task', two, 10)
  const replies = nodes(f.app.tree()).filter(node => node.type?.__reviewStub === 'LiveAnswerText')
  assert.equal(replies.length, 2)
  assert.equal(replies[0].props.stream.text.value, one.answer); assert.equal(replies[1].props.stream.text.value, two.answer)
  assert.equal(replies[0].props.citations[0].number, 1); assert.equal(replies[1].props.citations[0].number, 1); assert.equal(replies[0].props.citations[0].version_id, 11); assert.equal(replies[1].props.citations[0].version_id, 12)
  assert.equal(state.showTaskList.value, true, 'Task completion alone must not invent run completion')
  assert.equal(nodes(f.app.tree()).some(node => node.type?.__reviewStub === 'CitationFileCard'), false)
  await invoke(replies[1].props.onCitation, citation(12)); await settle()
  assert.ok(f.calls.some(call => call.url.includes('/12/preview/')))
  await stream.emit('complete', { answer: `${one.answer}\n\n${two.answer}`, citations: [], tasks: [one, two] }, 11)
  assert.equal(state.runStatus.value, 'completed'); assert.equal(state.showTaskList.value, false)
  assert.equal(state.composerTail.value, 0); assert.equal(componentNode(f.app, 'TurnTaskChecklist'), undefined)
  assert.equal(state.isTurnProcessExpanded(state.currentTurnCollapseKey.value), true)
  assert.equal(button(f.app, '查看过程'), undefined)
})

test('a streamed final answer folds the process only after completion and keeps its own citations', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  const tasks = []
  let seq = 0
  for (const id of [1, 2, 3]) {
    const extra = id === 3 ? { intent: 'direct', final_summary: true } : {}
    const answer = 'Result ' + id + ' [1]', citations = [citation(10 + id)]
    await stream.emit('task', task(id, 'pending', extra), ++seq)
    await stream.emit('task', task(id, 'running', extra), ++seq)
    await stream.emit('answer', { task_id: id, text: answer }, ++seq)
    await stream.emit('citation', { task_id: id, citations }, ++seq)
    tasks.push(task(id, 'completed', { ...extra, message_id: 900 + id, answer, citations }))
    await stream.emit('task', tasks.at(-1), ++seq)
  }
  const key = state.currentTurnCollapseKey.value
  assert.equal(state.isTurnProcessExpanded(key), true)
  assert.equal(button(f.app, '查看过程'), undefined)
  await stream.emit('complete', { answer: tasks[2].answer, citations: [{ ...citation(13), task_id: 3 }], tasks }, ++seq)
  assert.equal(state.answer.value, tasks[2].answer)
  assert.equal(state.summaryTaskIdForLive(), 3)
  assert.equal(state.isTurnProcessExpanded(key), false)
  const results = () => nodes(f.app.tree()).filter(n => n.type?.__reviewStub === 'LiveAnswerText')
  assert.deepEqual(results().map(n => n.props.citations[0].version_id), [11, 12, 13])
  await click(button(f.app, '查看过程'))
  assert.equal(state.isTurnProcessExpanded(key), true)
  assert.deepEqual(results().map(n => n.props.stream.text.value), tasks.map(task => task.answer))
  await click(button(f.app, '收起过程'))
  assert.equal(state.isTurnProcessExpanded(key), false)
})

test('task App cancellation preserves completed answers, leaves unfinished tasks unchecked and ignores old run delivery', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  await stream.emit('task', task(1), 1); await stream.emit('task', task(2), 2)
  await stream.emit('task', task(1, 'running'), 3)
  const one = task(1, 'completed', { message_id: 901, answer: '已完成 [1]', citations: [citation(11)] })
  await stream.emit('task', one, 4); await stream.emit('task', task(2, 'running'), 5)
  await click(button(f.app, '停止生成'))
  assert.equal(state.runStatus.value, 'cancelled'); assert.equal(state.runTasks.value[0].status, 'completed')
  assert.notEqual(state.runTasks.value[1].status, 'completed'); assert.equal(state.showTaskList.value, true)
  const checklist = componentNode(f.app, 'TurnTaskChecklist')
  const list = await f.mount('./src/features/conversation/TurnTaskChecklist.vue', { ...checklist.props })
  const rows = nodes(list.tree()).filter(node => node.type === 'li')
  assert.match(text(rows[0]), /✓/); assert.doesNotMatch(text(rows[1]), /✓/)
  await click(button(f.app, '新聊天')); await f.send('新轮次')
  await stream.emit('task', task(2, 'completed', { message_id: 999, answer: '迟到答案', citations: [citation(12)] }), 6)
  assert.equal(state.runTasks.value.length, 0); assert.doesNotMatch(state.answer.value, /迟到/)
})

const suggestedRequest = {
  schema_version: 1, request_id: '12345678-1234-1234-1234-123456789abc', revision: 1, task_id: 1,
  kind: 'missing_condition', question: '采用哪种工况？', options: [], selection_min: 0, selection_max: 0,
  expires_at: '2030-01-01T00:00:00Z', suggestions: { choices: ['按正常工况计算', '按峰值工况计算'], recommended: 1 },
}

test('task suggestions are a strict optional pair on task clarification only', () => {
  const { suggestions, task_id, ...legacy } = suggestedRequest
  assert.equal(isConversationClarification(suggestedRequest), true)
  assert.equal(isConversationClarification(legacy), true)
  assert.equal(isConversationClarification({ ...legacy, suggestions }), false)
  const compare = { ...legacy, kind: 'comparison_scope', selection_min: 2, selection_max: 2,
    options: [1, 2, 3].map(id => ({ id: 'version:' + id, label: '版本' + id })) }
  assert.equal(isConversationClarification(compare), true)
  assert.equal(isConversationClarification({ ...compare, suggestions }), false)
  for (const invalid of [null, { ...suggestions, extra: true }, { ...suggestions, recommended: true },
    { ...suggestions, recommended: 2 }, { choices: ['甲', '乙'] },
    ...[['甲'], ['甲', '乙', '丙'], ['甲', '甲'], ['Plan', 'PLAN'], [' 甲', '乙'], [' ', '乙'],
      [null, '乙'], ['甲\n乙', '丙'], ['甲\u200b', '乙'],
      ['甲'.repeat(101), '乙']].map(choices => ({ choices, recommended: 0 }))]) {
    assert.equal(isConversationClarification({ ...suggestedRequest, suggestions: invalid }), false)
  }
})

test('task suggestions require confirmation, submit the exact text and freeze an uncertain reply', async t => {
  const f = await fixture(t), posts = [], answers = []
  const request = suggestedRequest
  f.state.extra = (url, options) => {
    if (!url.endsWith('/answer/')) return
    posts.push(JSON.parse(options.body))
    if (posts.length === 1) throw new Error('lost response')
    return reply({ run_id: 701, request_id: request.request_id, revision: 2, status: 'queued', task_id: 1 }, 202)
  }
  const form = await f.mount('./src/features/conversation/ConversationClarification.vue', {
    ownerId: 71, runId: 701, request, contextKey: 'first', getCsrf: async () => ({}),
    onAnswered: (_, answer) => answers.push(answer),
  })
  const radios = () => nodes(form.tree()).filter(node => node.props?.type === 'radio')
  const choose = async index => {
    const radio = radios()[index]
    await invoke(radio.props['onUpdate:modelValue'], radio.props.value); await settle()
  }
  const input = () => nodes(form.tree()).find(node => node.type === 'textarea')
  const submit = async () => { await invoke(form.tree().props.onSubmit, event()); await settle() }
  const labels = nodes(form.tree()).filter(node => node.type === 'label')
  assert.equal(radios().length, 3)
  assert.equal(new Set(radios().map(node => node.props.name)).size, 1)
  assert.match(text(labels[0]), /A.*按正常工况计算/)
  assert.doesNotMatch(text(labels[0]), /推荐/)
  assert.match(text(labels[1]), /B.*按峰值工况计算.*推荐/)
  assert.match(text(labels[2]), /C.*自己补充/)
  assert.equal(input(), undefined)
  assert.equal(button(form, '提交并继续这项任务').props.disabled, true)
  await choose(2)
  await invoke(input().props['onUpdate:modelValue'], '自填内容'); await settle()
  await choose(0)
  assert.equal(input(), undefined)
  assert.equal(posts.length, 0)
  await submit()
  assert.equal(nodes(form.tree()).find(node => node.type === 'fieldset').props.disabled, true)
  assert.ok(button(form, '重试相同回复'))
  form.props.request = structuredClone(request); await settle()
  await submit()
  assert.deepEqual(posts, Array(2).fill({ expected_revision: 1, option_ids: [], text: request.suggestions.choices[0] }))
  form.props.contextKey = 'second'; await settle()
  assert.equal(button(form, '提交并继续这项任务').props.disabled, true)
  await choose(1); await submit()
  form.props.contextKey = 'third'; await settle()
  await choose(2)
  assert.equal(button(form, '提交并继续这项任务').props.disabled, true)
  await invoke(input().props['onUpdate:modelValue'], '按实际工况'); await settle()
  await submit()
  assert.deepEqual(answers, [...request.suggestions.choices, '按实际工况'])
  assert.deepEqual(posts.slice(2), answers.slice(1).map(text => ({ expected_revision: 1, option_ids: [], text })))
})

test('comparison scope keeps its two version IDs and optional text without suggestion controls', async t => {
  const f = await fixture(t)
  const { suggestions, task_id, ...legacy } = suggestedRequest
  const request = { ...legacy, kind: 'comparison_scope', selection_min: 2, selection_max: 2,
    options: [1, 2, 3].map(id => ({ id: 'version:' + id, label: '版本' + id })) }
  let posted
  f.state.extra = (url, options) => {
    if (!url.endsWith('/answer/')) return
    posted = JSON.parse(options.body)
    return reply({ run_id: 701, request_id: request.request_id, revision: 2, status: 'queued' }, 202)
  }
  const form = await f.mount('./src/features/conversation/ConversationClarification.vue', {
    ownerId: 71, runId: 701, request, contextKey: 'compare', getCsrf: async () => ({}),
  })
  assert.equal(nodes(form.tree()).some(node => node.props?.type === 'radio'), false)
  const checkboxes = nodes(form.tree()).filter(node => node.props?.type === 'checkbox')
  assert.equal(checkboxes.length, 3)
  await invoke(checkboxes[0].props['onUpdate:modelValue'], ['version:3', 'version:1'])
  await invoke(form.tree().props.onSubmit, event()); await settle()
  assert.deepEqual(posted, { expected_revision: 1, option_ids: ['version:1', 'version:3'], text: '' })
})

test('task clarification keeps completed answers through refresh and resumes only the selected task', async t => {
  const f = await fixture(t), stream = await f.send('三个任务'), artifacts = { steps: [], comparison: null, reasoning_deferred: false }
  const first = task(1, 'awaiting_input', { answer: '已知的第一项前提 [1]', citations: [citation(11)] })
  const third = task(3, 'awaiting_input')
  const second = task(2, 'completed', { message_id: 902, answer: '可直接回答的第二项', citations: [] })
  const firstRequest = { schema_version: 1, request_id: '12345678-1234-1234-1234-123456789abc',
    revision: 1, task_id: 1, kind: 'missing_condition', question: '第一项采用哪种工况？',
    options: [], selection_min: 0, selection_max: 0, expires_at: '2030-01-01T00:00:00Z' }
  const thirdRequest = { ...firstRequest, task_id: 3, request_id: '22345678-1234-1234-1234-123456789abc',
    question: '第三项采用哪个判定限值？', suggestions: { choices: ['取上限', '取下限'], recommended: 0 } }
  await stream.emit('task', task(1), 1)
  await stream.emit('task', task(2), 2)
  await stream.emit('task', task(3), 3)
  await stream.emit('task', task(1, 'running'), 4)
  await stream.emit('step', { task_id: 1, step_id: 'retrieval', status: 'started', elapsed_ms: 0 }, 5)
  await stream.emit('step', { task_id: 1, step_id: 'retrieval', status: 'completed', elapsed_ms: 1 }, 6)
  await stream.emit('task', first, 7)
  assert.notEqual(f.app.state().runStatus.value, 'awaiting_input')
  await stream.emit('task', task(2, 'running'), 8)
  await stream.emit('answer', { task_id: 2, text: second.answer }, 9)
  await stream.emit('task', second, 10)
  await stream.emit('task', third, 11)
  artifacts.steps.push({ task_id: 1, step_id: 'retrieval', status: 'completed', elapsed_ms: 1 })
  const waiting = { id: 701, status: 'awaiting_input', answer: second.answer, citations: [],
    tasks: [first, second, third], artifacts, last_event_sequence: 12, pending_clarification: firstRequest }
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply(waiting) : undefined
  await stream.emit('clarification', firstRequest, 12)
  const activeCard = componentNode(f.app, 'ConversationClarification')
  assert.ok(activeCard)
  assert.equal(activeCard.props.request.task_id, 1)
  assert.equal(activeCard.props['task-title'] ?? activeCard.props.taskTitle, first.title)
  assert.equal(f.app.state().taskReplies.value[0].stream.text.value, first.answer)
  assert.equal(f.app.state().taskReplies.value[1].stream.text.value, second.answer)

  f.app.unmount()
  const reopened = await f.mount('./src/App.vue')
  f.state.extra = url => url === '/api/conversation/history/501/' ? reply({ id: 501, next_before: null,
    results: [{ ...waiting, answer_visible: true, question: '三个任务' }] }) : undefined
  await reopened.state().loadHistory(501); await settle()
  const firstCard = componentNode(reopened, 'ConversationClarification')
  assert.ok(firstCard)
  assert.equal(firstCard.props.request.task_id, 1)
  assert.equal(reopened.state().taskReplies.value[1].stream.text.value, second.answer)
  const firstReceipt = { run_id: 701, request_id: firstRequest.request_id, revision: 2, status: 'queued', task_id: 1 }
  await firstCard.props.onAnswered({ ...firstReceipt, task_id: 3 }, '其他任务的回复'); await settle()
  assert.equal(reopened.state().runStatus.value, 'awaiting_input')
  const submissionPath = `/api/conversation/runs/701/clarifications/${firstRequest.request_id}/answer/`
  f.state.extra = url => url === submissionPath ? reply(firstReceipt, 202) : undefined
  const form = await f.mount('./src/features/conversation/ConversationClarification.vue', {
    ownerId: 71, runId: 701, request: firstRequest, contextKey: 'reopened',
    taskTitle: first.title, getCsrf: async () => ({ 'X-CSRFToken': 'm3-review' }), onAnswered: firstCard.props.onAnswered,
  })
  assert.match(text(form.tree()), /任务 1 · 任务 1 等待补充/)
  const input = nodes(form.tree()).find(node => node.type === 'textarea')
  await invoke(input.props['onUpdate:modelValue'], '正常工况'); await settle()
  await invoke(form.tree().props.onSubmit, event()); await settle()
  const submission = f.calls.find(call => call.url === submissionPath)
  assert.equal(submission.method, 'POST')
  assert.deepEqual(JSON.parse(submission.options.body), { expected_revision: 1, option_ids: [], text: '正常工况' })
  const resumed = f.streams.at(-1)
  assert.match(resumed.url, /run_id=701&after=12/)
  await resumed.emit('clarification_answered', firstReceipt, 13)
  await resumed.emit('task', task(1, 'running', { restart: true }), 14)
  assert.equal(reopened.state().taskReplies.value[0].stream.text.value, '')
  assert.equal(reopened.state().runTasks.value[0].citations, undefined)
  assert.equal(reopened.state().taskReplies.value[1].stream.text.value, second.answer)
  await resumed.emit('step', { task_id: 1, step_id: 'retrieval', status: 'started', elapsed_ms: 0 }, 15)
  await resumed.emit('step', { task_id: 1, step_id: 'retrieval', status: 'completed', elapsed_ms: 2 }, 16)
  const oneDone = task(1, 'completed', { message_id: 901, answer: '补充条件后的第一项 [1]', citations: [citation(12)] })
  await resumed.emit('answer', { task_id: 1, text: oneDone.answer }, 17)
  await resumed.emit('task', oneDone, 18)
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ ...waiting,
    answer: oneDone.answer + '\n\n' + second.answer, tasks: [oneDone, second, third],
    last_event_sequence: 19, pending_clarification: thirdRequest }) : undefined
  await resumed.emit('clarification', thirdRequest, 19)
  const thirdCard = componentNode(reopened, 'ConversationClarification')
  assert.equal(thirdCard.props.request.task_id, 3)
  assert.deepEqual(thirdCard.props.request.suggestions, thirdRequest.suggestions)
  await firstCard.props.onAnswered(firstReceipt, '迟到的重复回复'); await settle()
  assert.equal(componentNode(reopened, 'ConversationClarification').props.request.task_id, 3)
  assert.deepEqual(reopened.state().runTasks.value.map(({ status }) => status), ['completed', 'completed', 'awaiting_input'])
  assert.equal(reopened.state().runTasks.value[0].citations[0].version_id, 12)
  assert.equal(f.calls.filter(call => call.url === '/api/conversation/runs/' && call.method === 'POST').length, 1)
  await click(button(reopened, '停止生成'))
  const stopped = { ...third, status: 'failed', answer: '停止前已说明的第三项背景', citations: [] }
  f.state.extra = url => url === '/api/conversation/history/501/' ? reply({ id: 501, next_before: null,
    results: [{ ...waiting, answer: [oneDone.answer, second.answer, stopped.answer].join('\n\n'),
      answer_visible: true, question: '三个任务', status: 'cancelled', pending_clarification: null,
      tasks: [oneDone, second, stopped], last_event_sequence: 23 }] }) : undefined
  await reopened.state().loadHistory(501); await settle()
  assert.equal(componentNode(reopened, 'ConversationClarification'), undefined)
  assert.ok(nodes(reopened.tree()).some(node => node.type?.__reviewStub === 'InlineCitedAnswer'
    && node.props.text === stopped.answer))
})

test('task App source revocation clears tasks while failed run preserves true incomplete checklist', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  await stream.emit('task', task(1), 1); await stream.emit('task', task(2), 2)
  await stream.emit('task', task(1, 'running'), 3)
  await stream.emit('task', task(1, 'failed'), 4)
  await stream.emit('error', { detail: '本轮生成失败' }, 5)
  assert.equal(state.runStatus.value, 'failed'); assert.equal(state.showTaskList.value, true)
  assert.deepEqual(state.runTasks.value.map(item => item.status), ['failed', 'pending'])
  await click(button(f.app, '新聊天')); const next = await f.send()
  await next.emit('task', task(1), 1); await next.emit('task', task(2), 2)
  await next.emit('cancelled', { reason: 'access_revoked' }, 3)
  assert.equal(state.runTasks.value.length, 0); assert.equal(state.showTaskList.value, false)
})

test('task App running status recovery preserves received partial task text and resumes the same run', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  await stream.emit('task', task(1), 1); await stream.emit('task', task(2), 2)
  await stream.emit('task', task(1, 'running'), 3); await stream.emit('answer', { task_id: 1, text: '已接收片段' }, 4)
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ id: 701, status: 'running', answer: '', citations: [], last_event_sequence: 4, tasks: [task(1, 'running'), task(2)] }) : undefined
  await invoke(stream.listeners.error, event()); await settle()
  const resumed = f.streams.at(-1)
  assert.notEqual(resumed, stream); assert.match(resumed.url, /run_id=701&after=4/)
  assert.equal(state.taskReplies.value[0].stream.text.value, '已接收片段')
  await resumed.emit('answer', { task_id: 1, text: '与后继片段' }, 5)
  assert.equal(state.taskReplies.value[0].stream.text.value, '已接收片段与后继片段')
  assert.equal(f.calls.filter(call => call.url === '/api/conversation/runs/' && call.method === 'POST').length, 1)
})

test('live task completion retains its stream holder and does not mark newly delivered text historical', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  await stream.emit('task', task(1), 1); await stream.emit('task', task(2), 2)
  await stream.emit('task', task(1, 'running'), 3)
  await stream.emit('answer', { task_id: 1, text: '新收到的第一答' }, 4)
  const holder = state.taskReplies.value[0].stream
  assert.equal(holder.initialVisibleChars.value, 0)
  const one = task(1, 'completed', { message_id: 901, answer: '新收到的第一答', citations: [] })
  await stream.emit('task', one, 5)
  await stream.emit('task', task(2, 'running'), 6)
  const two = task(2, 'completed', { message_id: 902, answer: '终态一次交付第二答', citations: [] })
  await stream.emit('task', two, 7)
  const secondHolder = state.taskReplies.value[1].stream
  assert.equal(secondHolder.initialVisibleChars.value, 0)
  await stream.emit('complete', { answer: one.answer + '\n\n' + two.answer, citations: [], tasks: [one, two] }, 8)
  assert.strictEqual(state.taskReplies.value[0].stream, holder)
  assert.strictEqual(state.taskReplies.value[1].stream, secondHolder)
  assert.equal(holder.initialVisibleChars.value, 0)
  assert.equal(secondHolder.initialVisibleChars.value, 0)
})

test('reopening running history and terminal status mark only restored text as a static prefix', async t => {
  const f = await fixture(t), state = f.app.state()
  const one = task(1, 'completed', { message_id: 901, answer: '上次已经显示第一答', citations: [] })
  f.state.extra = url => url === '/api/conversation/history/501/' ? reply({ id: 501, next_before: null,
    results: [{ id: 701, status: 'running', answer_visible: true, available: true, question: '继续任务',
      answer: one.answer, citations: [], tasks: [one, task(2, 'running')] }] }) : undefined
  await state.loadHistory(501); await settle()
  assert.equal(state.answerStream.initialVisibleChars.value, one.answer.length)
  assert.equal(state.taskReplies.value[0].stream.initialVisibleChars.value, one.answer.length)
  assert.equal(state.taskReplies.value[1].stream.initialVisibleChars.value, 0)
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ id: 701, status: 'completed',
    answer: '服务器已结束并恢复的完整回答', citations: [], tasks: [], last_event_sequence: 8 }) : undefined
  await state.recoverRun(false); await settle()
  assert.equal(state.answerStream.initialVisibleChars.value, state.answer.value.length)
  await click(button(f.app, '新聊天')); await f.send('新的正常问题')
  assert.equal(state.answerStream.initialVisibleChars.value, 0, 'The next question must start with a fresh live queue')
})

test('task App recovery retains each still-running task citation binding without importing it into another task or run', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  await stream.emit('task', task(1), 1); await stream.emit('task', task(2), 2)
  await stream.emit('task', task(1, 'running'), 3)
  const one = task(1, 'completed', { message_id: 901, answer: '第一答 [1]', citations: [citation(11)] })
  await stream.emit('task', one, 4); await stream.emit('task', task(2, 'running'), 5)
  await stream.emit('answer', { task_id: 2, text: '第二答【1】' }, 6)
  await stream.emit('citation', { task_id: 2, citations: [citation(12)] }, 7)
  // Real running snapshots have no answer/message_id/citations fields.
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ id: 701, status: 'running', answer: '第一答 [1]', citations: [{ ...citation(11), task_id: 1 }], last_event_sequence: 7, tasks: [one, task(2, 'running')] }) : undefined
  await invoke(stream.listeners.error, event()); await settle()
  const resumed = f.streams.at(-1)
  assert.match(resumed.url, /run_id=701&after=7/)
  const replies = nodes(f.app.tree()).filter(node => node.type?.__reviewStub === 'LiveAnswerText')
  assert.deepEqual(replies.map(node => node.props.citations.map(item => [item.number, item.version_id])), [[[1, 11]], [[1, 12]]], 'Recovery must retain the running task immutable citation rather than render its marker as plain text')
  assert.equal(state.taskReplies.value[1].stream.text.value, '第二答【1】')
  const authoritative = task(2, 'completed', { message_id: 902, answer: '最终第二答【1】', citations: [citation(13)] })
  await resumed.emit('task', authoritative, 8)
  assert.equal(state.runTasks.value[1].citations[0].version_id, 13)
  await resumed.emit('cancelled', { reason: 'access_revoked' }, 9)
  assert.equal(state.runTasks.value.length, 0)
  await click(button(f.app, '新聊天')); await f.send('另一轮')
  assert.equal(state.runTasks.value.length, 0)
})

test('task App reopens completed task history using each task current source authorization', async t => {
  const f = await fixture(t), state = f.app.state()
  const one = task(1, 'completed', { message_id: 901, answer: '第一答 [1]', citations: [{ ...citation(11), source_available: true }] })
  const two = task(2, 'completed', { message_id: 902, answer: '第二答 [1]', citations: [{ number: 1, source_available: false }] })
  f.state.extra = url => url === '/api/conversation/history/501/' ? reply({ id: 501, next_before: null, results: [{ id: 701, status: 'completed', answer_visible: true, available: true, question: '两个问题', answer: '两答', citations: [], tasks: [one, two] }] }) : undefined
  await state.loadHistory(501); await settle()
  const answers = nodes(f.app.tree()).filter(node => node.type?.__reviewStub === 'InlineCitedAnswer')
  assert.equal(answers.length, 2); assert.equal(answers[0].props.historical, true)
  assert.equal(answers[0].props.citations[0].version_id, 11); assert.equal(answers[1].props.citations[0].source_available, false)
  assert.notEqual(answers[0].props['context-key'] ?? answers[0].props.contextKey, answers[1].props['context-key'] ?? answers[1].props.contextKey)
  assert.equal(state.showTaskList.value, false)
  f.state.extra = url => url === '/api/conversation/history/501/' ? reply({ id: 501, next_before: null, results: [{ id: 701, status: 'failed', answer_visible: false, available: false, question: '', answer: '', citations: [], tasks: [] }] }) : undefined
  await state.loadHistory(501); await settle()
  assert.equal(state.runTasks.value.length, 0); assert.equal(componentNode(f.app, 'InlineCitedAnswer'), undefined)
})

test('history keeps every question outside the folded process and expands only the linked interruption', async t => {
  const f = await fixture(t), state = f.app.state()
  const first = task(1, 'completed', { message_id: 901, answer: 'Tray A [1]', citations: [{ ...citation(11), source_available: true }] })
  const last = task(2, 'completed', { message_id: 902, final_summary: true, answer: 'Both trays [1]',
    citations: [{ ...citation(12), source_available: true }] })
  const stopped = { status: 'cancelled', answer_visible: true, available: true, answer: '', citations: [], tasks: [] }
  const results = [
    { ...stopped, id: 703, question: 'Continue', status: 'completed', anchor_run_id: 701, answer: last.answer, tasks: [first, last] },
    { ...stopped, id: 702, question: 'Another question', status: 'failed' },
    { ...stopped, id: 701, question: 'Compare trays', clarification_reply: 'Both trays' },
  ]
  f.state.extra = url => url === '/api/conversation/history/501/' ? reply({ id: 501, next_before: null, results }) : undefined
  await state.loadHistory(501); await settle()
  const turns = () => nodes(f.app.tree()).filter(n => n.type === 'article' && n.props?.['data-message-id'])
  const questions = turn => nodes(turn).filter(n => n.props?.class === 'conversation-question').map(text)
  const shell = turn => nodes(turn).find(n => n.props?.class === 'turn-collapse-shell')
  const check = expanded => {
    const [original, other, current] = turns()
    assert.deepEqual(turns().map(n => n.props['data-turn-mode']), ['absorbed_interrupted', 'interrupted_steps', 'completed_summary'])
    assert.deepEqual(turns().map(questions), [['Compare trays', '本轮补充：Both trays'], ['Another question'], ['Continue']])
    assert.deepEqual(questions(shell(original)), [])
    assert.equal(shell(original).props['aria-hidden'], !expanded)
    assert.equal(Boolean(shell(original).props.inert), !expanded)
    assert.equal(other.props['data-process-expanded'], true)
    assert.equal(current.props['data-process-expanded'], expanded)
    const answers = nodes(current).filter(n => n.type?.__reviewStub === 'InlineCitedAnswer')
    assert.deepEqual(answers.map(n => n.props.citations[0].version_id), [11, 12])
    const hidden = nodes(current).filter(n => n.props?.['aria-hidden'] === true).flatMap(nodes)
    assert.equal(hidden.includes(answers[0]), !expanded)
    assert.equal(hidden.includes(answers[1]), false)
  }
  check(false)
  await click(button(f.app, '查看完整过程'))
  check(true)
  await click(button(f.app, '收起过程'))
  check(false)
  for (const replacement of [{ ...last, answer: ' ' }, { ...last, final_summary: false }]) {
    state.historyTurns.value = [{ ...results[0], tasks: [first, replacement] }, ...results.slice(1)]
    await settle()
    assert.equal(state.turnPlan('turn:701').mode, 'interrupted_steps')
    assert.equal(state.isTurnProcessExpanded('turn:703'), true)
    assert.equal(button(f.app, '查看完整过程'), undefined)
  }
})

test('single answers keep failed or degraded activity visible even after the turn completes', async t => {
  const f = await fixture(t), state = f.app.state()
  const run = { id: 701, question: 'Check tray A', status: 'completed', answer_visible: true, available: true,
    answer: 'Partial result', citations: [], tasks: [] }
  const step = { step_id: 'web_search', status: 'completed', elapsed_ms: 10 }
  for (const result of ['ok', 'failed', 'fallback']) {
    state.historyTurns.value = [{ ...run, artifacts: { steps: [{ ...step, result }], activities: [] } }]
    assert.equal(state.isTurnProcessExpanded('turn:701'), result !== 'ok')
  }
  state.historyTurns.value = [{ ...run, artifacts: { steps: [], activities: [{ status: 'degraded' }] } }]
  assert.equal(state.isTurnProcessExpanded('turn:701'), true)
})

test('task App accepts repeated named steps across task scopes and rejects a task answer outside its running state', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  let id = 0
  for (const name of ['scope_resolution', 'intent']) {
    await stream.emit('step', { step_id: name, status: 'started', elapsed_ms: 0 }, ++id)
    await stream.emit('step', { step_id: name, status: 'completed', elapsed_ms: 1 }, ++id)
  }
  await stream.emit('task', task(1), ++id); await stream.emit('task', task(2), ++id)
  for (const task_id of [1, 2]) {
    await stream.emit('task', task(task_id, 'running'), ++id)
    for (const step_id of task_id === 1 ? ['retrieval', 'answer_generation'] : ['intent', 'retrieval', 'answer_generation']) {
      await stream.emit('step', { task_id, step_id, status: 'started', elapsed_ms: 0 }, ++id)
      await stream.emit('step', { task_id, step_id, status: 'completed', elapsed_ms: 1 }, ++id)
    }
    await stream.emit('task', task(task_id, 'completed', { message_id: 900 + task_id, answer: `答案${task_id}`, citations: [] }), ++id)
  }
  assert.equal(state.runSteps.value.filter(step => step.step_id === 'retrieval').length, 2)
  assert.notEqual(state.runStatus.value, 'failed')
  await stream.emit('answer', { task_id: 1, text: '不得追加已提交任务' }, ++id)
  assert.equal(state.runStatus.value, 'failed'); assert.doesNotMatch(state.answer.value, /不得追加/)
})

test('mixed-route trace shows intent first and confirms internal scope only for its own task', async t => {
  const f = await fixture(t), stream = await f.send('三个需要不同路径的问题'), state = f.app.state()
  let id = 0
  async function step(step_id, fields = {}, completed = {}) {
    await stream.emit('step', { step_id, ...fields, status: 'started', elapsed_ms: 0 }, ++id)
    await stream.emit('step', { step_id, ...fields, status: 'completed', elapsed_ms: 1, ...completed }, ++id)
  }
  await step('intent', {}, { result: 'mixed' })
  const routes = ['direct', 'retrieve', 'web']
  for (const [index, intent] of routes.entries()) await stream.emit('task', task(index + 1, 'pending', { intent }), ++id)
  const completed = []
  for (const [index, intent] of routes.entries()) {
    const task_id = index + 1
    await stream.emit('task', task(task_id, 'running', { intent }), ++id)
    await step('intent', { task_id }, { result: intent })
    if (intent === 'retrieve') {
      await step('scope_resolution', { task_id })
      await step('retrieval', { task_id })
    }
    if (intent === 'web') await step('web_search', { task_id }, { result: 'failed' })
    await step('answer_generation', { task_id })
    const finished = task(task_id, 'completed', { intent, message_id: 900 + task_id, answer: `答案${task_id}`, citations: [] })
    completed.push(finished)
    await stream.emit('task', finished, ++id)
  }
  await stream.emit('complete', { answer: completed.map(item => item.answer).join('\n\n'), citations: [], tasks: completed }, ++id)
  assert.equal(state.runStatus.value, 'completed')
  assert.equal(state.runSteps.value[0].step_id, 'intent')
  assert.deepEqual(state.runSteps.value.filter(step => step.step_id === 'scope_resolution').map(step => step.task_id), [2])
  const timeline = await f.mount('./src/features/conversation/ConversationRunArtifacts.vue', {
    runStatus: 'completed', steps: state.runSteps.value, tasks: state.runTasks.value, initiallyExpanded: true, comparison: null,
  })
  const labels = text(timeline.tree())
  assert.match(labels, /按任务选择来源/)
  assert.match(labels, /直接回答 · 已完成/)
  assert.match(labels, /查资料 · 已完成/)
  assert.match(labels, /联网搜索 · 已完成/)
  assert.match(labels, /未取得网页结果/)
  assert.doesNotMatch(labels, /仅用内部资料/)
  timeline.props.steps = [{ ...state.runSteps.value[0], result: 'fallback' }]
  await settle()
  assert.match(text(timeline.tree()), /按可用信息回答/)
  assert.doesNotMatch(text(timeline.tree()), /按检索处理/)
})

test('one task can consult public search after document evidence and preserve its web citation and separate role on recovery', async t => {
  const f = await fixture(t), stream = await f.send('综合公开报道、内部资料与工单进度'), state = f.app.state()
  let id = 0
  async function step(step_id, outcome = {}) {
    await stream.emit('step', { step_id, task_id: 1, status: 'started', elapsed_ms: 0 }, ++id)
    await stream.emit('step', { step_id, task_id: 1, status: 'completed', elapsed_ms: 4, ...outcome }, ++id)
  }
  await stream.emit('task', task(1), ++id)
  await stream.emit('task', task(1, 'running'), ++id)
  await step('retrieval')
  await step('evidence_validation')
  await stream.emit('business_tool', { task_id: 1, tool: 'tickets.get_ticket', status: 'ok' }, ++id)
  await step('web_search', { result: 'ok' })
  await step('answer_generation')

  const answer = '内部原文[1]与公开报道[2]。'
  const sources = [citation(13), { kind: 'web', title: '公开报道', url: 'https://example.org/report', snippet: '公开文本' }]
  const completed = task(1, 'completed', { message_id: 901, answer, citations: sources })
  await stream.emit('answer', { task_id: 1, text: answer }, ++id)
  await stream.emit('citation', { task_id: 1, citations: sources }, ++id)
  await stream.emit('task', completed, ++id)
  await stream.emit('complete', { answer, citations: sources.map(source => ({ ...source, task_id: 1 })), tasks: [completed] }, ++id)
  assert.equal(state.runStatus.value, 'completed')
  assert.deepEqual(state.runSteps.value.map(item => item.step_id), ['retrieval', 'evidence_validation', 'web_search', 'answer_generation'])
  assert.equal(state.runActivities.value[0].role, 'mcp')

  const steps = state.runSteps.value, activities = state.runActivities.value
  const recoveredSources = sources.map(source => ({ ...source, source_available: true }))
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ id: 701, status: 'completed', answer,
    citations: recoveredSources, tasks: [{ ...completed, citations: recoveredSources }], last_event_sequence: id,
    artifacts: { steps, activities, comparison: null, reasoning_deferred: false } }) : undefined
  await state.recoverRun(false)
  const timeline = await f.mount('./src/features/conversation/ConversationRunArtifacts.vue', {
    steps: state.runSteps.value, activities: state.runActivities.value, comparison: null, historical: true, initiallyExpanded: true,
  })
  assert.match(text(timeline.tree()), /公开联网搜索/)
  assert.match(text(timeline.tree()), /已取得网页结果/)
  const roles = nodes(timeline.tree()).map(node => node.props?.['data-role'])
  assert.ok(roles.includes('web') && roles.includes('document') && roles.includes('mcp'))

  const inline = await f.mount('./src/features/conversation/InlineCitedAnswer.vue', {
    text: answer, citations: state.runTasks.value[0].citations.map((source, index) => ({ ...source, number: index + 1 })),
    historical: true,
  })
  assert.ok(button(inline, '查看来源 1'))
  const web = nodes(inline.tree()).find(node => node.type === 'a' && node.props?.['aria-label'] === '网络来源 2')
  assert.equal(web?.props.href, sources[1].url)
  assert.equal(web.props.target, '_blank')
  assert.match(web.props.rel, /noopener noreferrer/)
})

test('task App preserves backend full 8000-character single-task fallback without inventing a checklist', async t => {
  const f = await fixture(t), stream = await f.send(), state = f.app.state()
  const original = '问'.repeat(8000), pending = task(1, 'pending', { question: original })
  await stream.emit('task', pending, 1); await stream.emit('task', { ...pending, status: 'running' }, 2)
  assert.equal(state.runTasks.value[0].question, original)
  assert.notEqual(state.runStatus.value, 'failed'); assert.equal(state.showTaskList.value, false)
})



test('rerank failures retain safe named messages in recovered and SSE task runs', async t => {
  const f = await fixture(t), stream = await f.send()
  f.state.extra = url => url === '/api/conversation/runs/701/' ? reply({ id: 701, status: 'failed', answer: '', citations: [], last_event_sequence: 4, error_code: 'rerank_deadline' }) : undefined
  await f.app.state().recoverRun(false); await settle()
  assert.match(f.app.state().error.value, /重排超时/); assert.equal(stream.closed, true)
  assert.equal(f.app.state().runStatus.value, 'failed')
  assert.equal(f.streams.length, 1)
  for (const code of ['rerank_response_invalid', 'rerank_source_changed', 'rerank_response_invalid_extra']) {
    const next = await f.send()
    const streamCount = f.streams.length
    await next.emit('error', { error_code: code, detail: 'UNTRUSTED_PROVIDER_DETAIL' }, 5)
    assert.doesNotMatch(f.app.state().error.value, /UNTRUSTED_PROVIDER_DETAIL|rerank_/)
    assert.equal(next.closed, true); assert.equal(f.app.state().running.value, false)
    assert.equal(f.app.state().runStatus.value, 'failed')
    assert.equal(f.streams.length, streamCount, 'Named failure cannot reconnect as a new stream')
    if (code === 'rerank_response_invalid') assert.match(f.app.state().error.value, /重排模型/)
    if (code === 'rerank_source_changed') assert.match(f.app.state().error.value, /资料或权限/)
  }
})

test('upstream model failures report a localized cause without disclosing the upstream response', async t => {
  const f = await fixture(t)
  for (const [error_code, notice] of [
    ['model_response_too_large', /模型输出过长/],
    ['model_incomplete_response', /模型响应提前结束/],
    ['model_upstream_unavailable', /模型服务暂不可用/],
    ['model_invalid_response', /模型响应格式异常/],
  ]) {
    const stream = await f.send()
    await stream.emit('error', { error_code, detail: 'UPSTREAM_PRIVATE' }, 1)
    assert.match(f.app.state().error.value, notice)
    assert.doesNotMatch(f.app.state().error.value, /UPSTREAM_PRIVATE/)
    assert.equal(f.app.state().runStatus.value, 'failed')
  }
})

test('workspace system appearance listener is removed on unmount and not duplicated after remount', async t => {
  const f = await fixture(t)
  assert.equal(f.schemeListeners.size, 1)
  f.app.state().chooseWorkspaceAppearance('system')
  for (const listener of f.schemeListeners) listener({ matches: false })
  await settle()
  assert.equal(f.app.state().effectiveAppearance.value, 'light')
  f.app.unmount(); await settle()
  assert.equal(f.schemeListeners.size, 0)
  const mounted = await f.mount('./src/App.vue')
  assert.equal(f.schemeListeners.size, 1)
  mounted.unmount(); await settle()
  assert.equal(f.schemeListeners.size, 0)
})

test('actual composer blocks post-composition Enter at 499ms and permits the next independent Enter at 500ms', async t => {
  const f = await fixture(t)
  let now = 1000
  t.mock.method(performance, 'now', () => now)
  const input = nodes(f.app.tree()).find(node => node.type === 'textarea' && node.props?.id === 'conversation-question')
  await invoke(input.props['onUpdate:modelValue'], 'Authorized question')
  await invoke(input.props.onCompositionstart, event())
  let prevented = false
  await invoke(input.props.onKeydown, event({ key: 'Enter', isComposing: true, preventDefault() { prevented = true } }))
  await settle()
  assert.equal(prevented, false, 'Candidate confirmation must keep its native action')
  assert.equal(f.streams.length, 0)
  await invoke(input.props.onKeyup, event({ key: 'Enter' }))
  await invoke(input.props.onCompositionend, event())
  now = 1499
  prevented = false
  await invoke(input.props.onKeydown, event({ key: 'Enter', shiftKey: true, preventDefault() { prevented = true } }))
  assert.equal(prevented, false, 'Shift+Enter keeps the native newline during the guard window')
  await invoke(input.props.onKeyup, event({ key: 'Enter' }))
  await invoke(input.props.onKeydown, event({ key: 'Enter', preventDefault() { prevented = true } }))
  await settle()
  assert.equal(prevented, true)
  assert.equal(f.streams.length, 0, '499ms must not dispatch a run')
  await invoke(input.props.onKeyup, event({ key: 'Enter' }))
  now = 1500
  await invoke(input.props.onKeydown, event({ key: 'Enter' }))
  await settle()
  assert.equal(f.streams.length, 1)
  assert.equal(f.calls.filter(call => call.url === '/api/conversation/runs/' && call.method === 'POST').length, 1)
})

test('actual composer normal Enter without composition sends immediately while keyCode229 does not', async t => {
  const f = await fixture(t)
  const input = nodes(f.app.tree()).find(node => node.type === 'textarea' && node.props?.id === 'conversation-question')
  await invoke(input.props['onUpdate:modelValue'], 'Normal question')
  await invoke(input.props.onKeydown, event({ key: 'Enter', keyCode: 229 }))
  await settle()
  assert.equal(f.streams.length, 0)
  await invoke(input.props.onKeyup, event({ key: 'Enter', keyCode: 229 }))
  await invoke(input.props.onKeydown, event({ key: 'Enter' }))
  await settle()
  assert.equal(f.streams.length, 1)
})
