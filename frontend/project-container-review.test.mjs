import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { vnodeNodes, vnodeText, selectFixtureModel } from './tests/app-fixture.mjs'

const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate) }
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
const nodes = vnodeNodes
const text = vnodeText
const reply = (data = {}, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const timestamp = '2026-10-23T00:00:00Z'
const project = { id: 21, name: 'REAL-CONTAINER-PROJECT', revision: 7,
  scope_definition: { version: 1, mode: 'files', document_ids: [301] }, scope_status: 'available',
  created_at: timestamp, updated_at: timestamp }
const filesScope = { version: 1, mode: 'files', document_ids: [301] }
const event = fields => ({ preventDefault() {}, stopPropagation() {}, ...fields })
const disabled = node => node?.props?.disabled === true || node?.props?.disabled === ''
const label = node => String(node?.props?.['aria-label'] || text(node)).trim()
const invoke = (handler, value) => Array.isArray(handler) ? Promise.all(handler.map(fn => fn(value))) : handler?.(value)
const focus = () => ({ isConnected: true, focus() { document.activeElement = this } })
async function click(node) {
  assert.ok(node, 'Expected actual rendered container action'); assert.equal(disabled(node), false)
  const target = focus(); await invoke(node.props?.onClick, event({ target, currentTarget: target })); await settle()
}
async function fill(node, value) {
  assert.ok(node, 'Expected actual rename input'); await invoke(node.props?.['onUpdate:modelValue'], value)
  await invoke(node.props?.onInput, event({ target: { value } })); await settle()
}
const inputValue = node => node?.props?.value ?? node?.dirs?.find(binding => binding.dir === Vue.vModelText)?.value
function bindRef(view, node, target) {
  for (const binding of Array.isArray(node.ref) ? node.ref : node.ref ? [node.ref] : []) {
    if (Vue.isRef(binding.r)) binding.r.value = target
    else if (typeof binding.r === 'string' && Vue.isRef(view.state()?.[binding.r])) view.state()[binding.r].value = target
    else if (typeof binding.r === 'function') binding.r(target, {})
  }
}
let serial = 0
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `container-review-${serial++}`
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
async function fixture(t) {
  const keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage']
  const saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]), owned = [], calls = [], streams = []
  const values = new Map(), storage = { getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} })
  const classList = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=container-review', hidden: false, activeElement: null,
    documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classList(), setAttribute() {} },
    body: { style: style(), classList: classList() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'), history: { replaceState() {} },
    navigator: { userAgent: 'Controlled container action review' }, matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  const state = { identity: { id: 71, username: 'synthetic-container-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false },
    project: { ...project, scope_definition: filesScope }, deleted: false, read: null, patch: null, remove: null, scope: null, csrf: null }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), method = options.method || 'GET', parsed = new URL(url, 'http://localhost'); calls.push({ url, method, options })
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/') return reply(state.identity)
    if (url.startsWith('/api/conversation/history/?view=sidebar')) return reply({ results: [{ id: 501, title: 'PRESERVED-CONVERSATION',
      created_at: timestamp, last_activity_at: timestamp, latest_run: { id: 700, status: 'completed' } }], next_cursor: null })
    if (parsed.pathname === '/api/conversation/projects/' && method === 'GET') return reply({ results: state.deleted ? [] : [state.project], next_before: null })
    if (url === '/api/conversation/projects/21/conversations/') return reply({ results: [{ id: 501, title: 'PRESERVED-CONVERSATION',
      created_at: timestamp, last_activity_at: timestamp, latest_run: { id: 700, status: 'completed' } }], next_cursor: null })
    if (url === '/api/conversation/projects/21/' && method === 'GET') return state.read ? state.read(url, options) : reply(state.project)
    if (url === '/api/conversation/projects/21/' && method === 'PATCH') {
      if (state.patch) return state.patch(url, options)
      const body = JSON.parse(options.body); state.project = { ...state.project, name: body.name, revision: body.revision + 1 }
      return reply(state.project)
    }
    if (url === '/api/conversation/projects/21/' && method === 'DELETE') {
      if (state.remove) return state.remove(url, options)
      state.deleted = true; return reply({ id: 21, deleted: true, conversations_retained: true })
    }
    if (url === '/api/conversation/history/501/') return reply({ id: 501, results: [{ id: 700, status: 'completed', answer_visible: true,
      question: 'Retained historical question', answer: 'Retained delivered answer', citations: [] }], next_before: null })
    if (url === '/api/conversation/history/501/scope/') return state.scope ? state.scope(url, options) : reply({ version: 'conversation-scope/v1',
      conversation_id: 501, conversation_revision: state.deleted ? 22 : 13, project_id: state.deleted ? null : 21,
      project_revision: state.deleted ? null : state.project.revision, scope_definition: filesScope })
    if (url === '/api/conversation/runs/' && method === 'POST') return reply({ detail: 'Controlled subsequent CAS refusal' }, 409)
    if (url === '/api/identity/csrf/') return state.csrf ? state.csrf(url, options) : reply({})
    if (url === '/api/identity/logout/') return reply({}, 204)
    throw new Error(`Unexpected controlled request: ${method} ${url}`)
  }
  globalThis.EventSource = class { constructor(url) { this.url = url; streams.push(this) } addEventListener() {} close() { this.closed = true } }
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
  assert.equal(app.state().isAuthenticated.value, true, 'Original actual App identity prerequisite')
  assert.equal(app.state().sidebarLoaded.value, true, 'Original actual recent index prerequisite')
  selectFixtureModel(app.tree()); await settle()
  assert.match(text(app.tree()), /PRESERVED-CONVERSATION/)
  const child = () => nodes(app.tree()).find(node => node.type?.__reviewStub === 'ConversationProjectSidebar')
  assert.ok(child(), 'Accepted original project tree must exist before testing its actions')
  const sidebar = await mount('./src/features/conversation/ConversationProjectSidebar.vue', { ...child().props })
  owned.push(Vue.watch(app.treeRef, () => { const current = child()
    if (!current) { sidebar.unmount(); return }
    Object.assign(sidebar.props, current.props)
  }, { flush: 'sync' }))
  assert.match(text(sidebar.tree()), /REAL-CONTAINER-PROJECT/, 'Actual directory result must be rendered before missing-action RED')
  return { app, sidebar, calls, streams, state, tree: () => [app.tree(), sidebar.tree()] }
}

