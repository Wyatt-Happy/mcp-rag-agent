import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'

const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate) }
const children = tree => Array.isArray(tree.children) ? tree.children : tree.children && typeof tree.children === 'object' ? Object.values(tree.children).filter(value => typeof value === 'function').flatMap(slot => slot()) : []
const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : !tree || typeof tree !== 'object' ? [] : [tree, ...children(tree).flatMap(nodes)]
const text = tree => Array.isArray(tree) ? tree.map(text).join(' ') : typeof tree === 'string' ? tree : !tree || typeof tree !== 'object' || tree.type === Vue.Comment ? '' : typeof tree.children === 'string' ? tree.children : text(children(tree))
const event = fields => ({ preventDefault() {}, stopPropagation() {}, ...fields })
const invoke = (fn, ...values) => Array.isArray(fn) ? Promise.all(fn.map(f => f(...values))) : fn?.(...values)
const button = (view, name) => nodes(view.tree()).find(node => node.type === 'button' && (node.props?.['aria-label'] || text(node)).trim() === name)
const child = (view, name) => nodes(view.tree()).find(node => node.type?.__reviewStub === name)
async function click(node) { assert.ok(node, 'Actual rendered action required'); assert.ok(node.props?.disabled !== true && node.props?.disabled !== ''); await invoke(node.props?.onClick, event()); await settle() }
const reply = (data, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
const dialogNode = view => nodes(view.tree()).find(node => node.type === 'dialog')
const inputValue = node => node.dirs?.find(binding => binding.dir === Vue.vModelText)?.value ?? node.props?.value
const formSubmit = async (view, last = false) => { const forms = nodes(view.tree()).filter(node => node.type === 'form'); await invoke(forms[last ? forms.length - 1 : 0]?.props?.onSubmit, event()); await settle() }
async function update(node, value) { assert.ok(node, 'Actual model input required'); await invoke(node.props['onUpdate:modelValue'], value); await settle() }
async function dismiss(view) { const dialog = dialogNode(view); assert.ok(dialog); await invoke(dialog.props.onCancel, event()); await settle() }
function bindRef(view, node, target) {
  for (const binding of Array.isArray(node.ref) ? node.ref : node.ref ? [node.ref] : []) {
    if (Vue.isRef(binding.r)) binding.r.value = target
    else if (typeof binding.r === 'string' && Vue.isRef(view.state()?.[binding.r])) view.state()[binding.r].value = target
    else if (typeof binding.r === 'function') binding.r(target, {})
  }
}
let serial = 0
const moduleUrls = new Map()
async function linkedImports(source, parent) {
  for (const match of [...source.matchAll(/from (['"])([^'"]+)\1/g)]) {
    const specifier = match[2]; let target
    if (specifier.startsWith('.')) {
      const url = new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, parent)
      if (url.pathname.endsWith('.ts')) {
        if (!moduleUrls.has(url.href)) { const code = await linkedImports(await readFile(url, 'utf8'), url); moduleUrls.set(url.href, `data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(code)).toString('base64')}`) }
        target = moduleUrls.get(url.href)
      } else target = url.href
    } else target = import.meta.resolve(specifier)
    source = source.replace(match[0], `from '${target}'`)
  }
  return source
}
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `m5-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8'), { filename: fileURLToPath(url) }), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true, fs: { fileExists: existsSync, readFile: path => readFileSync(path, 'utf8') } }).content : descriptor.script.content
  source = await linkedImports(source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`).replace(/^import ['"][^'"]*css['"]\s*;?$/gm, ''), url)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// ${serial++}`).toString('base64')}`)).default
  let render
  if (!inline) { const compiled = compileTemplate({ source: descriptor.template.content, filename: relative, id, compilerOptions: { expressionPlugins: ['typescript'] } }); assert.deepEqual(compiled.errors, []); render = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))).toString('base64')}`)).render }
  return { component, render }
}
async function fixture(t, role = 'user') {
  const keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage', 'HTMLElement', 'Node'], saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]), owned = [], calls = [], streams = []
  const values = new Map(), storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} }), classes = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.Node = class {}; globalThis.HTMLElement = class extends Node {}; globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=m5-review', hidden: false, activeElement: null, documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classes(), setAttribute() {} }, body: { style: style(), classList: classes() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'), history: { replaceState() {} }, navigator: { userAgent: 'M5 component review' }, matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  const state = { identity: { id: 71, username: 'm5-owner', role, capabilities: [], conversation_mode: 'auto', must_change_password: false }, extra: null }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), method = options.method || 'GET'; calls.push({ url, method, options })
    if (state.extra) { const response = await state.extra(url, options); if (response) return response }
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/') return reply(state.identity || {}, state.identity ? 200 : 401)
    if (url === '/api/identity/csrf/') return reply({})
    if (url.startsWith('/api/conversation/history/')) return reply({ results: [], next_cursor: null })
    throw new Error(`Unexpected controlled request: ${method} ${url}`)
  }
  globalThis.EventSource = class { constructor(url) { this.url = url; this.listeners = new Map(); this.closed = false; streams.push(this) } addEventListener(name, handler) { this.listeners.set(name, handler) } close() { this.closed = true } }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  async function mount(relative, props = {}) {
    const d = await definition(relative), reactiveProps = Vue.reactive(props), treeRef = Vue.shallowRef(); let setupState, exposed
    const component = { ...d.component, setup(p, context) { const instance = Vue.getCurrentInstance(); setupState = d.component.setup(p, { ...context, expose(value) { exposed = value; context.expose(value) } }); return () => { treeRef.value = typeof setupState === 'function' ? setupState(instance.proxy, []) : d.render(Vue.proxyRefs(setupState), []); return null } } }
    const host = renderer.createApp({ setup: () => () => Vue.h(component, reactiveProps) }); host.mount({}); let alive = true
    const unmount = () => { if (alive) { alive = false; host.unmount(); treeRef.value = null } }; owned.push(unmount); await settle()
    return { tree: () => treeRef.value, props: reactiveProps, state: () => setupState, exposed: () => exposed, unmount }
  }
  t.after(async () => { for (const dispose of owned.reverse()) dispose(); await settle(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const app = await mount('./src/App.vue')
  return { app, calls, state, mount, streams }
}
const csrf = async () => ({ 'X-CSRFToken': 'm5-review' })
const project = revision => ({ id: 21, name: '真实项目', revision, scope_definition: { version: 1, mode: 'all' }, scope_status: 'available', created_at: '2026-10-23T00:00:00Z', updated_at: '2026-10-24T00:00:00Z' })
const page = rows => ({ results: rows, limit: 30, offset: 0, has_next: false })

const modelDirectory = (revision = 3) => ({ results: [
  { id: 7, revision: 2, label: 'BASELINE MODEL', model: 'synthetic-baseline' },
  { id: 11, revision, label: 'SECOND MODEL', model: 'synthetic-second' },
], default_profile_id: 7 })
const listbox = view => nodes(view.tree()).find(node => node.props?.role === 'listbox')

test('M5 actual model menu chooses real revisions with keyboard Escape outside and disabled guards', async t => {
  const f = await fixture(t), choices = [], ready = []; let catalog = modelDirectory()
  f.state.extra = url => url === '/api/model-configurations/available/' ? reply(catalog) : undefined
  const view = await f.mount('./src/features/conversation/ConversationModelPicker.vue', {
    ownerId: 71, contextKey: 1, onSelect: value => choices.push(value), onReady: value => ready.push(value),
  })
  let restored = 0
  const root = nodes(view.tree()).find(node => node.props?.class === 'conversation-model-picker'), target = new Node()
  target.contains = value => value === target; bindRef(view, root, target)
  bindRef(view, button(view, '对话模型'), { focus() { restored++ } })
  assert.deepEqual(choices.at(-1), { profile_id: 7, revision: 2 }); assert.equal(ready.at(-1), true)
  assert.match(text(button(view, '对话模型')), /BASELINE MODEL/)
  assert.equal(nodes(view.tree()).some(node => node.type === 'button' && /刷新/.test(text(node))), false)
  await click(button(view, '对话模型'))
  assert.equal(button(view, 'BASELINE MODEL').props['aria-selected'], true)
  assert.ok(nodes(button(view, 'BASELINE MODEL')).some(node => node.type === 'svg'), 'Selected real model has its check mark')
  await invoke(listbox(view).props.onKeydown, event({ key: 'End' })); await settle()
  assert.ok(button(view, 'SECOND MODEL'), 'The actual second catalog option remains rendered after keyboard navigation')
  assert.equal(button(view, 'SECOND MODEL').props['data-active'], true)
  await invoke(listbox(view).props.onKeydown, event({ key: 'Enter' })); await settle()
  assert.deepEqual(choices.at(-1), { profile_id: 11, revision: 3 }); assert.equal(listbox(view), undefined); assert.equal(restored, 1)
  await click(button(view, '对话模型'))
  await invoke(listbox(view).props.onKeydown, event({ key: 'Escape' })); await settle()
  assert.equal(listbox(view), undefined); assert.equal(restored, 2)
  await click(button(view, '对话模型'))
  const outside = new Event('pointerdown'); Object.defineProperty(outside, 'target', { value: new Node() }); document.dispatchEvent(outside); await settle()
  assert.equal(listbox(view), undefined); assert.deepEqual(choices.at(-1), { profile_id: 11, revision: 3 })
  await click(button(view, '对话模型')); view.props.disabled = true; await settle()
  assert.equal(listbox(view), undefined); assert.equal(button(view, '对话模型').props.disabled, true)
  await invoke(button(view, '对话模型').props.onClick, event()); await settle(); assert.equal(listbox(view), undefined)
  view.props.disabled = false; await settle(); catalog = modelDirectory(4); window.dispatchEvent(new Event('focus')); await settle()
  assert.equal(choices.at(-1), null); assert.equal(ready.at(-1), false)
  const reads = f.calls.length; await click(button(view, '对话模型'))
  assert.equal(f.calls.length, reads, 'Loaded invalid selection is resolved by an explicit choice from the loaded catalog')
  assert.match(text(view.tree()), /所选模型已失效/); assert.equal(choices.at(-1), null)
  await click(button(view, 'SECOND MODEL')); assert.deepEqual(choices.at(-1), { profile_id: 11, revision: 4 }); assert.equal(ready.at(-1), true)
})

test('M5 actual model menu retry requires selection and discards an old identity response', async t => {
  const f = await fixture(t), choices = [], ready = []; let expires = 0, failure = true, pending = null
  f.state.extra = url => url === '/api/model-configurations/available/' ? pending?.promise || reply(failure ? {} : modelDirectory(), failure ? 503 : 200) : undefined
  const view = await f.mount('./src/features/conversation/ConversationModelPicker.vue', { ownerId: 71, contextKey: 1,
    onSelect: value => choices.push(value), onReady: value => ready.push(value), onIdentityExpired: () => expires++ })
  assert.equal(ready.at(-1), false); failure = false; await click(button(view, '对话模型'))
  assert.ok(button(view, 'BASELINE MODEL')); assert.equal(choices.at(-1), null); assert.equal(ready.at(-1), false)
  await click(button(view, 'BASELINE MODEL')); assert.deepEqual(choices.at(-1), { profile_id: 7, revision: 2 })
  const stale = button(view, '对话模型'); pending = deferred(); window.dispatchEvent(new Event('focus')); await settle()
  assert.equal(button(view, '对话模型').props.disabled, true); assert.equal(ready.at(-1), false)
  await invoke(stale.props.onClick, event()); await settle(); assert.equal(listbox(view), undefined)
  const old = pending; pending = null; view.props.ownerId = 72; await settle()
  old.resolve(reply({ detail: 'OLD-OWNER-PRIVATE' }, 401)); await settle()
  assert.equal(expires, 0); assert.equal(ready.at(-1), true); assert.doesNotMatch(text(view.tree()), /OLD-OWNER-PRIVATE/)
  view.props.contextKey = 2; await settle(); assert.equal(choices.at(-1), null); assert.equal(ready.at(-1), false)
  await click(button(view, '对话模型')); await click(button(view, 'SECOND MODEL'))
  assert.deepEqual(choices.at(-1), { profile_id: 11, revision: 3 })
})

test('M5 actual template administration saves a draft, publishes it and toggles availability', async t => {
  const f = await fixture(t, 'admin'); let detail = null
  f.state.extra = async (url, options) => {
    if (url.startsWith('/api/agent-skills/?')) return reply(page(new URL(url, 'http://local').searchParams.get('view') === 'management' ? detail ? [Object.fromEntries(Object.entries(detail).filter(([key]) => key !== 'draft_text'))] : [] : []))
    if (url === '/api/agent-skills/' && options.method === 'POST') { const body = JSON.parse(options.body); detail = { id: 31, name: body.name, task_kind: body.task_kind, revision: 1, enabled: false, draft_text: body.text, published_version: null }; return reply(structuredClone(detail), 201) }
    if (url === '/api/agent-skills/31/' && !options.method) return reply(structuredClone(detail))
    if (url === '/api/agent-skills/31/publish/') { detail.revision++; detail.published_version = (detail.published_version || 0) + 1; detail.enabled = true; return reply(structuredClone(detail)) }
    if (url === '/api/agent-skills/31/availability/') { detail.revision++; detail.enabled = JSON.parse(options.body).enabled; return reply(structuredClone(detail)) }
  }
  const admin = await f.mount('./src/features/agents/BusinessSkillAdministration.vue', { ownerId: 71, contextKey: 1, getCsrf: csrf })
  assert.ok(f.calls.some(call => call.url.includes('/api/agent-skills/?') && call.url.includes('view=management')), 'The management directory is read on entry')
  const click = async node => { assert.ok(node, 'Actual control required'); await invoke(node.props.onClick, event()); await settle() }
  const field = tag => nodes(admin.tree()).find(node => node.type === tag && node.props?.['onUpdate:modelValue'])
  await click(button(admin, '新建草稿'))
  const nameInput = nodes(admin.tree()).filter(node => node.type === 'input' && node.props?.['onUpdate:modelValue']).at(-1)
  await update(nameInput, '回答风格'); await update(field('textarea'), '你是 MCP RAG Agent 知识助手。')
  await formSubmit(admin, true)
  const created = f.calls.find(call => call.url === '/api/agent-skills/' && call.method === 'POST')
  assert.ok(created, 'Saving reaches the real create endpoint')
  assert.deepEqual(JSON.parse(created.options.body), { name: '回答风格', task_kind: 'qa', text: '你是 MCP RAG Agent 知识助手。' })
  assert.equal(created.options.headers['X-CSRFToken'], 'm5-review')
  await click(button(admin, '发布草稿为新版本')); await click(button(admin, '确认执行'))
  assert.equal(detail.published_version, 1); assert.equal(detail.enabled, true)
  const publish = f.calls.find(call => call.url === '/api/agent-skills/31/publish/')
  assert.deepEqual(JSON.parse(publish.options.body), { expected_revision: 1 })
  await click(button(admin, '停用当前模板')); await click(button(admin, '确认执行'))
  const toggle = f.calls.find(call => call.url === '/api/agent-skills/31/availability/')
  assert.equal(JSON.parse(toggle.options.body).enabled, false); assert.equal(detail.enabled, false)
})

test('M5 actual App keeps project model and admin controls while omitting retired per-turn settings', async t => {
  const f = await fixture(t, 'admin'); let createStatus = 409
  f.state.extra = (url, options) => {
    if (url === '/api/model-configurations/available/') return reply(modelDirectory())
    if (url === '/api/conversation/projects/21/') return reply(project(8))
    if (url === '/api/conversation/history/501/scope/') return reply({ version: 'conversation-scope/v1', conversation_id: 501, conversation_revision: 1, project_id: 21, project_revision: 8, scope_definition: { version: 1, mode: 'all' } })
    if (url === '/api/conversation/runs/') return reply(createStatus === 200 ? { id: 701, conversation_id: 501, status: 'queued', scope_mode: 'auto', knowledge_base_id: null } : { detail: 'Multiple enabled business templates for this task kind' }, createStatus)
  }
  assert.equal(child(f.app, 'BusinessSkillPicker'), undefined); assert.equal(child(f.app, 'ProjectInstructionsEditor'), undefined)
  assert.doesNotMatch(text(f.app.tree()), /当前可用资料|刷新最近对话|刷新项目/)
  const composer = nodes(f.app.tree()).find(node => node.type === 'form' && node.props?.class === 'conversation-composer')
  assert.equal(nodes(composer).filter(node => node.type === 'textarea').length, 1); assert.equal(nodes(composer).some(node => node.type === 'select'), false)
  f.app.state().query.value = '请比较授权资料'; await formSubmit(f.app)
  assert.equal(f.calls.filter(call => call.url === '/api/conversation/runs/').length, 0, 'Model readiness remains a submission prerequisite')
  const model = child(f.app, 'ConversationModelPicker'); assert.ok(model)
  const picker = await f.mount('./src/features/conversation/ConversationModelPicker.vue', { ownerId: model.props['owner-id'], contextKey: model.props['context-key'],
    disabled: model.props.disabled, onSelect: model.props.onSelect, onReady: model.props.onReady, onIdentityExpired: model.props.onIdentityExpired })
  const sync = Vue.watchEffect(() => { const current = child(f.app, 'ConversationModelPicker'); if (current) { picker.props.contextKey = current.props['context-key']; picker.props.disabled = current.props.disabled } }); t.after(sync)
  await click(button(picker, '对话模型')); await click(button(picker, 'SECOND MODEL'))
  await invoke(child(f.app, 'ConversationGroupPicker').props.onSelect, { id: 9, name: '设备运维协作' }); await settle()
  await formSubmit(f.app)
  let creates = f.calls.filter(call => call.url === '/api/conversation/runs/'); assert.equal(creates.length, 1)
  assert.deepEqual(JSON.parse(creates[0].options.body), { question: '请比较授权资料', model_choice: { profile_id: 11, revision: 3 }, scope_selection: {
    version: 'conversation-selection/v1', conversation_revision: null, project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'group', group_id: 9 } } })
  assert.equal(f.app.state().query.value, '请比较授权资料'); assert.match(text(f.app.tree()), /基础模板配置存在冲突，请联系管理员/)
  assert.doesNotMatch(text(f.app.tree()), /请.*选择.*模板/)
  createStatus = 200; await formSubmit(f.app); assert.equal(f.streams.length, 1); await settle()
  await formSubmit(f.app); assert.equal(f.calls.filter(call => call.url === '/api/conversation/runs/').length, 2, 'Busy submission never duplicates the accepted run')
  const stream = f.streams[0]; assert.match(stream.url, /run_id=701/)
  await invoke(stream.listeners.get('complete'), { data: JSON.stringify({ status: 'completed', answer: '真实终态', citations: [] }), lastEventId: '1' }); await settle()
  f.app.state().query.value = 'NEXT-NORMAL-QUESTION'; await formSubmit(f.app)
  creates = f.calls.filter(call => call.url === '/api/conversation/runs/'); assert.equal(creates.length, 3)
  assert.equal(Object.hasOwn(JSON.parse(creates[2].options.body), 'skill_selection'), false)
  assert.equal(Object.hasOwn(JSON.parse(creates[2].options.body), 'task_kind'), false)
  await invoke(f.streams.at(-1).listeners.get('complete'), { data: JSON.stringify({ status: 'completed', answer: '第二轮终态', citations: [] }), lastEventId: '1' }); await settle()
  await click(button(f.app, '管理')); await click(button(f.app, '模型管理')); await click(button(f.app, '业务模板')); assert.ok(child(f.app, 'BusinessSkillAdministration'))
  await click(button(f.app, '系统运维')); await click(button(f.app, '容灾与备份')); assert.ok(child(f.app, 'BackupAdministration'))
})

test('manual refresh removal M5 actual admin groups keeps automatic reads paging and close reopen recovery without repeat writes', async t => {
  const f = await fixture(t, 'admin')
  let group = { id: 81, name: 'SYNTHETIC GROUP', creator_id: 71, creator_name: 'm5-owner', is_system: false, active: true, sharing_clearance: 1, revision: 1 }
  let files = [501, 502].map(id => ({ id, document_id: id + 100, version_id: id + 200, name: `SYNTHETIC FILE ${id}`, status: 'published', hidden: false, admin_disabled: false, revision: 3, shared_by: 'SYNTHETIC SHARER', shared_at: '2026-10-28T09:42:00+00:00', administrative_control_revision: 0, allowed_actions: ['remove', 'set_administrative_control'] }))
  const member = { user_id: 71, display_name: 'SYNTHETIC MEMBER', is_creator: true, active: true, clearance: 1, expires_at: null, revision: 1, implicit: false, allowed_actions: [] }
  const other = { ...member, user_id: 72, display_name: 'OTHER MEMBER', is_creator: false, allowed_actions: ['remove_member'] }
  let directoryFailure = false, detailFailure = true, memberFailure = false, fileFailure = false, uncertainPatch = false
  f.state.extra = (url, options) => {
    if (url.startsWith('/api/management/groups/?')) {
      if (directoryFailure) return reply({}, 503)
      const offset = Number(new URL(url, 'http://local').searchParams.get('offset'))
      return reply({ results: offset ? [{ ...group, id: 111, name: 'SYNTHETIC NEXT PAGE' }] : [group, ...Array.from({ length: 29 }, (_, i) => ({ ...group, id: 82 + i, name: `SYNTHETIC GROUP ${82 + i}` }))], limit: 30, offset, has_next: offset === 0 })
    }
    if (url === '/api/management/groups/81/' && options.method === 'PATCH') {
      if (uncertainPatch) return reply({}, 503)
      const body = JSON.parse(options.body); assert.equal(body.expected_revision, group.revision)
      assert.equal(body.active, !group.active); assert.equal(body.reason, 'CONFIRMED SYNTHETIC CHANGE')
      group = { ...group, active: body.active, revision: group.revision + 1 }; return reply(group)
    }
    if (url === '/api/management/groups/81/') return reply(detailFailure ? {} : group, detailFailure ? 503 : 200)
    if (url.startsWith('/api/management/groups/81/memberships/?')) return reply(memberFailure ? {} : page([member, other]), memberFailure ? 503 : 200)
    if (url.startsWith('/api/groups/81/files/?')) return reply(fileFailure ? {} : page(files), fileFailure ? 503 : 200)
    if (url.startsWith('/api/groups/81/files/') && options.method === 'DELETE') {
      assert.deepEqual(JSON.parse(options.body), { expected_revision: 3 })
      if (url.endsWith('/501/')) { files = files.filter(file => file.id !== 501); return reply(null, 204) }
      return reply({}, 503)
    }
  }
  const writes = method => f.calls.filter(call => call.method === method)
  const reads = prefix => f.calls.filter(call => call.method === 'GET' && call.url.startsWith(prefix)).length
  const retired = view => {
    for (const label of ['搜索 / 刷新', '重新读取组', '刷新成员', '刷新文件']) assert.equal(button(view, label), undefined)
    assert.equal(nodes(view.tree()).some(node => node.type === 'form'), false)
  }
  const props = { ownerId: 71, getCsrf: csrf }, path = './src/features/administration/AdminGroupsWorkspace.vue'
  const view = await f.mount(path, props), nativeDialog = { open: false, showModal() { this.open = true }, close() { this.open = false } }
  bindRef(view, dialogNode(view), nativeDialog)
  assert.ok(button(view, group.name)); assert.equal(reads('/api/management/groups/?'), 1); retired(view)
  await click(button(view, '下一页')); assert.ok(button(view, 'SYNTHETIC NEXT PAGE')); assert.match(text(view.tree()), /第 2 页/)
  await click(button(view, '上一页')); assert.ok(button(view, group.name))
  await click(button(view, group.name)); assert.equal(nativeDialog.open, true); assert.ok(button(view, '重新读取'))
  detailFailure = false; await click(button(view, '重新读取'))
  assert.equal(button(view, '重新读取'), undefined); assert.match(text(view.tree()), /SYNTHETIC MEMBER/); retired(view)
  assert.match(text(view.tree()), /OTHER MEMBER/)
  await dismiss(view); other.allowed_actions = ['unknown']; await click(button(view, group.name))
  assert.doesNotMatch(text(view.tree()), /OTHER MEMBER/)
  other.allowed_actions = []
  Object.assign(other, { implicit: true, clearance: null, revision: null })
  await click(button(view, '重试读取成员'))
  assert.match(text(view.tree()), /默认成员/)
  assert.equal(nodes(view.tree()).filter(node => node.type?.__reviewStub === 'GroupFileControls').length, 2)

  const beforeWrite = f.calls.length
  await click(button(view, '停用本组'))
  await update(nodes(dialogNode(view)).find(node => node.type === 'input' && node.props?.type !== 'checkbox'), 'CONFIRMED SYNTHETIC CHANGE')
  await click(button(view, '确认组操作'))
  assert.equal(group.active, false); assert.equal(group.revision, 2); assert.ok(button(view, '启用本组'))
  const postWriteReads = f.calls.slice(beforeWrite).filter(call => call.method === 'GET').map(call => call.url)
  assert.ok(postWriteReads.some(url => url.startsWith('/api/management/groups/?')))
  for (const suffix of ['/api/management/groups/81/', '/api/management/groups/81/memberships/?limit=30&offset=0', '/api/groups/81/files/?view=manage&limit=30&offset=0']) assert.ok(postWriteReads.includes(suffix))

  uncertainPatch = true; await click(button(view, '启用本组'))
  await update(nodes(dialogNode(view)).find(node => node.type === 'input' && node.props?.type !== 'checkbox'), 'CONFIRMED SYNTHETIC CHANGE')
  const confirmGroup = button(view, '确认组操作'); await click(confirmGroup)
  assert.match(text(view.tree()), /请关闭后重新打开本组以读取最新状态/)
  assert.equal(button(view, '启用本组').props.disabled, true); assert.equal(button(view, '确认组操作').props.disabled, true)
  await invoke(confirmGroup.props.onClick, event()); await settle(); assert.equal(writes('PATCH').length, 2)
  await dismiss(view); assert.equal(nativeDialog.open, false)
  uncertainPatch = false; await click(button(view, group.name))
  assert.equal(button(view, '启用本组').props.disabled, false); assert.equal(writes('PATCH').length, 2)
  await dismiss(view); memberFailure = true; fileFailure = true; await click(button(view, group.name))
  assert.match(text(view.tree()), /请关闭后重新打开本组以读取最新状态/); assert.ok(button(view, '重试读取成员')); retired(view)
  await dismiss(view); memberFailure = false; fileFailure = false; await click(button(view, group.name))
  assert.match(text(view.tree()), /SYNTHETIC MEMBER/)

  await update(nodes(view.tree()).find(node => node.type === 'input' && node.props?.type === 'checkbox'), [501, 502])
  await click(button(view, '移出所选文件'))
  const confirmRemove = button(view, '确认移出本组'), beforeRemoveReads = reads('/api/groups/81/files/?')
  await click(confirmRemove)
  assert.equal(writes('DELETE').length, 2); assert.match(text(view.tree()), /SYNTHETIC FILE 501：已移出本组/)
  assert.match(text(view.tree()), /请关闭后重新打开本组以读取最新状态；不会自动重试/)
  assert.equal(button(view, '移出所选文件').props.disabled, true); assert.equal(button(view, '启用本组').props.disabled, true)
  assert.equal(nodes(view.tree()).find(node => node.type === 'input' && node.props?.type === 'checkbox').props.disabled, true)
  assert.equal(child(view, 'GroupFileControls').props.disabled, true)
  await invoke(confirmRemove.props.onClick, event()); await settle()
  assert.equal(writes('DELETE').length, 2); assert.equal(reads('/api/groups/81/files/?'), beforeRemoveReads)
  await dismiss(view); await click(button(view, group.name))
  assert.equal(writes('DELETE').length, 2); assert.equal(reads('/api/groups/81/files/?'), beforeRemoveReads + 1)
  assert.equal(nodes(view.tree()).find(node => node.type === 'input' && node.props?.type === 'checkbox').props.disabled, false)
  assert.equal(child(view, 'GroupFileControls').props.file.id, 502); retired(view)

  view.unmount(); directoryFailure = true
  const failedDirectory = await f.mount(path, props)
  assert.match(text(failedDirectory.tree()), /请返回上级后重新进入全部组管理以读取最新状态/); retired(failedDirectory)
  failedDirectory.unmount(); directoryFailure = false
  const beforeReenter = reads('/api/management/groups/?'), reentered = await f.mount(path, props)
  assert.equal(reads('/api/management/groups/?'), beforeReenter + 1); assert.ok(button(reentered, group.name)); retired(reentered)
  assert.equal(writes('PATCH').length, 2); assert.equal(writes('DELETE').length, 2)
})
