import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { vnodeNodes, vnodeText } from './tests/app-fixture.mjs'

const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate) }
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
const reply = (data = {}, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const nodes = vnodeNodes
const text = vnodeText
const timestamp = '2026-10-23T00:00:00Z'
const row = id => ({ id, title: `OWNER-CONVERSATION-${id}`, created_at: timestamp,
  last_activity_at: timestamp, latest_run: { id: 700, status: 'completed' } })
const project = id => ({ id, name: `OWNER-PROJECT-${id}`, revision: 7,
  scope_definition: { version: 1, mode: 'all' }, scope_status: 'available', created_at: timestamp, updated_at: timestamp })
const disabled = node => node?.props?.disabled === true || node?.props?.disabled === ''
const label = node => `${node?.props?.['aria-label'] || ''} ${text(node)}`.trim()
const invoke = (handler, event) => Array.isArray(handler) ? Promise.all(handler.map(fn => fn(event))) : handler?.(event)
const event = fields => ({ preventDefault() {}, stopPropagation() {}, ...fields })
async function click(node) {
  assert.ok(node, 'Expected an actual rendered project action'); assert.equal(disabled(node), false)
  const target = { isConnected: true, focus() { document.activeElement = this } }
  await invoke(node.props?.onClick, event({ target, currentTarget: target })); await settle()
}
let serial = 0
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `project-sidebar-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8')), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true }).content : descriptor.script.content
  source = source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`)
    .replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '')
    .replace(/from (['"])([^'"]+)\1/g, (whole, quote, specifier) => `from '${specifier.startsWith('.')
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
async function fixture(t, initial = {}) {
  const keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage']
  const saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]), owned = [], calls = [], streams = []
  const values = new Map(), storage = { getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} })
  const classList = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=project-sidebar-review', hidden: false, activeElement: null,
    documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classList(), setAttribute() {} },
    body: { style: style(), classList: classList() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'), history: { replaceState() {} },
    navigator: { userAgent: 'Controlled project sidebar review' }, matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  const state = { identity: { id: 71, username: 'synthetic-tree-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false },
    directory: null, children: null, history: null, ...initial }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), parsed = new URL(url, 'http://localhost'), method = options.method || 'GET'
    calls.push({ url, method, options })
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/') return reply(state.identity)
    if (url === '/api/identity/csrf/') return reply({})
    if (url === '/api/identity/logout/') return reply({}, 204)
    if (url.startsWith('/api/conversation/history/?view=sidebar')) return reply({ results: [row(501)], next_cursor: null })
    if (parsed.pathname === '/api/conversation/projects/' && method === 'GET') return state.directory
      ? state.directory(url, options) : reply({ results: [project(21)], next_before: null })
    if (/^\/api\/conversation\/projects\/\d+\/conversations\/$/.test(parsed.pathname)) return state.children
      ? state.children(url, options) : reply({ results: [row(501)], next_cursor: null })
    if (/^\/api\/conversation\/projects\/\d+\/$/.test(parsed.pathname)) return reply(project(Number(parsed.pathname.split('/')[4])))
    if (/^\/api\/conversation\/history\/\d+\/scope\/$/.test(parsed.pathname)) return reply({ version: 'conversation-scope/v1',
      conversation_id: Number(parsed.pathname.split('/')[4]), conversation_revision: 13,
      project_id: 21, project_revision: 7, scope_definition: { version: 1, mode: 'all' } })
    if (/^\/api\/conversation\/history\/\d+\/$/.test(parsed.pathname)) return state.history ? state.history(url, options)
      : reply({ id: Number(parsed.pathname.split('/')[4]), results: [{ id: 700, status: 'completed', answer_visible: true,
        question: 'Prior delivered question', answer: 'Prior delivered answer', citations: [] }], next_before: null })
    throw new Error(`Unexpected controlled request: ${method} ${url}`)
  }
  globalThis.EventSource = class { constructor(url) { this.url = url; streams.push(this) } close() {} addEventListener() {} }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  async function mount(relative, props = {}) {
    const d = await definition(relative), reactiveProps = Vue.reactive(props), treeRef = Vue.shallowRef()
    let state
    const component = { ...d.component, setup(p, context) {
      const instance = Vue.getCurrentInstance(); state = d.component.setup(p, context)
      return () => { treeRef.value = typeof state === 'function' ? state(instance.proxy, []) : d.render(Vue.proxyRefs(state), []); return null }
    } }
    const host = renderer.createApp({ setup: () => () => Vue.h(component, reactiveProps) }); host.mount({})
    let alive = true; const unmount = () => { if (alive) { alive = false; host.unmount(); treeRef.value = null } }; owned.push(unmount)
    await settle()
    return { tree: () => treeRef.value, treeRef, state: () => state, props: reactiveProps, unmount }
  }
  t.after(async () => { for (const dispose of owned.reverse()) dispose(); await settle()
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const app = await mount('./src/App.vue')
  assert.equal(app.state().isAuthenticated.value, true, 'Original App identity prerequisite')
  assert.equal(app.state().sidebarLoaded.value, true, 'Original recent index prerequisite')
  assert.match(text(app.tree()), /OWNER-CONVERSATION-501/, 'Existing recent row actually rendered')
  assert.equal(calls.filter(call => call.method !== 'GET').length, 0)
  assert.equal(streams.length, 0)
  const child = () => nodes(app.tree()).find(node => node.type?.__reviewStub === 'ConversationProjectSidebar')
  assert.ok(child(), 'Actual authenticated App sidebar has recent history but no personal project tree to browse project conversations')
  const sidebar = await mount('./src/features/conversation/ConversationProjectSidebar.vue', { ...child().props })
  owned.push(Vue.watch(app.treeRef, () => { const current = child()
    if (!current) { sidebar.unmount(); return }
    for (const key of Object.keys(sidebar.props)) if (!(key in (current.props || {}))) delete sidebar.props[key]
    Object.assign(sidebar.props, current.props)
  }, { flush: 'sync' }))
  return { app, sidebar, state, calls, streams, tree: () => [app.tree(), sidebar.tree()] }
}

const buttons = tree => nodes(tree).filter(node => node.type === 'button')
const expand = (f, id) => buttons(f.sidebar.tree()).find(node => node.props?.['aria-expanded'] !== undefined
  && label(node).includes(`OWNER-PROJECT-${id}`))
const action = (f, pattern) => buttons(f.sidebar.tree()).find(node => pattern.test(label(node)))
const child = (f, id) => buttons(f.sidebar.tree()).find(node => label(node).includes(`OWNER-CONVERSATION-${id}`))
async function changeContext(f) { f.app.state().projectSidebarContext.value += 1; await settle() }
const directories = f => f.calls.filter(call => new URL(call.url, 'http://localhost').pathname === '/api/conversation/projects/')
const children = f => f.calls.filter(call => /\/projects\/\d+\/conversations\//.test(call.url))
function readOnly(f) {
  assert.equal(f.calls.filter(call => call.method !== 'GET').length, 0, 'Project browsing never mutates or starts a run')
  assert.equal(f.streams.length, 0, 'Project browsing never opens a generation stream')
  for (const call of [...directories(f), ...children(f)]) {
    assert.equal(call.options.credentials, 'same-origin'); assert.equal(call.options.cache, 'no-store')
    assert.equal(call.options.body, undefined)
  }
}

test('actual auto App retains project and recent browsing without retired search or refresh controls', async t => {
  const opaque = 'opaque+/=cursor:project60', first = Array.from({ length: 20 }, (_, i) => project(60 - i))
  first[0].name += ' <img src=x onerror=secret()>'
  const f = await fixture(t, { directory: url => {
    const query = new URL(url, 'http://localhost').searchParams
    assert.ok([...query.keys()].every(key => key === 'before'))
    return reply(query.has('before') ? { results: [{ ...project(21), scope_status: 'unavailable' }], next_before: null }
      : { results: first, next_before: 41 })
  }, children: url => {
    const parsed = new URL(url, 'http://localhost'), id = Number(parsed.pathname.split('/')[4])
    assert.ok([...parsed.searchParams.keys()].every(key => key === 'cursor'))
    if (id === 60) return reply(parsed.searchParams.has('cursor')
      ? { results: [row(502)], next_cursor: null } : { results: [row(501)], next_cursor: opaque })
    return reply({ results: [row(id === 59 ? 601 : 701)], next_cursor: null })
  } })
  assert.match(text(f.sidebar.tree()), /OWNER-PROJECT-60/)
  assert.match(text(f.sidebar.tree()), /<img src=x onerror=secret\(\)>/)
  assert.equal(nodes(f.sidebar.tree()).some(node => node.type === 'img' && node.props?.src === 'x'), false)
  assert.equal(nodes(f.sidebar.tree()).some(node => node.type === 'input' && node.props?.type === 'search'), false)
  assert.equal(buttons(f.tree()).some(node => /刷新.*项目|刷新.*最近|刷新.*对话/.test(label(node))), false)
  await click(expand(f, 60)); assert.ok(child(f, 501))
  assert.match(text(f.app.tree()), /OWNER-CONVERSATION-501/, 'Project children never remove the same row from recent')
  await click(action(f, /更多.*对话|加载.*对话/))
  assert.equal(new URL(children(f).at(-1).url, 'http://localhost').searchParams.get('cursor'), opaque)
  assert.ok(child(f, 502)); await click(expand(f, 59)); assert.ok(child(f, 601))
  assert.equal(new URL(children(f).at(-1).url, 'http://localhost').searchParams.has('cursor'), false,
    'A second project never inherits another project cursor')
  await click(action(f, /^更多项目$/))
  assert.equal(new URL(directories(f).at(-1).url, 'http://localhost').searchParams.get('before'), '41')
  assert.ok(expand(f, 21)); assert.equal(disabled(expand(f, 21)), false, 'QA unavailability is not a browsing denial')
  await click(expand(f, 21)); assert.ok(child(f, 701))
  await click(child(f, 501)); await settle()
  assert.equal(f.app.state().conversationId.value, 501)
  assert.ok(f.calls.some(call => call.url === '/api/conversation/history/501/'))
  assert.ok(f.calls.some(call => call.url === '/api/conversation/history/501/scope/'))
  assert.equal(f.app.state().conversationScope.value.conversation_revision, 13)
  assert.match(text(f.app.tree()), /Prior delivered answer/)
  assert.equal(child(f, 501)?.props?.['aria-current'], 'page')
  assert.match(text(f.app.tree()), /OWNER-CONVERSATION-501/)
  readOnly(f)
})

test('actual project sidebar refuses invalid reads preserves empty and busy behavior without generation', async t => {
  const f = await fixture(t)
  const reloadChildren = async handler => { f.state.children = handler
    await changeContext(f); await click(expand(f, 21)) }
  await reloadChildren(() => reply({ results: [], next_cursor: null }))
  assert.ok(!child(f, 501)); assert.match(text(f.sidebar.tree()), /暂无对话/)
  assert.doesNotMatch(text(f.sidebar.tree()), /读取失败|加载失败/)
  await reloadChildren(() => reply({ detail: 'UNTRUSTED-CHILD-SECRET' }, 403))
  assert.ok(nodes(f.sidebar.tree()).some(node => node.props?.role === 'alert'))
  assert.doesNotMatch(text(f.sidebar.tree()), /UNTRUSTED-CHILD-SECRET/)
  await reloadChildren(() => reply({ results: [{ ...row(501), id: 0, title: 'INVALID-CHILD' }], next_cursor: null }))
  assert.doesNotMatch(text(f.sidebar.tree()), /INVALID-CHILD/)
  assert.ok(nodes(f.sidebar.tree()).some(node => node.props?.role === 'alert'))
  await reloadChildren(() => reply({ results: [row(501)], next_cursor: 501 }))
  assert.ok(!child(f, 501), 'A numeric cursor is not an opaque server cursor')
  await reloadChildren(null); assert.ok(child(f, 501))
  f.app.state().historyLoading.value = true; await settle()
  assert.equal(disabled(child(f, 501)), true)
  const historyBefore = f.calls.filter(call => /\/history\/\d+\/$/.test(call.url)).length
  await invoke(child(f, 501).props?.onClick, event()); await settle()
  assert.equal(f.calls.filter(call => /\/history\/\d+\/$/.test(call.url)).length, historyBefore)
  f.app.state().historyLoading.value = false; await settle()
  f.state.directory = () => reply({ results: [{ ...project(21), revision: 0, name: 'INVALID-PROJECT' }], next_before: null })
  await changeContext(f); assert.doesNotMatch(text(f.sidebar.tree()), /INVALID-PROJECT/)
  assert.ok(nodes(f.sidebar.tree()).some(node => node.props?.role === 'alert'))
  f.state.directory = () => reply({ detail: 'UNTRUSTED-DIRECTORY-SECRET' }, 403)
  await changeContext(f); assert.doesNotMatch(text(f.sidebar.tree()), /UNTRUSTED-DIRECTORY-SECRET/)
  f.state.directory = () => reply({ results: [], next_before: null })
  await changeContext(f); assert.ok(!expand(f, 21)); readOnly(f)
  f.state.directory = () => reply({}, 401)
  await changeContext(f); assert.equal(f.app.state().isAuthenticated.value, false)
})

test('actual project sidebar collapse context owner and unmount discard late reads and duplicate requests', async t => {
  const f = await fixture(t), lateChild = deferred()
  f.state.children = () => lateChild.promise
  const opening = click(expand(f, 21)); await settle(); assert.equal(children(f).length, 1)
  await click(expand(f, 21)); lateChild.resolve(reply({}, 401)); await opening; await settle()
  assert.equal(f.app.state().isAuthenticated.value, true, 'Collapsed obsolete401 cannot expire current identity')
  assert.ok(!child(f, 501)); f.state.children = () => reply({ results: [row(501)], next_cursor: 'next:opaque+/=' })
  await click(expand(f, 21)); assert.equal(children(f).length, 2); assert.ok(child(f, 501))
  const lateMore = deferred(); f.state.children = () => lateMore.promise
  const paging = click(action(f, /更多.*对话|加载.*对话/)); await settle()
  const childCount = children(f).length, more = action(f, /更多.*对话|加载.*对话/)
  assert.equal(disabled(more), true)
  await invoke(more.props?.onClick, event()); await settle()
  assert.equal(children(f).length, childCount, 'Repeated pending more does not issue a duplicate request')
  lateMore.resolve(reply({ results: [row(502)], next_cursor: null })); await paging; await settle()
  const lateContext = deferred(); f.state.directory = () => lateContext.promise
  await changeContext(f)
  f.state.directory = () => reply({ results: [project(21)], next_before: null })
  await changeContext(f)
  lateContext.resolve(reply({}, 401)); await settle()
  assert.equal(f.app.state().isAuthenticated.value, true, 'Context changes invalidate the prior pending401')
  const lateOwner = deferred(); f.state.directory = () => lateOwner.promise
  await changeContext(f)
  f.state.directory = () => reply({ results: [project(21)], next_before: null })
  f.app.state().authenticatedUserId.value = 72; await settle()
  lateOwner.resolve(reply({}, 401)); await settle()
  assert.equal(f.app.state().isAuthenticated.value, true)
  const lateUnmount = deferred(); f.state.directory = () => lateUnmount.promise
  await changeContext(f)
  f.sidebar.unmount(); lateUnmount.resolve(reply({}, 401)); await settle()
  assert.equal(f.app.state().isAuthenticated.value, true)
  readOnly(f)
})