const buttons = tree => nodes(tree).filter(node => node.type === 'button')
const actionButton = (f, kind) => buttons(f.sidebar.tree()).find(node => label(node) === (kind === 'rename' ? '重命名项目' : '删除项目'))
function nativeDialog(f) {
  const node = nodes(f.sidebar.tree()).find(node => node.type === 'dialog')
  assert.ok(node, 'Actual native project action dialog must be rendered')
  const target = Object.assign(focus(), { open: true, showModal() { this.open = true }, close() { this.open = false },
    contains: value => value === target, getBoundingClientRect: () => ({ left: 10, top: 10, right: 110, bottom: 110 }) })
  bindRef(f.sidebar, node, target)
  return { node, target }
}
const renameInput = f => nodes(nativeDialog(f).node).find(node => node.type === 'input')
const submitAction = f => invoke(nodes(nativeDialog(f).node).find(node => node.type === 'form')?.props?.onSubmit, event())
const actionWrites = f => f.calls.filter(call => ['PATCH', 'DELETE'].includes(call.method))
async function dismiss(f, outside = false) {
  const { node, target } = nativeDialog(f)
  const value = event({ currentTarget: target, target, clientX: 0, clientY: 0, button: 0, isPrimary: true })
  if (outside) { await invoke(node.props?.onPointerdown, value); await invoke(node.props?.onClick, value) }
  else await invoke(node.props?.onCancel, value)
  await settle()
}
async function reread(f) { await click(buttons(nativeDialog(f).node).find(node => /重新读取/.test(label(node)))) }
async function openHistory(f) {
  await click(buttons(f.sidebar.tree()).find(node => node.props?.['aria-expanded'] !== undefined))
  await click(buttons(f.sidebar.tree()).find(node => label(node) === 'PRESERVED-CONVERSATION')); await settle()
  assert.equal(f.app.state().conversationId.value, 501)
  assert.match(text(f.app.tree()), /Retained delivered answer/)
}
async function ask(f, question) {
  await fill(nodes(f.app.tree()).find(node => node.type === 'textarea' && node.props?.id === 'conversation-question'), question)
  await invoke(nodes(f.app.tree()).find(node => node.type === 'form'
    && String(node.props?.class).includes('conversation-composer'))?.props?.onSubmit, event()); await settle()
}
function onlyProjectWrites(f) {
  for (const call of actionWrites(f)) {
    assert.equal(call.url, '/api/conversation/projects/21/')
    assert.equal(call.options.credentials, 'same-origin')
    assert.equal(call.options.headers['X-CSRFToken'], 'container-review')
    assert.equal(call.options.headers['Content-Type'], 'application/json')
  }
  assert.equal(f.calls.some(call => call.method === 'DELETE' && call.url !== '/api/conversation/projects/21/'), false)
}

