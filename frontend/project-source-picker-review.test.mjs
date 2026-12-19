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
const containing = (tree, value) => nodes(tree).find(node => node.type === 'button' && text(node).includes(value))
const disabled = node => node?.props?.disabled === true || node?.props?.disabled === ''
const invoke = (handler, value) => Array.isArray(handler) ? Promise.all(handler.map(fn => fn(value))) : handler?.(value)
const event = fields => ({ preventDefault() {}, stopPropagation() {}, ...fields })
const focus = () => ({ isConnected: true, focus() { document.activeElement = this } })
const click = async node => { assert.ok(node, 'Expected an actual rendered action'); assert.equal(disabled(node), false)
  const target = focus(); await invoke(node.props?.onClick, event({ target, currentTarget: target })); await settle() }
const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} })
const classList = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
const page = (results, offset = 0, limit = 30, has_next = false) => ({ results, limit, offset, has_next })
const group = (id, name, available = true) => ({ id, name, revision: 7, is_system: false,
  is_creator: false, allowed_actions: ['request_leave'], qa_available: available, member_count: 1, file_count: available ? 1 : 0 })
let serial = 0
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `source-review-${serial++}`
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
async function fixture(t) {
  const saved = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)])
  const owned = [], calls = [], values = new Map(), streams = []
  const storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=source-review-token', hidden: false, activeElement: null,
    documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classList(), setAttribute() {} },
    body: { style: style(), classList: classList() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'),
    history: { replaceState() {} }, navigator: { userAgent: 'Controlled group source review' },
    matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  const state = {
    identity: { id: 71, username: 'synthetic-source-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false },
    groups: [group(91, 'QA-GROUP'), group(92, 'UNAVAILABLE-GROUP', false)], groupRead: null, run: null,
  }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), parsed = new URL(url, 'http://localhost'), method = options.method || 'GET'
    calls.push({ url, method, options })
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/' || url === '/api/identity/login/') return reply(state.identity)
    if (url === '/api/identity/csrf/') return reply({})
    if (url === '/api/identity/logout/') return reply({}, 204)
    if (url.startsWith('/api/conversation/history/?view=sidebar')) return reply({ results: [], next_cursor: null })
    if (parsed.pathname === '/api/groups/') return state.groupRead
      ? state.groupRead(url, options) : reply(page(state.groups, Number(parsed.searchParams.get('offset') || 0)))
    if (parsed.pathname === '/api/documents/') return reply({ results: [], limit: 30, offset: 0, has_next: false })
    if (url === '/api/conversation/runs/' && method === 'POST') return state.run ? state.run(url, options)
      : reply({ detail: 'controlled CAS refusal' }, 409)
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
  assert.equal(app.state().sidebarLoaded.value, true, 'Original real App sidebar prerequisite')
  selectFixtureModel(app.tree()); await settle()
  const child = () => nodes(app.tree()).find(node => node.type?.__reviewStub === 'ConversationGroupPicker')
  assert.ok(child(), 'Use the accepted actual App group picker')
  const pickerProps = current => ({
    ownerId: current.props['owner-id'] ?? current.props.ownerId,
    contextKey: current.props['context-key'] ?? current.props.contextKey,
    selectedGroup: (current.props['selected-group'] ?? current.props.selectedGroup) ?? null,
    disabled: current.props.disabled,
    onSelect: current.props.onSelect,
    onIdentityExpired: current.props.onIdentityExpired,
  })
  let picker = await mount('./src/features/conversation/ConversationGroupPicker.vue', pickerProps(child()))
  const syncPicker = async () => {
    const current = child()
    if (!current) { picker?.unmount(); picker = null; return }
    const mapped = pickerProps(current)
    if (!picker) { picker = await mount('./src/features/conversation/ConversationGroupPicker.vue', mapped); return }
    for (const key of Object.keys(picker.props)) if (!(key in mapped)) delete picker.props[key]
    Object.assign(picker.props, mapped)
  }
  return { app, picker: () => picker, state, calls, streams, syncPicker, tree: () => [app.tree(), picker?.tree()],
    runs: () => calls.filter(call => call.url === '/api/conversation/runs/') }
}
async function fill(node, value) {
  assert.ok(node, 'Expected actual input'); await invoke(node.props?.['onUpdate:modelValue'], value)
  await invoke(node.props?.onInput, event({ target: { value } })); await settle()
}
async function openPicker(f) { await f.syncPicker(); await click(button(f.tree(), '选择项目组')); await settle() }
async function ask(f, value) {
  await fill(nodes(f.app.tree()).find(node => node.type === 'textarea' && node.props?.id === 'conversation-question'), value)
  await invoke(nodes(f.app.tree()).find(node => node.type === 'form'
    && String(node.props?.class).includes('conversation-composer'))?.props?.onSubmit, event()); await settle()
}

