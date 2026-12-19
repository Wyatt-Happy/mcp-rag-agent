import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { vnodeNodes, vnodeText, selectFixtureModel, fixtureModelChoice } from './tests/app-fixture.mjs'

const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate) }
const reply = (data = {}, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const deferred = () => { let resolve, reject; const promise = new Promise((done, fail) => { resolve = done; reject = fail }); return { promise, resolve, reject } }
const nodes = vnodeNodes
const text = vnodeText
const label = node => String(node?.props?.['aria-label'] || text(node)).trim()
const button = (tree, value) => nodes(tree).find(node => node.type === 'button' && label(node) === value)
const disabled = node => node?.props?.disabled === true || node?.props?.disabled === ''
const invoke = (handler, value) => Array.isArray(handler) ? Promise.all(handler.map(fn => fn(value))) : handler?.(value)
const event = fields => ({ preventDefault() {}, stopPropagation() {}, ...fields })
const focus = () => ({ isConnected: true, focus() { document.activeElement = this } })
const click = async node => {
  assert.ok(node, 'Expected an actual rendered action'); assert.equal(disabled(node), false)
  const target = focus(); await invoke(node.props?.onClick, event({ target, currentTarget: target })); await settle()
}
const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} })
const classList = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
const allScope = { version: 1, mode: 'all' }
const group = (id, name, qaAvailable = true) => ({
  id, name, revision: 7, is_system: false, is_creator: false,
  allowed_actions: ['request_leave'], qa_available: qaAvailable, member_count: 1, file_count: qaAvailable ? 2 : 0,
})
const groupPage = (results, offset = 0, limit = 30, has_next = false) => ({ results, limit, offset, has_next })
let serial = 0
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `group-picker-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8')), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true }).content : descriptor.script.content
  source = source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`)
    .replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '')
    .replace(/from (['"])([^'"]+)\1/g, (all, quote, specifier) => `from '${specifier.startsWith('.')
      ? new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, url).href : import.meta.resolve(specifier)}'`)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// ${serial++}`).toString('base64')}`)).default
  let render
  if (!inline) {
    const compiled = compileTemplate({ source: descriptor.template.content, filename: relative, id, compilerOptions: { expressionPlugins: ['typescript'] } })
    assert.deepEqual(compiled.errors, [])
    render = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g,
      `from '${import.meta.resolve('vue')}'`))).toString('base64')}`)).render
  }
  return { component, render }
}
function bindRef(view, node, target) {
  for (const binding of Array.isArray(node.ref) ? node.ref : node.ref ? [node.ref] : []) {
    if (Vue.isRef(binding.r)) binding.r.value = target
    else if (typeof binding.r === 'string' && Vue.isRef(view.state()?.[binding.r])) view.state()[binding.r].value = target
    else if (typeof binding.r === 'function') binding.r(target, {})
  }
}
async function fixture(t) {
  const saved = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)])
  const owned = [], calls = [], values = new Map(), streams = []
  const storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=project-review-token', hidden: false, activeElement: null,
    documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classList(), setAttribute() {} },
    body: { style: style(), classList: classList() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'),
    history: { replaceState() {} }, navigator: { userAgent: 'Controlled group picker review' },
    matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  const state = {
    identity: { id: 71, username: 'synthetic-project-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false },
    groups: [group(21, 'PICKER-GROUP-A', true), group(22, 'PICKER-GROUP-B', true), group(23, 'PICKER-GROUP-EMPTY', false)],
    directory: null, metadata: null, projectRead: null, run: null,
  }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), method = options.method || 'GET', parsed = new URL(url, 'http://localhost')
    calls.push({ url, method, options })
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/' || url === '/api/identity/login/') return reply(state.identity)
    if (url === '/api/identity/csrf/') return reply({})
    if (url === '/api/identity/logout/') return reply({}, 204)
    if (url.startsWith('/api/conversation/history/?view=sidebar')) return reply({ results: [501, 502].map(id => ({ id,
      title: `EXISTING-${id}`, created_at: '2026-10-23T00:00:00Z', last_activity_at: '2026-10-23T00:00:00Z',
      latest_run: { id: 700, status: 'completed' } })), next_cursor: null })
    if (parsed.pathname === '/api/groups/' && method === 'GET') return state.directory
      ? state.directory(url, options) : reply(groupPage(state.groups, Number(parsed.searchParams.get('offset') || 0), 30, false))
    const projRead = parsed.pathname.match(/^\/api\/conversation\/projects\/(\d+)\/$/)
    if (projRead && method === 'GET') return state.projectRead
      ? state.projectRead(url, options) : reply({ id: Number(projRead[1]), name: 'HISTORICAL-PROJ', revision: 19,
        scope_definition: { version: 1, mode: 'group', group_id: 91 }, scope_status: 'available',
        created_at: '2026-10-23T00:00:00Z', updated_at: '2026-10-23T00:00:00Z' })
    if (/^\/api\/conversation\/history\/\d+\/scope\/$/.test(parsed.pathname)) return state.metadata
      ? state.metadata(url, options) : reply({ version: 'conversation-scope/v1', conversation_id: 501,
        conversation_revision: 13, project_id: null, project_revision: null, scope_definition: allScope })
    if (/^\/api\/conversation\/history\/\d+\/$/.test(parsed.pathname)) return reply({ id: Number(parsed.pathname.split('/')[4]),
      knowledge_base_id: null, results: [{ id: 700, status: 'completed', scope_mode: 'auto', answer_visible: true,
        question: 'Prior delivered question', answer: 'Prior delivered answer', citations: [] }], next_before: null })
    if (url === '/api/conversation/runs/' && method === 'POST') return state.run ? state.run(url, options)
      : reply({ id: 701, conversation_id: 501, status: 'queued', scope_mode: 'auto', knowledge_base_id: null })
    throw new Error(`Unexpected controlled request: ${method} ${url}`)
  }
  globalThis.EventSource = class {
    constructor(url) { this.url = url; this.listeners = new Map(); streams.push(this) }
    addEventListener(type, handler) { this.listeners.set(type, handler) }
    close() { this.closed = true }
  }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  async function mount(relative, props = {}) {
    const d = await definition(relative), reactiveProps = Vue.reactive(props), treeRef = Vue.shallowRef()
    let state, exposed
    const component = { ...d.component, setup(p, context) {
      const instance = Vue.getCurrentInstance(); state = d.component.setup(p, context); exposed = instance.exposed
      return () => { treeRef.value = typeof state === 'function' ? state(instance.proxy, []) : d.render(Vue.proxyRefs(state), []); return null }
    } }
    const host = renderer.createApp({ setup: () => () => Vue.h(component, reactiveProps) }); host.mount({})
    let alive = true; const unmount = () => { if (alive) { alive = false; host.unmount(); treeRef.value = null } }; owned.push(unmount)
    await settle()
    return { tree: () => treeRef.value, treeRef, state: () => state, exposed: () => exposed, props: reactiveProps, unmount }
  }
  t.after(async () => { for (const dispose of owned.reverse()) dispose(); await settle()
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const app = await mount('./src/App.vue')
  assert.equal(app.state().isAuthenticated.value, true, 'Original real App identity bootstrap must pass first')
  assert.equal(app.state().sidebarLoaded.value, true, 'Original actual auto-sidebar response must be accepted')
  selectFixtureModel(app.tree()); await settle()
  assert.equal(nodes(app.tree()).some(node => node.type?.__reviewStub === 'ConversationProjectPicker'), false,
    'Retired personal project picker must not mount in App')
  const pickerProps = current => ({
    ownerId: current.props['owner-id'] ?? current.props.ownerId,
    contextKey: current.props['context-key'] ?? current.props.contextKey,
    selectedGroup: (current.props['selected-group'] ?? current.props.selectedGroup) ?? null,
    disabled: current.props.disabled,
    onSelect: current.props.onSelect,
    onIdentityExpired: current.props.onIdentityExpired,
  })
  const child = () => nodes(app.tree()).find(node => node.type?.__reviewStub === 'ConversationGroupPicker')
  let picker = child() ? await mount('./src/features/conversation/ConversationGroupPicker.vue', pickerProps(child())) : null
  const syncPicker = async () => {
    const current = child()
    if (!current) { picker?.unmount(); picker = null; return }
    const mapped = pickerProps(current)
    if (!picker) { picker = await mount('./src/features/conversation/ConversationGroupPicker.vue', mapped); return }
    for (const key of Object.keys(picker.props)) if (!(key in mapped)) delete picker.props[key]
    Object.assign(picker.props, mapped)
  }
  const tree = () => [app.tree(), picker?.tree()]
  return { app, picker: () => picker, tree, state, calls, streams, mount, syncPicker,
    writes: () => calls.filter(call => call.method !== 'GET'), runs: () => calls.filter(call => call.url === '/api/conversation/runs/') }
}

const containing = (tree, value) => nodes(tree).find(node => node.type === 'button' && text(node).includes(value))
const entry = f => button(f.tree(), '选择项目组') || nodes(nodes(f.tree()).find(node => String(node.props?.class).includes('conversation-range')))
  .find(node => node.type === 'button')
async function ready(f) {
  await f.syncPicker()
  const node = entry(f)
  assert.ok(node && !disabled(node) && typeof node.props?.onClick === 'function',
    'Actual authenticated App must expose an actionable project-group picker')
  return node
}
async function fill(node, value) {
  assert.ok(node, 'Expected an actual rendered input')
  await invoke(node.props?.['onUpdate:modelValue'], value)
  await invoke(node.props?.onInput, event({ target: { value } })); await settle()
}
async function openChooser(f) { await click(await ready(f)); await settle() }
async function choose(f, name) {
  await openChooser(f)
  await click(containing(f.tree(), name)); await f.syncPicker(); await settle()
}
async function question(f, value) {
  await fill(nodes(f.app.tree()).find(node => node.type === 'textarea' && node.props?.id === 'conversation-question'), value)
}
const submitQuestion = f => invoke(nodes(f.app.tree()).find(node => node.type === 'form'
  && String(node.props?.class).includes('conversation-composer'))?.props?.onSubmit, event())
async function existing(f, id = 501) {
  await click(containing(f.app.tree(), `EXISTING-${id}`)); await settle()
  assert.equal(f.app.state().conversationId.value, id, 'Use the actual sidebar history action')
}
const scopeMetadata = (definition, fields = {}) => ({ version: 'conversation-scope/v1', conversation_id: 501,
  conversation_revision: 13, project_id: null, project_revision: null, scope_definition: definition, ...fields })

test('actual auto App opens the real project-group directory without retired personal project creation', async t => {
  const f = await fixture(t)
  await openChooser(f)
  assert.ok(f.calls.some(call => call.method === 'GET' && new URL(call.url, 'http://localhost').pathname === '/api/groups/'),
    'Opening the real action must request GET /api/groups/')
  assert.equal(f.calls.some(call => call.url.includes('/api/conversation/projects/')), false)
  assert.equal(button(f.tree(), '新建项目'), undefined, 'Retired personal project creation must not appear')
  assert.equal(nodes(f.tree()).some(node => node.type === 'input' && node.props?.type === 'search'), false, 'Retired search box must not appear')
  assert.match(text(f.tree()), /PICKER-GROUP-A/)
  assert.match(text(f.tree()), /PICKER-GROUP-B/)
  assert.match(text(f.tree()), /PICKER-GROUP-EMPTY.*暂无可问答资料/)
  assert.equal(disabled(containing(f.tree(), 'PICKER-GROUP-EMPTY')), true, 'Unavailable QA group must stay disabled')
  assert.equal(f.runs().length, 0, 'Opening the directory must not create a run')

  await click(containing(f.tree(), 'PICKER-GROUP-A')); await f.syncPicker(); await settle()
  assert.equal(f.app.state().selectedGroup.value?.id, 21)
  assert.match(text(f.tree()), /PICKER-GROUP-A/)
  assert.equal(f.runs().length, 0)
  assert.equal(f.writes().length, 0, 'Selection never creates a personal project or moves a conversation')

  await click(button(f.tree(), '不限定项目组')); await f.syncPicker(); await settle()
  assert.equal(f.app.state().selectedGroup.value, null)
  assert.match(text(f.tree()), /选择项目组/)

  f.state.directory = url => {
    const offset = Number(new URL(url, 'http://localhost').searchParams.get('offset') || 0)
    if (offset === 30) return reply(groupPage([group(61, '北线 <img src=x onerror=untrusted()>')], 30, 30, false), 200)
    return reply(groupPage(Array.from({ length: 30 }, (_, i) => group(1 + i, `PAGE-${1 + i}`)), 0, 30, true))
  }
  await openChooser(f)
  await click(button(f.tree(), '更多项目组'))
  assert.match(text(f.tree()), /北线 <img src=x onerror=untrusted\(\)>/)
  assert.equal(nodes(f.tree()).some(node => node.type === 'img' && node.props?.src === 'x'), false, 'Group names are text, never HTML')
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); await settle()
  assert.equal(f.writes().length, 0)
  assert.equal(f.runs().length, 0)
})

test('actual App sends selected group scope and enforces historical scope revisions without fallback', async t => {
  const f = await fixture(t)
  await ready(f)
  await choose(f, 'PICKER-GROUP-A')
  f.state.run = () => reply({ detail: 'UNTRUSTED_SCOPE_SECRET' }, 409)
  await question(f, 'new selected group question'); await submitQuestion(f); await settle()
  assert.deepEqual(JSON.parse(f.runs().at(-1).options.body), {
    question: 'new selected group question',
    model_choice: fixtureModelChoice,
    scope_selection: { version: 'conversation-selection/v1', conversation_revision: null,
      project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'group', group_id: 21 } },
  })
  assert.equal(f.runs().length, 1, 'Run409 does not retry or drop the scope')
  assert.equal(f.app.state().query.value, 'new selected group question')
  assert.doesNotMatch(text(f.tree()), /UNTRUSTED_SCOPE_SECRET/)

  await click(button(f.tree(), '新聊天')); await f.syncPicker(); await settle()
  await choose(f, 'PICKER-GROUP-B')
  f.state.run = null
  await question(f, 'second group question'); await submitQuestion(f); await settle()
  assert.deepEqual(JSON.parse(f.runs().at(-1).options.body), {
    question: 'second group question',
    model_choice: fixtureModelChoice,
    scope_selection: { version: 'conversation-selection/v1', conversation_revision: null,
      project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'group', group_id: 22 } },
  })
  // Finish the active stream before starting the next new conversation
  await invoke(f.streams.at(-1).listeners.get('complete'), { lastEventId: '1', data: JSON.stringify({ answer: 'OK', citations: [] }) }); await settle()

  await click(button(f.tree(), '新聊天')); await f.syncPicker(); await settle()
  await question(f, 'unscoped draft'); await submitQuestion(f); await settle()
  assert.deepEqual(JSON.parse(f.runs().at(-1).options.body), { question: 'unscoped draft', model_choice: fixtureModelChoice })
  await invoke(f.streams.at(-1).listeners.get('complete'), { lastEventId: '1', data: JSON.stringify({ answer: 'OK2', citations: [] }) }); await settle()

  await click(button(f.tree(), '新聊天')); await f.syncPicker(); await settle()
  const groupMeta = scopeMetadata({ version: 1, mode: 'group', group_id: 91 }, { project_id: 22, project_revision: 19 })
  let currentMetadata = groupMeta
  f.state.metadata = () => reply(currentMetadata)
  await existing(f); await f.syncPicker(); await settle()
  assert.ok(!entry(f) || disabled(entry(f)), 'An existing conversation cannot expose draft group selection')
  for (const item of [groupMeta, scopeMetadata({ version: 1, mode: 'files', document_ids: [301] }, { conversation_revision: 20 }),
      scopeMetadata(allScope, { conversation_revision: 21 })]) {
    currentMetadata = item
    const beforeRead = f.calls.filter(call => call.url === '/api/conversation/history/501/scope/').length
    await question(f, 'existing scoped question'); await submitQuestion(f); await settle()
    const reads = f.calls.filter(call => call.url === '/api/conversation/history/501/scope/')
    assert.ok(reads.length > beforeRead, 'Every existing continuation must read fresh scope metadata')
    assert.equal(reads.at(-1).method, 'GET'); assert.equal(reads.at(-1).options.credentials, 'same-origin')
    assert.equal(reads.at(-1).options.body, undefined)
    const expected = { question: 'existing scoped question', model_choice: fixtureModelChoice, conversation_id: 501 }
    if (item.project_id !== null || item.scope_definition.mode !== 'all') expected.scope_selection = {
      version: 'conversation-selection/v1', conversation_revision: item.conversation_revision,
      project_id: item.project_id, project_revision: item.project_revision, scope_definition: allScope }
    assert.deepEqual(JSON.parse(f.runs().at(-1).options.body), expected)
    await invoke(f.streams.at(-1).listeners.get('complete'), { lastEventId: '1', data: JSON.stringify({ answer: 'CONT', citations: [] }) }); await settle()
  }

  for (const failed of [() => reply({ detail: 'UNTRUSTED_SCOPE_SECRET' }, 403),
      () => reply(scopeMetadata(allScope, { conversation_id: 999 })),
      () => reply({ ...scopeMetadata(allScope), unexpected: true })]) {
    f.state.metadata = failed
    const count = f.runs().length
    await question(f, 'keep failed question'); await submitQuestion(f); await settle()
    assert.equal(f.runs().length, count, 'Scope failure must not create an unscoped fallback run')
    assert.equal(f.app.state().query.value, 'keep failed question')
    assert.doesNotMatch(text(f.tree()), /UNTRUSTED_SCOPE_SECRET/)
    assert.ok(nodes(f.app.tree()).some(node => node.props?.role === 'alert'))
  }

  f.state.metadata = () => reply(scopeMetadata({ version: 1, mode: 'files', document_ids: [301] }, { conversation_revision: 30 }))
  f.state.run = null
  await question(f, 'accepted scoped continuation'); await submitQuestion(f); await settle()
  assert.ok(f.streams.length >= 1, 'A valid scoped run must connect through the original EventSource')
  const activeStream = f.streams.at(-1)
  assert.match(activeStream.url, /run_id=701/)
  assert.equal(JSON.parse(f.runs().at(-1).options.body).scope_selection.conversation_revision, 30)
  await invoke(activeStream.listeners.get('complete'), { lastEventId: '1',
    data: JSON.stringify({ answer: 'CONTROLLED-SCOPED-ANSWER', citations: [] }) }); await settle()
  assert.equal(f.app.state().answer.value, 'CONTROLLED-SCOPED-ANSWER')
  assert.equal(f.app.state().runStatus.value, 'completed')
})

test('actual group picker close refusal and identity epochs discard late directory and scope metadata', async t => {
  const f = await fixture(t)
  await ready(f)
  const directory = deferred(); f.state.directory = () => directory.promise
  const opening = click(entry(f)); await settle()
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); await settle()
  directory.resolve(reply(groupPage([group(90, 'LATE-CLOSED-DIRECTORY')]))); await opening; await settle()
  assert.doesNotMatch(text(f.tree()), /LATE-CLOSED-DIRECTORY/)

  const late401 = deferred(); f.state.directory = () => late401.promise
  const opening401 = click(entry(f)); await settle()
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); await settle()
  late401.resolve(reply({}, 401)); await opening401; await settle()
  assert.equal(f.app.state().isAuthenticated.value, true, 'Closed popup late 401 cannot expire current identity')

  f.state.directory = () => reply({ detail: 'UNTRUSTED_DIR_SECRET' }, 403)
  await openChooser(f)
  assert.doesNotMatch(text(f.tree()), /UNTRUSTED_DIR_SECRET/)
  assert.ok(nodes(f.tree()).some(node => node.props?.role === 'alert'))
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); await settle()

  f.state.directory = () => reply({ invalid: true }, 200)
  await openChooser(f)
  assert.ok(nodes(f.tree()).some(node => node.props?.role === 'alert'))
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); await settle()

  f.state.metadata = () => reply(scopeMetadata(allScope))
  await existing(f)
  const meta = deferred(); f.state.metadata = () => meta.promise
  await question(f, 'old owner pending scope'); const asking = submitQuestion(f); await settle()
  await click(button(f.tree(), '我的：synthetic-project-owner')); await click(button(f.tree(), '退出登录')); await settle()
  assert.equal(f.app.state().isAuthenticated.value, false)
  meta.resolve(reply(scopeMetadata(allScope))); await asking; await settle()
  assert.equal(f.runs().length, 0, 'Late scope result after logout cannot create a run')
  assert.equal(f.writes().filter(call => call.url === '/api/conversation/projects/').length, 0)
})