test('actual project container rename and deletion use fresh revisions and preserve original scoped history', async t => {
  const f = await fixture(t)
  assert.equal(f.calls.filter(call => call.method !== 'GET').length, 0)
  assert.equal(f.streams.length, 0)
  const actions = nodes(f.sidebar.tree()).filter(node => node.type === 'button')
    .filter(node => /重命名|改名|删除项目|项目操作/.test(`${node.props?.['aria-label'] || ''} ${text(node)}`))
  assert.ok(actions.length, 'Real App project row has no rename/delete-container action; only read-only expansion is reachable')
  await openHistory(f)
  f.state.project = { ...f.state.project, revision: 11, scope_status: 'unavailable' }
  const readsBefore = f.calls.filter(call => call.url === '/api/conversation/projects/21/' && call.method === 'GET').length
  await click(actionButton(f, 'rename'))
  assert.equal(f.calls.filter(call => call.url === '/api/conversation/projects/21/' && call.method === 'GET').length, readsBefore + 1)
  assert.equal(inputValue(renameInput(f)), 'REAL-CONTAINER-PROJECT')
  await fill(renameInput(f), '  RENAMED <img src=x onerror=secret()>  ')
  await submitAction(f); await settle()
  assert.deepEqual(JSON.parse(actionWrites(f)[0].options.body), { revision: 11, name: 'RENAMED <img src=x onerror=secret()>' })
  assert.equal(actionWrites(f)[0].method, 'PATCH')
  assert.equal(nodes(f.sidebar.tree()).some(node => node.type === 'dialog'), false)
  assert.match(text(f.sidebar.tree()), /RENAMED <img src=x onerror=secret\(\)>/)
  assert.equal(nodes(f.tree()).some(node => node.type === 'img' && node.props?.src === 'x'), false)
  assert.equal(f.app.state().conversationId.value, 501)
  assert.match(text(f.app.tree()), /Retained delivered answer/)
  f.state.project = { ...f.state.project, revision: 13 }
  f.app.state().running.value = true; f.app.state().runId.value = 999; f.app.state().runStatus.value = 'running'
  await settle(); await click(actionButton(f, 'delete'))
  const confirmation = text(nativeDialog(f).node)
  assert.match(confirmation, /会话.*保留/); assert.match(confirmation, /最近/); assert.match(confirmation, /资料范围.*不变|范围.*保留/)
  assert.equal(actionWrites(f).length, 1, 'Opening confirmation never sends DELETE')
  await submitAction(f); await settle()
  assert.equal(actionWrites(f)[1].method, 'DELETE')
  assert.deepEqual(JSON.parse(actionWrites(f)[1].options.body), { revision: 13 })
  assert.equal(f.app.state().running.value, true, 'Container mutation preserves controlled original run state')
  assert.equal(f.app.state().runId.value, 999); assert.equal(f.app.state().runStatus.value, 'running')
  assert.equal(f.streams.length, 0, 'Container changes never create or reload a stream')
  assert.equal(f.app.state().conversationId.value, 501)
  assert.match(text(f.app.tree()), /Retained delivered answer|PRESERVED-CONVERSATION/)
  assert.equal(nodes(f.sidebar.tree()).some(node => node.props?.title === f.state.project.name), false)
  assert.deepEqual(f.app.state().conversationScope.value.scope_definition, filesScope)
  assert.equal(f.app.state().conversationScope.value.project_id, null)
  f.app.state().running.value = false; f.app.state().runStatus.value = 'completed'; await settle()
  const scopeReads = f.calls.filter(call => call.url === '/api/conversation/history/501/scope/').length
  await ask(f, 'Question after deleting only the project container')
  assert.equal(f.calls.filter(call => call.url === '/api/conversation/history/501/scope/').length, scopeReads + 1)
  const run = f.calls.filter(call => call.url === '/api/conversation/runs/')
  assert.equal(run.length, 1)
  assert.deepEqual(JSON.parse(run[0].options.body).scope_selection, { version: 'conversation-selection/v1',
    conversation_revision: 22, project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'all' } })
  assert.deepEqual(f.app.state().conversationScope.value.scope_definition, filesScope,
    'Original independent files scope remains enforced rather than being replaced by all')
  onlyProjectWrites(f)
})