test('actual group picker avoids retired personal pools disables unavailable groups paginates and runs scoped QA', async t => {
  const f = await fixture(t)
  assert.equal(nodes(f.tree()).some(node => node.type?.__reviewStub === 'ConversationProjectPicker'), false)
  assert.equal(button(f.tree(), '新建项目'), undefined)
  await openPicker(f)
  assert.equal(f.calls.some(call => call.url.includes('/api/documents/qa-candidates/')), false)
  assert.equal(f.calls.some(call => call.url.includes('/api/conversation/projects/')), false)
  assert.equal(disabled(containing(f.tree(), 'UNAVAILABLE-GROUP')), true, 'Unavailable QA group cannot be selected')
  assert.equal(f.runs().length, 0)

  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); await settle()
  f.state.groupRead = url => {
    const params = new URL(url, 'http://localhost').searchParams
    assert.ok([...params.keys()].every(key => ['q', 'limit', 'offset'].includes(key)))
    const limit = Number(params.get('limit') || 30), offset = Number(params.get('offset') || 0)
    const rows = offset === 0
      ? Array.from({ length: limit }, (_, i) => group(1 + i, i === 0 ? 'PIPE <img src=x onerror=secret()>' : `GROUP-${1 + i}`, true))
      : [group(91, 'QA-GROUP', true)]
    return reply(page(rows, offset, limit, offset === 0))
  }
  await openPicker(f)
  assert.match(text(f.tree()), /PIPE <img src=x onerror=secret\(\)>/)
  assert.equal(nodes(f.tree()).some(node => node.type === 'img' && node.props?.src === 'x'), false)
  await click(button(f.tree(), '更多项目组'))
  await click(containing(f.tree(), 'QA-GROUP'))
  assert.equal(f.app.state().selectedGroup.value?.id, 91)
  assert.equal(f.runs().length, 0)

  await ask(f, 'group refusal preserves draft')
  assert.deepEqual(JSON.parse(f.runs()[0].options.body), {
    question: 'group refusal preserves draft',
    model_choice: fixtureModelChoice,
    scope_selection: { version: 'conversation-selection/v1', conversation_revision: null,
      project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'group', group_id: 91 } },
  })
  assert.equal(f.app.state().query.value, 'group refusal preserves draft', 'Run409 preserves question and selected group')
  assert.equal(f.app.state().selectedGroup.value?.id, 91)

  f.state.run = () => reply({ id: 701, conversation_id: 501, status: 'queued', scope_mode: 'auto', knowledge_base_id: null })
  await ask(f, 'group scoped question')
  assert.deepEqual(JSON.parse(f.runs()[1].options.body), {
    question: 'group scoped question',
    model_choice: fixtureModelChoice,
    scope_selection: { version: 'conversation-selection/v1', conversation_revision: null,
      project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'group', group_id: 91 } },
  })
  assert.equal(f.streams.length, 1)
  await invoke(f.streams[0].listeners.get('complete'), { lastEventId: '1', data: JSON.stringify({ answer: 'REAL-SCOPED-COMPLETE', citations: [] }) })
  await settle(); assert.equal(f.app.state().answer.value, 'REAL-SCOPED-COMPLETE')
  assert.equal(f.app.state().runStatus.value, 'completed')
  for (const read of f.calls.filter(call => /\/api\/groups\//.test(call.url))) {
    assert.equal(read.method, 'GET'); assert.equal(read.options.credentials, 'same-origin')
    assert.equal(read.options.cache, 'no-store'); assert.equal(read.options.body, undefined)
  }
})

