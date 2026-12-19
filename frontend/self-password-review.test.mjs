import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { vnodeNodes, vnodeText } from './tests/app-fixture.mjs'

const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate) }
const reply = (data = {}, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const deferred = () => { let resolve, reject; const promise = new Promise((done, fail) => { resolve = done; reject = fail }); return { promise, resolve, reject } }
const nodes = vnodeNodes
const text = vnodeText
const label = node => String(node?.props?.['aria-label'] || text(node)).trim()
const button = (tree, value) => nodes(tree).find(node => node.type === 'button' && label(node) === value)
const invoke = (handler, value) => Array.isArray(handler) ? Promise.all(handler.map(fn => fn(value))) : handler?.(value)
const focus = () => ({ isConnected: true, focus() { document.activeElement = this } })
const click = node => { assert.ok(node, 'Expected actual rendered action'); assert.notEqual(node.props?.disabled, true)
  const target = focus(); return invoke(node.props?.onClick, { target, currentTarget: target, preventDefault() {}, stopPropagation() {} }) }
const dialog = view => nodes(view.tree()).find(node => node.type === 'dialog')
const form = view => nodes(view.tree()).find(node => node.type === 'form')
const event = fields => ({ preventDefault() {}, stopPropagation() {}, ...fields })
function bindRef(view, node, target) {
  for (const binding of Array.isArray(node.ref) ? node.ref : node.ref ? [node.ref] : []) {
    if (Vue.isRef(binding.r)) binding.r.value = target
    else if (typeof binding.r === 'string' && Vue.isRef(view.state()?.[binding.r])) view.state()[binding.r].value = target
    else if (typeof binding.r === 'function') binding.r(target, {})
  }
}
function bindDialog(view) {
  const node = dialog(view); assert.ok(node, 'Real password dialog must open')
  const target = Object.assign(focus(), { open: true, showModal() { this.open = true }, close() { this.open = false },
    getBoundingClientRect: () => ({ left: 10, right: 110, top: 10, bottom: 110 }), contains: value => value === target })
  bindRef(view, node, target)
  return { node, target }
}
async function dismiss(view, outside = false) {
  const { node, target } = bindDialog(view)
  if (outside) {
    const value = event({ target, currentTarget: target, clientX: 0, clientY: 0, button: 0, isPrimary: true })
    await invoke(node.props?.onPointerdown, value); await invoke(node.props?.onClick, value)
  } else await invoke(node.props?.onCancel, event({ target, currentTarget: target }))
  await settle()
}
function passwordInputs(view) { return nodes(view.tree()).filter(node => node.type === 'input' && node.props?.type === 'password') }
async function fill(view, current = 'Review-current-password!', next = 'Review-next-password!', confirmation = next) {
  const fields = passwordInputs(view)
  assert.equal(fields.length, 3, 'Only current, new and confirmation password fields')
  assert.deepEqual(fields.map(node => node.props.autocomplete), ['current-password', 'new-password', 'new-password'])
  for (let i = 0; i < fields.length; i++) await invoke(fields[i].props['onUpdate:modelValue'], [current, next, confirmation][i])
  await settle()
}
const submit = view => invoke(form(view)?.props?.onSubmit, event())
async function open(view) { assert.equal(typeof view.exposed()?.open, 'function'); view.exposed().open(); await settle(); bindDialog(view) }
async function mountPassword(f, handlers = {}) {
  return f.mount('./src/features/identity/SelfPasswordChange.vue', { ownerId: 71,
    getCsrf: async () => ({ 'X-CSRFToken': 'password-review-token' }), ...handlers })
}
const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} })
const classList = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
let serial = 0
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `password-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8')), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true }).content : descriptor.script.content
  source = source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`)
    .replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '')
    .replace(/from (['"])([^'"]+)\1/g, (all, quote, specifier) => `from '${specifier.startsWith('.')
      ? new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, url).href : import.meta.resolve(specifier)}'`)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// review ${serial++}`).toString('base64')}`)).default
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
  const owned = [], calls = [], values = new Map()
  const storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=password-review-token', hidden: false, activeElement: null,
    documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classList(), setAttribute() {} },
    body: { style: style(), classList: classList() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'), history: { replaceState() {} }, navigator: { userAgent: 'Controlled review' },
    matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  const state = { identity: { id: 71, username: 'synthetic-password-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false }, write: null }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), method = options.method || 'GET'; calls.push({ url, method, options })
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/' || url === '/api/identity/login/') return reply(state.identity)
    if (url === '/api/identity/csrf/') return reply({})
    if (url.startsWith('/api/conversation/history/?view=sidebar')) return reply({ results: [], next_cursor: null })
    if (url === '/api/identity/password/' && method === 'POST') return state.write ? state.write.promise : reply({}, 204)
    throw new Error(`Unexpected controlled request: ${method} ${url}`)
  }
  globalThis.EventSource = class { addEventListener() {} close() {} }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  async function mount(relative, props = {}) {
    const d = await definition(relative), reactiveProps = Vue.reactive(props)
    let tree, state, exposed
    const component = { ...d.component, setup(p, context) {
      const instance = Vue.getCurrentInstance(); state = d.component.setup(p, context); exposed = instance.exposed
      return () => { tree = typeof state === 'function' ? state(instance.proxy, []) : d.render(Vue.proxyRefs(state), []); return null }
    } }
    const host = renderer.createApp({ setup: () => () => Vue.h(component, reactiveProps) }); host.mount({})
    let alive = true; const unmount = () => { if (alive) { alive = false; host.unmount() } }; owned.push(unmount)
    await settle()
    return { tree: () => tree, state: () => state, exposed: () => exposed, props: reactiveProps, unmount }
  }
  t.after(async () => { for (const dispose of owned.reverse()) dispose(); await settle()
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const app = await mount('./src/App.vue')
  assert.equal(app.state().isAuthenticated.value, true, 'Original identity bootstrap must succeed first')
  assert.equal(app.state().sidebarLoaded.value, true, 'Original actual sidebar response must be accepted')
  return { app, state, calls, mount, values, writes: () => calls.filter(call => call.method !== 'GET') }
}

test('personal settings provides an actionable current-person password entry', async t => {
  const f = await fixture(t)
  await click(button(f.app.tree(), '我的：synthetic-password-owner')); await settle()
  await click(button(f.app.tree(), '个人设置')); await settle()
  assert.equal(f.app.state().activeSection.value, 'settings', 'Follow the original rendered account-menu action into settings')
  const settings = () => nodes(f.app.tree()).find(node => node.type === 'main' && node.props?.['aria-label'] === '个人设置')
  assert.ok(settings(), 'Real compiled settings page must render')
  const mfa = nodes(settings()).find(node => node.type?.__reviewStub === 'SelfMfaSettings')
  assert.ok(mfa)
  assert.equal(button(settings(), '修改密码')?.props?.disabled, true)
  await invoke(mfa.props.onState, false); await settle()
  const entry = button(settings(), '修改密码')
  assert.ok(entry && !entry.props?.disabled && typeof entry.props?.onClick === 'function',
    'Current personal settings lacks a usable change-password action')
  const child = nodes(f.app.tree()).find(node => node.type?.__reviewStub === 'SelfPasswordChange')
  assert.ok(child, 'Password component must remain mounted outside the selected settings page')
  assert.equal(child.props['owner-id'] ?? child.props.ownerId, 71)
  const view = await mountPassword(f, { getCsrf: child.props['get-csrf'] ?? child.props.getCsrf,
    onPasswordChanged: child.props.onPasswordChanged,
    onIdentityExpired: child.props.onIdentityExpired })
  bindRef(f.app, child, view.exposed())
  await click(entry); await settle(); bindDialog(view)
  await fill(view)
  f.state.write = deferred(); const pending = submit(view); await settle()
  const request = f.writes().find(call => call.url === '/api/identity/password/')
  assert.ok(request)
  assert.equal(request.options.credentials, 'same-origin')
  assert.equal(request.options.headers['X-CSRFToken'], 'password-review-token')
  assert.deepEqual(JSON.parse(request.options.body), { current_password: 'Review-current-password!',
    new_password: 'Review-next-password!', confirm_password: 'Review-next-password!' })
  assert.equal(f.writes().length, 1)
  f.app.state().password.value = 'Synthetic login field must clear'
  await click(button(f.app.tree(), '新聊天')); await settle()
  assert.ok(nodes(f.app.tree()).some(node => node.type?.__reviewStub === 'SelfPasswordChange'), 'Changing section retains pending owner component')
  f.state.write.resolve(reply({}, 204)); await pending; await settle()
  assert.equal(f.app.state().isAuthenticated.value, false, 'Real App handler must forget the changed-password session')
  assert.equal(f.app.state().password.value, '')
  assert.equal(f.writes().length, 1, '204 must not issue extra logout or request')
})

test('password refusals use fixed messages and pending submission cannot duplicate', async t => {
  const f = await fixture(t); let changed = 0, expired = 0
  const view = await mountPassword(f, { onPasswordChanged: () => changed++, onIdentityExpired: () => expired++ })
  await open(view); await fill(view, 'Review-current-password!', 'Review-next-password!', 'mismatch')
  await submit(view); await settle(); assert.equal(f.writes().length, 0)
  for (const status of [400, 403, 409, 429, 401]) {
    await fill(view); f.state.write = deferred()
    const pending = submit(view); await settle(); const count = f.writes().length
    await submit(view); await settle(); assert.equal(f.writes().length, count, 'Pending duplicate cannot send a second password request')
    const request = f.writes().at(-1)
    assert.deepEqual(Object.keys(JSON.parse(request.options.body)).sort(), ['confirm_password', 'current_password', 'new_password'])
    f.state.write.resolve(reply({ detail: 'UNTRUSTED_SECRET_BODY Review-current-password!' }, status))
    await pending; await settle()
    assert.equal(changed, 0)
    assert.doesNotMatch(text(view.tree()), /UNTRUSTED_SECRET_BODY|Review-current-password!|Review-next-password!/)
    if (status !== 401) assert.ok(nodes(view.tree()).some(node => node.props?.role === 'alert'), `HTTP${status} needs a fixed failure message`)
  }
  assert.equal(expired, 1, 'Only HTTP401 signals expired identity')
  assert.equal(f.writes().length, 5)
  await open(view); await fill(view); f.state.write = deferred()
  const uncertain = submit(view); await settle()
  f.state.write.reject(new Error('UNTRUSTED_SECRET_BODY Review-current-password!'))
  await uncertain; await settle()
  assert.equal(changed, 0); assert.equal(f.writes().length, 6, 'Unknown network outcome cannot auto-retry or report success')
  assert.match(text(view.tree()), /未确认/)
  assert.doesNotMatch(text(view.tree()), /UNTRUSTED_SECRET_BODY|Review-current-password!/)
  for (const [key, value] of f.values) assert.doesNotMatch(String(key) + String(value), /Review-(?:current|next)-password/)
})

test('closing clears secrets while in-flight success and owner isolation remain correct', async t => {
  const f = await fixture(t); let changed = 0, expired = 0
  const view = await mountPassword(f, { onPasswordChanged: () => changed++, onIdentityExpired: () => expired++ })
  await open(view); await fill(view)
  await dismiss(view, true); assert.equal(Boolean(dialog(view)), false)
  await open(view)
  for (const node of passwordInputs(view)) assert.ok((node.props?.value ?? node.dirs?.[0]?.value ?? '') === '', 'Dismissal must clear each in-memory password')
  await fill(view); f.state.write = deferred()
  const pending = submit(view); await settle(); assert.equal(f.writes().length, 1)
  await submit(view); await settle(); assert.equal(f.writes().length, 1)
  await dismiss(view, true); assert.equal(Boolean(dialog(view)), false)
  await view.exposed().open(); await settle()
  assert.equal(Boolean(dialog(view)), false, 'Pending submission prevents reopening dialog until settled')
  f.state.write.resolve(reply({}, 204)); await pending; await settle()
  assert.equal(changed, 1, 'Closing must not discard successful password-change logout')
  assert.equal(Boolean(dialog(view)), false)
  await open(view)
  for (const node of passwordInputs(view)) assert.ok((node.props?.value ?? node.dirs?.[0]?.value ?? '') === '', 'Success must clear each in-memory password')
  await fill(view); f.state.write = deferred()
  const late = submit(view); await settle(); view.props.ownerId = 72; await settle()
  f.state.write.resolve(reply({}, 204)); await late; await settle()
  assert.equal(changed, 1, 'Previous owner late success cannot affect the new owner')
  assert.equal(expired, 0)
  await open(view); await fill(view); f.state.write = deferred()
  const abandoned = submit(view); await settle(); view.unmount()
  f.state.write.resolve(reply({}, 204)); await abandoned; await settle()
  assert.equal(changed, 1, 'Unmounted owner late result cannot emit into another identity')
})
