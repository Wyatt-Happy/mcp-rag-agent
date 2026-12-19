import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { vnodeNodes, vnodeText, selectFixtureModel, fixtureModelChoice } from './tests/app-fixture.mjs'

const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate) }
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
const nodes = vnodeNodes
const text = vnodeText
const event = extra => ({ preventDefault() {}, stopPropagation() {}, ...extra })
const invoke = (handler, value) => Array.isArray(handler) ? Promise.all(handler.map(fn => fn(value))) : handler?.(value)
const label = node => String(node?.props?.['aria-label'] || text(node)).trim()
const disabled = node => node?.props?.disabled === true || node?.props?.disabled === ''
const buttons = tree => nodes(tree).filter(node => node.type === 'button')
const reply = (data = {}, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const stamp = '2026-10-23T00:00:00Z'
const files = { version: 1, mode: 'files', document_ids: [301] }
const group = { version: 1, mode: 'group', group_id: 91 }
const project = (id, name, revision, scope = files, status = 'available') => ({ id, name, revision, scope_definition: scope, scope_status: status, created_at: stamp, updated_at: stamp })
const metadata = (revision = 13, id = null, projectRevision = null, scope = files) => ({ version: 'conversation-scope/v1', conversation_id: 501, conversation_revision: revision, project_id: id, project_revision: projectRevision, scope_definition: scope })
async function click(node) { assert.ok(node, 'Actual rendered action is required'); assert.equal(disabled(node), false); await invoke(node.props?.onClick, event()); await settle() }
async function fill(node, value) { assert.ok(node); await invoke(node.props?.['onUpdate:modelValue'], value); await invoke(node.props?.onInput, event({ target: { value } })); await settle() }
let serial = 0
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `m1-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8')), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true }).content : descriptor.script.content
  source = source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`)
    .replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '')
    .replace(/from (['"])([^'"]+)\1/g, (_, quote, specifier) => `from '${specifier.startsWith('.') ? new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, url).href : import.meta.resolve(specifier)}'`)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// ${serial++}`).toString('base64')}`)).default
  let render
  if (!inline) {
    const compiled = compileTemplate({ source: descriptor.template.content, filename: relative, id, compilerOptions: { expressionPlugins: ['typescript'] } })
    assert.deepEqual(compiled.errors, [])
    render = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))).toString('base64')}`)).render
  }
  return { component, render }
}
async function fixture(t) {
  const keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage']
  const saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]), owned = [], calls = [], streams = []
  const values = new Map(), storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} })
  const classList = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=m1-review', hidden: false, activeElement: null, documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classList(), setAttribute() {} }, body: { style: style(), classList: classList() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'), history: { replaceState() {} }, navigator: { userAgent: 'Controlled M1 module review' }, matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  const state = { scope: metadata(), projects: [project(22, 'TARGET-GROUP', 7, group, 'unavailable'), project(21, 'TARGET-FILES', 7)], directory: null, read: null, scopeRead: null, write: null, csrf: null }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), method = options.method || 'GET', parsed = new URL(url, 'http://localhost'); calls.push({ url, method, options })
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/') return reply({ id: 71, username: 'm1-review-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false })
    if (url.startsWith('/api/conversation/history/?view=sidebar')) return reply({ results: [{ id: 501, title: 'M1-EXISTING-CONVERSATION', created_at: stamp, last_activity_at: stamp, latest_run: { id: 700, status: 'completed' } }], next_cursor: null })
    if (url === '/api/conversation/history/501/') return reply({ id: 501, results: [{ id: 700, status: 'completed', answer_visible: true, question: 'Prior delivered question', answer: 'M1-DELIVERED-ANSWER', citations: [] }], next_before: null })
    if (url === '/api/conversation/history/501/scope/') return state.scopeRead ? state.scopeRead(url, options) : reply(state.scope)
    if (parsed.pathname === '/api/conversation/projects/') return state.directory ? state.directory(url, options) : reply({ results: state.projects, next_before: null })
    const target = parsed.pathname.match(/^\/api\/conversation\/projects\/(\d+)\/$/)
    if (target) return state.read ? state.read(Number(target[1]), options) : reply(state.projects.find(row => row.id === Number(target[1])))
    if (url === '/api/conversation/history/501/project/' && method === 'POST') {
      if (state.write) return state.write(url, options)
      const body = JSON.parse(options.body), destination = state.projects.find(row => row.id === body.project_id)
      state.scope = metadata(body.conversation_revision + 1, body.project_id, destination?.revision ?? null, destination?.scope_definition ?? state.scope.scope_definition)
      return reply({ id: 501, conversation_project_id: body.project_id, revision: state.scope.conversation_revision })
    }
    if (url === '/api/identity/csrf/') return state.csrf ? state.csrf(url, options) : reply({})
    if (url === '/api/identity/logout/') return reply({}, 204)
    if (url === '/api/conversation/runs/') return reply({}, 409)
    throw new Error(`Unexpected controlled request: ${method} ${url}`)
  }
  globalThis.EventSource = class { constructor(url) { streams.push(this); this.url = url } addEventListener() {} close() { this.closed = true } }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  async function mount(relative, props = {}) {
    const d = await definition(relative), reactiveProps = Vue.reactive(props), treeRef = Vue.shallowRef(); let state
    const component = { ...d.component, setup(p, context) { const instance = Vue.getCurrentInstance(); state = d.component.setup(p, context); return () => { treeRef.value = typeof state === 'function' ? state(instance.proxy, []) : d.render(Vue.proxyRefs(state), []); return null } } }
    const host = renderer.createApp({ setup: () => () => Vue.h(component, reactiveProps) }); host.mount({})
    let alive = true; const unmount = () => { if (alive) { alive = false; host.unmount(); treeRef.value = null } }; owned.push(unmount); await settle()
    return { tree: () => treeRef.value, treeRef, state: () => state, props: reactiveProps, unmount }
  }
  t.after(async () => { for (const dispose of owned.reverse()) dispose(); await settle(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const app = await mount('./src/App.vue'); assert.equal(app.state().isAuthenticated.value, true); assert.equal(app.state().sidebarLoaded.value, true)
  selectFixtureModel(app.tree()); await settle()
  await click(buttons(app.tree()).find(node => label(node) === 'M1-EXISTING-CONVERSATION'))
  assert.equal(app.state().conversationId.value, 501); assert.match(text(app.tree()), /M1-DELIVERED-ANSWER/)
  assert.equal(nodes(app.tree()).some(node => node.type?.__reviewStub === 'ConversationProjectMove'), false, 'Retired move control must not mount in App')
  assert.equal(nodes(app.tree()).some(node => node.type?.__reviewStub === 'ConversationProjectPicker'), false, 'Retired personal project picker must not mount in App')
  assert.equal(nodes(app.tree()).some(node => node.type?.__reviewStub === 'ConversationGroupPicker'), false, 'Existing history conversation must not render draft group picker')
  const moveProps = () => ({
    ownerId: app.state().authenticatedUserId.value,
    contextKey: app.state().projectSidebarContext.value,
    conversationId: app.state().conversationId.value ?? 0,
    busy: app.state().conversationBusy.value,
    getCsrf: app.state().csrfHeaders,
    onMoved: id => app.state().conversationMoved(id),
    onIdentityExpired: () => app.state().forgetIdentity(),
  })
  const move = await mount('./src/features/conversation/ConversationProjectMove.vue', moveProps())
  owned.push(Vue.watch(app.treeRef, () => {
    if (!app.state().isAuthenticated.value || !app.state().conversationId.value) move.unmount()
    else Object.assign(move.props, moveProps())
  }, { flush: 'sync' }))
  return { app, move, calls, streams, state }
}
const action = (f, name) => buttons(f.move.tree()).find(node => label(node) === name)
const writes = f => f.calls.filter(call => call.url.endsWith('/project/') && call.method === 'POST')
async function open(f) { await click(action(f, '移动对话')); assert.ok(nodes(f.move.tree()).some(node => node.type === 'dialog')) }
async function choose(f, name) { await click(action(f, name)) }
async function dismiss(f, outside = false) {
  const node = nodes(f.move.tree()).find(node => node.type === 'dialog'); assert.ok(node)
  const target = { getBoundingClientRect: () => ({ left: 10, top: 10, right: 100, bottom: 100 }) }
  const e = event({ target, currentTarget: target, button: 0, isPrimary: true, clientX: 0, clientY: 0 })
  if (outside) { await invoke(node.props.onPointerdown, e); await invoke(node.props.onClick, e) } else await invoke(node.props.onCancel, e)
  await settle()
}

test('M1 actual App moves in and out with fresh revisions while preserving delivered history and draft', async t => {
  const f = await fixture(t)
  await fill(nodes(f.app.tree()).find(node => node.type === 'textarea'), 'KEEP-M1-DRAFT')
  await open(f); assert.match(text(f.move.tree()), /TARGET-GROUP.*问答资料暂不可用/)
  f.state.projects[1] = project(21, 'TARGET-FILES', 17)
  f.state.scope = metadata(23)
  await choose(f, 'TARGET-FILES'); await click(action(f, '确认移动'))
  assert.deepEqual(JSON.parse(writes(f)[0].options.body), { conversation_revision: 23, project_id: 21, project_revision: 17 })
  assert.equal(f.app.state().conversationScope.value.project_revision, 17)
  assert.equal(f.app.state().query.value, 'KEEP-M1-DRAFT'); assert.match(text(f.app.tree()), /M1-DELIVERED-ANSWER/)
  await open(f); await choose(f, '移回最近对话'); await click(action(f, '确认移动'))
  assert.deepEqual(JSON.parse(writes(f)[1].options.body), { conversation_revision: 24, project_id: null, source_project_revision: 17 })
  assert.deepEqual(f.app.state().conversationScope.value.scope_definition, files)
  assert.equal(f.app.state().conversationId.value, 501); assert.equal(f.app.state().query.value, 'KEEP-M1-DRAFT')
  assert.equal(f.calls.filter(call => call.url === '/api/conversation/history/501/').length, 1)
  assert.equal(f.calls.some(call => call.url.includes('/runs/')), false); assert.equal(f.streams.length, 0)
  for (const call of writes(f)) { assert.equal(call.options.credentials, 'same-origin'); assert.equal(call.options.cache, 'no-store'); assert.equal(call.options.headers['X-CSRFToken'], 'm1-review') }
  f.state.scope = metadata(28)
  await invoke(nodes(f.app.tree()).find(node => node.type === 'form' && String(node.props?.class).includes('conversation-composer')).props.onSubmit, event()); await settle()
  const run = f.calls.filter(call => call.url === '/api/conversation/runs/')
  assert.equal(run.length, 1)
  assert.deepEqual(JSON.parse(run[0].options.body), { question: 'KEEP-M1-DRAFT', model_choice: fixtureModelChoice, conversation_id: 501,
    scope_selection: { version: 'conversation-selection/v1', conversation_revision: 28, project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'all' } } })
  assert.equal(f.app.state().query.value, 'KEEP-M1-DRAFT')
})

test('M1 move refuses stale or malformed results and requires explicit fresh retry without generation', async t => {
  const f = await fixture(t); await open(f)
  await choose(f, 'TARGET-GROUP（问答资料暂不可用）')
  f.state.write = () => reply({ detail: '<script>UNTRUSTED</script>' }, 409)
  await click(action(f, '确认移动')); assert.equal(writes(f).length, 1)
  assert.match(text(f.move.tree()), /TARGET-GROUP/); assert.match(text(f.move.tree()), /重新读取/); assert.doesNotMatch(text(f.move.tree()), /UNTRUSTED/)
  assert.equal(disabled(action(f, '确认移动')), true)
  f.state.scope = metadata(31); await click(action(f, '重新读取范围'))
  f.state.write = () => reply({ id: 501, conversation_project_id: 22, revision: 999 })
  await click(action(f, '确认移动')); assert.equal(writes(f).length, 2); assert.ok(action(f, '重新读取范围'))
  f.state.scope = metadata(35); f.state.write = null
  await click(action(f, '重新读取范围')); await click(action(f, '确认移动'))
  assert.deepEqual(JSON.parse(writes(f)[2].options.body), { conversation_revision: 35, project_id: 22, project_revision: 7 })
  assert.equal(f.app.state().conversationScope.value.project_id, 22)
  await fill(nodes(f.app.tree()).find(node => node.type === 'textarea'), 'UNAVAILABLE-DO-NOT-FALLBACK')
  await invoke(nodes(f.app.tree()).find(node => node.type === 'form' && String(node.props?.class).includes('conversation-composer')).props.onSubmit, event()); await settle()
  assert.equal(f.calls.some(call => call.url.includes('/runs/')), false)
  assert.equal(f.app.state().query.value, 'UNAVAILABLE-DO-NOT-FALLBACK')
  f.app.state().running.value = true; f.app.state().runStatus.value = 'running'; await settle()
  assert.equal(disabled(action(f, '移动对话')), true); assert.equal(f.streams.length, 0)
  assert.equal(f.calls.some(call => call.url.includes('/runs/')), false)
})

test('M1 move deduplicates pending writes and isolates close context owner and late identity replies', async t => {
  const f = await fixture(t); await open(f); await choose(f, 'TARGET-FILES')
  const pending = deferred(); f.state.write = () => pending.promise
  const first = click(action(f, '确认移动')); await settle()
  await invoke(action(f, '确认移动').props.onClick, event()); assert.equal(writes(f).length, 1)
  await dismiss(f, true); pending.resolve(reply({ id: 501, conversation_project_id: 21, revision: 14 })); await first; await settle()
  assert.equal(f.app.state().conversationScope.value.project_id, null)
  await open(f); const lateScope = deferred(); f.state.scopeRead = () => lateScope.promise
  const selection = click(action(f, 'TARGET-FILES')); await settle()
  await dismiss(f); lateScope.resolve(reply({}, 401)); await selection; await settle()
  assert.equal(f.app.state().isAuthenticated.value, true)
  f.state.scopeRead = null; await open(f); await choose(f, 'TARGET-FILES')
  const lateWrite = deferred(); f.state.write = () => lateWrite.promise
  const last = click(action(f, '确认移动')); await settle()
  f.app.state().forgetIdentity(); await settle(); lateWrite.resolve(reply({}, 401)); await last; await settle()
  assert.equal(f.app.state().isAuthenticated.value, false); assert.equal(writes(f).length, 2); assert.equal(f.streams.length, 0)
})