test('actual group source choices fail closed on invalid projections and never silently fall back to all', async t => {
  const f = await fixture(t)
  f.state.groupRead = () => reply({ detail: 'UNTRUSTED_GROUP_SECRET' }, 403)
  await openPicker(f)
  assert.doesNotMatch(text(f.tree()), /UNTRUSTED_GROUP_SECRET/)
  assert.ok(nodes(f.tree()).some(node => node.props?.role === 'alert'))
  assert.equal(f.app.state().selectedGroup.value, null)

  for (const badPayload of [
    page([{ ...group(91, 'INVALID-GROUP'), qa_available: 'true' }]),
    page([group(95, 'DESC-A'), group(94, 'DESC-B')]),
    page([group(91, 'WRONG-OFFSET')], 10, 30, false),
  ]) {
    document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); await settle()
    f.state.groupRead = () => reply(badPayload)
    await openPicker(f)
    assert.ok(nodes(f.tree()).some(node => node.props?.role === 'alert'), 'Malformed group directory must fail closed')
    assert.equal(containing(f.tree(), 'INVALID-GROUP'), undefined)
    assert.equal(containing(f.tree(), 'DESC-A'), undefined)
    assert.equal(containing(f.tree(), 'WRONG-OFFSET'), undefined)
  }

  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); await settle()
  f.state.groupRead = null
  await openPicker(f)
  await click(containing(f.tree(), 'QA-GROUP')); await f.syncPicker(); await settle()
  assert.equal(f.app.state().selectedGroup.value?.id, 91)

  for (const status of [403, 409]) {
    f.state.run = () => reply({ detail: 'UNTRUSTED_RUN_SECRET' }, status)
    await ask(f, 'keep scoped question on error')
    assert.equal(f.app.state().query.value, 'keep scoped question on error')
    assert.equal(f.app.state().selectedGroup.value?.id, 91, 'Refused run must keep selected group rather than falling back to all')
    assert.doesNotMatch(text(f.tree()), /UNTRUSTED_RUN_SECRET/)
  }

  await click(button(f.tree(), '不限定项目组')); await f.syncPicker(); await settle()
  assert.equal(f.app.state().selectedGroup.value, null)
})

test('actual group picker close context change and logout discard late directory replies', async t => {
  const f = await fixture(t)
  const closedGate = deferred(); f.state.groupRead = () => closedGate.promise
  const opening = openPicker(f); await settle()
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); await settle()
  closedGate.resolve(reply(page([group(999, 'LATE-CLOSED-GROUP')]))); await opening; await settle()
  assert.doesNotMatch(text(f.tree()), /LATE-CLOSED-GROUP/)

  const contextGate = deferred(); f.state.groupRead = () => contextGate.promise
  const openingContext = openPicker(f); await settle()
  await click(button(f.app.tree(), '文件')); await f.syncPicker(); await settle()
  contextGate.resolve(reply({}, 401)); await openingContext; await settle()
  assert.equal(f.app.state().isAuthenticated.value, true, 'Section switch must discard late 401 from closed group picker')

  await click(button(f.app.tree(), '新聊天')); await f.syncPicker(); await settle()
  const logoutGate = deferred(); f.state.groupRead = () => logoutGate.promise
  const openingLogout = openPicker(f); await settle()
  await click(button(f.app.tree(), '我的：synthetic-source-owner')); await click(button(f.app.tree(), '退出登录')); await f.syncPicker(); await settle()
  logoutGate.resolve(reply(page([group(91, 'LATE-OWNER-GROUP')]))); await openingLogout; await settle()
  assert.equal(f.app.state().isAuthenticated.value, false)
  assert.doesNotMatch(text(f.tree()), /LATE-OWNER-GROUP/)
  assert.equal(f.calls.filter(call => call.method !== 'GET' && call.url !== '/api/identity/logout/').length, 0)
  assert.equal(f.runs().length, 0)
})