test('actual project container actions reject CAS uncertain success and failed scope reads without widening', async t => {
  const f = await fixture(t)
  await click(actionButton(f, 'rename')); await fill(renameInput(f), 'KEEP-CONFLICT-DRAFT')
  f.state.patch = () => reply({ detail: 'UNTRUSTED-CONFLICT' }, 409)
  await submitAction(f); await settle()
  assert.equal(actionWrites(f).length, 1); assert.equal(inputValue(renameInput(f)), 'KEEP-CONFLICT-DRAFT')
  assert.doesNotMatch(text(f.tree()), /UNTRUSTED-CONFLICT/)
  await submitAction(f); await settle(); assert.equal(actionWrites(f).length, 1, 'Conflict requires a new read and explicit submit')
  await reread(f); assert.equal(inputValue(renameInput(f)), 'KEEP-CONFLICT-DRAFT')
  f.state.patch = () => reply({ ...f.state.project, name: 'KEEP-CONFLICT-DRAFT', revision: 8,
    scope_definition: { version: 1, mode: 'all' } })
  await submitAction(f); await settle(); assert.equal(actionWrites(f).length, 2)
  assert.ok(nativeDialog(f).node); assert.equal(inputValue(renameInput(f)), 'KEEP-CONFLICT-DRAFT')
  assert.match(text(f.sidebar.tree()), /REAL-CONTAINER-PROJECT/)
  await dismiss(f); await click(actionButton(f, 'delete'))
  f.state.remove = () => reply({ id: 21, deleted: true, conversations_retained: 'true' })
  await submitAction(f); await settle()
  assert.ok(nativeDialog(f).node); assert.match(text(f.sidebar.tree()), /REAL-CONTAINER-PROJECT/)
  assert.equal(f.app.state().isAuthenticated.value, true)
  await dismiss(f); await openHistory(f)
  f.state.remove = null; await click(actionButton(f, 'delete'))
  f.state.scope = () => reply({ detail: 'UNTRUSTED-SCOPE' }, 403)
  await submitAction(f); await settle()
  const before = f.calls.filter(call => call.url === '/api/conversation/runs/').length
  await ask(f, 'Must remain blocked until original scope is available')
  assert.equal(f.calls.filter(call => call.url === '/api/conversation/runs/').length, before)
  assert.match(text(f.app.tree()), /Retained delivered answer/)
  assert.doesNotMatch(text(f.app.tree()), /UNTRUSTED-SCOPE/)
  assert.equal(f.streams.length, 0); onlyProjectWrites(f)
})

test('actual project container close CSRF owner context and unmount discard late responses and duplicate writes', async t => {
  const f = await fixture(t), lateRead = deferred()
  f.state.read = () => lateRead.promise
  await click(actionButton(f, 'rename')); await dismiss(f)
  lateRead.resolve(reply({}, 401)); await settle()
  assert.equal(f.app.state().isAuthenticated.value, true)
  f.state.read = null; await click(actionButton(f, 'rename')); await fill(renameInput(f), 'CSRF-CLOSED-DRAFT')
  const lateCsrf = deferred(); f.state.csrf = () => lateCsrf.promise
  const csrfSubmit = submitAction(f); await settle(); await dismiss(f, true)
  lateCsrf.resolve(reply({}, 401)); await csrfSubmit; await settle()
  assert.equal(f.app.state().isAuthenticated.value, true, 'Closed action late CSRF401 cannot clear original identity')
  assert.equal(actionWrites(f).length, 0)
  f.state.csrf = null; await click(actionButton(f, 'rename')); await fill(renameInput(f), 'CLOSED-LATE-SUCCESS')
  const latePatch = deferred(); f.state.patch = () => latePatch.promise
  const patchSubmit = submitAction(f); await settle(); await submitAction(f); await settle()
  assert.equal(actionWrites(f).length, 1, 'Pending submit cannot duplicate PATCH')
  await dismiss(f, true)
  latePatch.resolve(reply({ ...f.state.project, name: 'CLOSED-LATE-SUCCESS', revision: 8 }))
  await patchSubmit; await settle()
  assert.doesNotMatch(text(f.sidebar.tree()), /CLOSED-LATE-SUCCESS/)
  assert.equal(nodes(f.sidebar.tree()).some(node => node.type === 'dialog'), false)
  const contextRead = deferred(); f.state.read = () => contextRead.promise
  await click(actionButton(f, 'rename')); f.app.state().projectSidebarContext.value += 1; await settle()
  contextRead.resolve(reply({}, 401)); await settle()
  assert.equal(f.app.state().isAuthenticated.value, true)
  const ownerRead = deferred(); f.state.read = () => ownerRead.promise
  await click(actionButton(f, 'rename')); f.app.state().authenticatedUserId.value = 72; await settle()
  ownerRead.resolve(reply({}, 401)); await settle()
  assert.equal(f.app.state().isAuthenticated.value, true)
  f.state.read = null; await click(actionButton(f, 'rename')); await fill(renameInput(f), 'UNMOUNT-LATE')
  const unmountPatch = deferred(); f.state.patch = () => unmountPatch.promise
  const unmountSubmit = submitAction(f); await settle(); f.sidebar.unmount()
  unmountPatch.resolve(reply({}, 401)); await unmountSubmit; await settle()
  assert.equal(f.app.state().isAuthenticated.value, true)
  assert.equal(actionWrites(f).length, 2, 'Only two explicit PATCH attempts; no retry or undo')
  assert.equal(f.streams.length, 0); onlyProjectWrites(f)
})
