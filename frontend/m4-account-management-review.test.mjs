import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'

import { vnodeNodes, vnodeText } from './tests/app-fixture.mjs'

const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate) }
const nodes = vnodeNodes
const text = vnodeText
const event = fields => ({ preventDefault() {}, stopPropagation() {}, ...fields })
const invoke = (fn, value) => Array.isArray(fn) ? Promise.all(fn.map(f => f(value))) : fn?.(value)
const button = (view, name) => nodes(view.tree()).find(node => node.type === 'button' && (node.props?.['aria-label'] || text(node)).trim() === name)
const child = (view, name) => nodes(view.tree()).find(node => node.type?.__reviewStub === name)
async function click(node) { assert.ok(node, 'Actual rendered action required'); assert.ok(node.props?.disabled !== true && node.props?.disabled !== ''); await invoke(node.props?.onClick, event()); await settle() }
const reply = (data, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
const submit = view => invoke(nodes(view.tree()).find(node => node.type === 'form')?.props?.onSubmit, event())
async function setInput(view, type, value) { const input = nodes(view.tree()).find(node => node.type === 'input' && node.props?.type === type); assert.ok(input); await invoke(input.props['onUpdate:modelValue'], value); await settle() }
async function dismiss(view) { const dialog = nodes(view.tree()).find(node => node.type === 'dialog'); assert.ok(dialog); await invoke(dialog.props.onCancel, event()); await settle() }
let serial = 0
const moduleUrls = new Map()
async function linkedImports(source, parent) {
  for (const match of [...source.matchAll(/from (['"])([^'"]+)\1/g)]) {
    const specifier = match[2]
    let target
    if (specifier.startsWith('.')) {
      const url = new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, parent)
      if (url.pathname.endsWith('.ts')) {
        if (!moduleUrls.has(url.href)) {
          const code = await linkedImports(await readFile(url, 'utf8'), url)
          moduleUrls.set(url.href, `data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(code)).toString('base64')}`)
        }
        target = moduleUrls.get(url.href)
      } else target = url.href
    } else target = import.meta.resolve(specifier)
    source = source.replace(match[0], `from '${target}'`)
  }
  return source
}
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `m4-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8'), { filename: fileURLToPath(url) }), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true, fs: { fileExists: existsSync, readFile: path => readFileSync(path, 'utf8') } }).content : descriptor.script.content
  source = await linkedImports(source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`).replace(/^import ['"][^'"]*css['"]\s*;?$/gm, ''), url)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// ${serial++}`).toString('base64')}`)).default
  let render
  if (!inline) { const compiled = compileTemplate({ source: descriptor.template.content, filename: relative, id, compilerOptions: { expressionPlugins: ['typescript'] } }); assert.deepEqual(compiled.errors, []); render = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))).toString('base64')}`)).render }
  return { component, render }
}
async function fixture(t, identity = { id: 71, username: 'm4-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false }) {
  const keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage', 'HTMLElement'], saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]), owned = [], calls = []
  const values = new Map(), storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} }), classes = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.HTMLElement = class {}; globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=m4-review', hidden: false, activeElement: null, documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classes(), setAttribute() {} }, body: { style: style(), classList: classes() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'), history: { replaceState() {} }, navigator: { userAgent: 'M4 component review' }, matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  const state = { identity, extra: null }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), method = options.method || 'GET'; calls.push({ url, method, options })
    if (state.extra) { const response = await state.extra(url, options); if (response) return response }
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/') return reply(state.identity || {}, state.identity ? 200 : 401)
    if (url === '/api/identity/csrf/') return reply({})
    if (url.startsWith('/api/conversation/history/')) return reply({ results: [], next_cursor: null })
    throw new Error(`Unexpected controlled request: ${method} ${url}`)
  }
  globalThis.EventSource = class { addEventListener() {} close() {} }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  async function mount(relative, props = {}) {
    const d = await definition(relative), reactiveProps = Vue.reactive(props), treeRef = Vue.shallowRef(); let state
    const component = { ...d.component, setup(p, context) { const instance = Vue.getCurrentInstance(); state = d.component.setup(p, context); return () => { treeRef.value = typeof state === 'function' ? state(instance.proxy, []) : d.render(Vue.proxyRefs(state), []); return null } } }
    const host = renderer.createApp({ setup: () => () => Vue.h(component, reactiveProps) }); host.mount({}); let alive = true
    const unmount = () => { if (alive) { alive = false; host.unmount(); treeRef.value = null } }; owned.push(unmount); await settle()
    return { tree: () => treeRef.value, props: reactiveProps, state: () => state, unmount }
  }
  t.after(async () => { for (const dispose of owned.reverse()) dispose(); await settle(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const app = await mount('./src/App.vue')
  return { app, calls, state, mount }
}

test('M4 actual App login waits for second factor and wires account management to the original identity', async t => {
  const f = await fixture(t, null), expiry = '2099-01-01T00:00:00Z'
  f.state.extra = url => url === '/api/identity/login/' ? reply({ mfa_required: true, expires_at: expiry }, 202)
    : url === '/api/identity/mfa/challenge/' ? (f.state.identity = { id: 71, username: 'm4-owner', role: 'admin', capabilities: [], conversation_mode: 'auto', must_change_password: false }, reply(f.state.identity)) : undefined
  let login = child(f.app, 'LoginExperience'); assert.ok(login)
  await invoke(login.props['onUpdate:username'], 'm4-owner'); await invoke(login.props['onUpdate:password'], 'synthetic-password')
  await invoke(login.props.onSubmit); await settle()
  assert.equal(f.app.state().isAuthenticated.value, false); assert.equal(f.app.state().loginTransitionActive.value, false)
  assert.equal(f.calls.filter(call => call.url.startsWith('/api/conversation/')).length, 0)
  login = child(f.app, 'LoginExperience'); assert.equal(login.props['mfa-required'], true)
  await invoke(login.props['onUpdate:factor'], 'synthetic-recovery-factor'); await invoke(login.props.onSubmit); await settle()
  const challenge = f.calls.find(call => call.url === '/api/identity/mfa/challenge/')
  assert.deepEqual(JSON.parse(challenge.options.body), { factor: 'synthetic-recovery-factor' }); assert.equal(challenge.options.credentials, 'same-origin')
  assert.equal(challenge.options.headers['X-CSRFToken'], 'm4-review'); assert.equal(f.app.state().isAuthenticated.value, true)
  await click(button(f.app, '我的：m4-owner')); await click(button(f.app, '个人设置'))
  const mfa = child(f.app, 'SelfMfaSettings'); assert.equal(mfa.props['owner-id'], 71)
  await invoke(mfa.props.onState, true); await settle(); assert.equal(button(f.app, '修改密码').props.disabled, false)
  assert.equal(child(f.app, 'SelfPasswordChange').props['mfa-enabled'], true)
  await click(button(f.app, '管理'))
  await click(button(f.app, '系统运维')); assert.equal(child(f.app, 'ManagementWorkspace').props.page, 'logs')
  await click(button(f.app, '容灾与备份')); assert.equal(child(f.app, 'BackupAdministration').props['owner-id'], 71)
  await click(button(f.app, '用户管理')); assert.equal(child(f.app, 'ManagementWorkspace').props.page, 'users')
  await click(button(f.app, '全部文件管理')); await click(button(f.app, '文件分配')); assert.equal(child(f.app, 'ManagementWorkspace').props.page, 'assignments')
  await click(button(f.app, '模型管理')); assert.ok(child(f.app, 'ModelConfigurationWorkbench'))
  await click(button(f.app, '组管理')); assert.equal(child(f.app, 'ManagementWorkspace').props.page, 'groups')
  assert.equal(button(f.app, '我提交的审批'), undefined, 'Approvals are retired')
  await click(button(f.app, '我的：m4-owner')); await click(button(f.app, '通知/提醒'))
  assert.ok(child(f.app, 'WorkspaceInbox'))
})

test('M4 actual MFA SFC confirms only once shows one-time codes and drops closed or old-owner replies', async t => {
  const f = await fixture(t), settings = { enabled: false, revision: 1, pending_expires_at: null }, codes = Array.from({ length: 10 }, (_, i) => String(i).padStart(32, 'A'))
  let pendingConfirm, pendingEnrollment
  f.state.extra = (url, options) => url === '/api/identity/mfa/' ? reply(settings)
    : url === '/api/identity/mfa/enroll/' ? pendingEnrollment?.promise || reply({ revision: 2, secret: 'ABCDEFGHIJKLMNOP', provisioning_uri: 'otpauth://totp/Synthetic', expires_at: '2099-01-01T00:00:00Z' })
      : url === '/api/identity/mfa/confirm/' ? pendingConfirm.promise : undefined
  const view = await f.mount('./src/features/identity/SelfMfaSettings.vue', { ownerId: 71, getCsrf: async () => ({ 'X-CSRFToken': 'm4-review' }) })
  await click(button(view, '启用二次验证')); await setInput(view, 'password', 'synthetic-current'); await submit(view); await settle()
  assert.match(text(view.tree()), /ABCDEFGHIJKLMNOP/)
  const codeInput = nodes(view.tree()).find(node => node.type === 'input' && node.props?.inputmode === 'numeric')
  await invoke(codeInput.props['onUpdate:modelValue'], '123456'); pendingConfirm = deferred()
  const write = submit(view); await settle(); await submit(view); await settle()
  assert.equal(f.calls.filter(call => call.url.endsWith('/confirm/')).length, 1)
  pendingConfirm.resolve(reply({ enabled: true, revision: 3, recovery_codes: codes })); await write; await settle()
  assert.match(text(view.tree()), /请妥善保存恢复码/); assert.ok(codes.every(code => text(view.tree()).includes(code)))
  await dismiss(view); assert.ok(codes.every(code => !text(view.tree()).includes(code)))
  await click(button(view, '重新绑定验证器')); await setInput(view, 'password', 'synthetic-current')
  const factor = nodes(view.tree()).find(node => node.type === 'input' && node.props?.autocomplete === 'one-time-code')
  await invoke(factor.props['onUpdate:modelValue'], 'synthetic-recovery'); pendingEnrollment = deferred()
  const late = submit(view); await settle(); await dismiss(view)
  pendingEnrollment.resolve(reply({ revision: 4, secret: 'QRSTUVWXABCDEFGH', provisioning_uri: 'otpauth://totp/Late', expires_at: '2099-01-01T00:00:00Z' })); await late; await settle()
  assert.doesNotMatch(text(view.tree()), /QRSTUVWXABCDEFGH/); assert.match(text(view.tree()), /结果需刷新确认/)
  const oldRead = deferred(); f.state.extra = url => url === '/api/identity/mfa/' ? oldRead.promise : undefined
  view.props.ownerId = 72; await settle(); view.unmount(); oldRead.resolve(reply({ private: 'old owner' }, 401)); await settle()
  assert.equal(f.app.state().isAuthenticated.value, true)
})

test('M4 actual admin user SFC makes explicit CAS writes and ignores a closed submission result', async t => {
  const f = await fixture(t), user = { id: 72, username: 'ordinary-user', display_name: '<img src=x>', active: true, deleted: false, revision: 7, role: 'user', can_create_group: false }
  let pending
  f.state.extra = url => url.startsWith('/api/management/users/') ? reply({ results: [user], limit: 30, offset: 0, has_next: false })
    : url === '/api/identity/users/72/state/' ? pending.promise : undefined
  const view = await f.mount('./src/features/administration/UsersLogsWorkspace.vue', { ownerId: 71, page: 'users', getCsrf: async () => ({ 'X-CSRFToken': 'm4-review' }) })
  assert.match(text(view.tree()), /<img src=x>/); assert.equal(nodes(view.tree()).some(node => node.type === 'img'), false)
  await click(button(view, '停用用户'))
  const reason = nodes(view.tree()).find(node => node.type === 'input' && node.props?.maxlength === '500')
  await invoke(reason.props['onUpdate:modelValue'], 'Synthetic explicit pause'); pending = deferred()
  const write = click(button(view, '确认执行')); await settle(); await dismiss(view)
  const request = f.calls.find(call => call.url === '/api/identity/users/72/state/')
  assert.deepEqual(JSON.parse(request.options.body), { active: false, expected_revision: 7, reason: 'Synthetic explicit pause' })
  assert.equal(request.options.headers['X-CSRFToken'], 'm4-review'); assert.equal(request.options.credentials, 'same-origin')
  pending.resolve(reply({ id: 72, revision: 8, active: false })); await write; await settle()
  assert.match(text(view.tree()), /提交结果待确认/); assert.equal(f.calls.filter(call => call.method === 'POST').length, 1)
  assert.ok(button(view, '停用用户').props.disabled)
})

test('M4 actual backup SFC saves disabled configuration probes and explicitly enables the current revision', async t => {
  const f = await fixture(t), expiry = '2099-01-01T00:00:00Z'
  const value = { revision: 1, enabled: false, state: 'disabled', configuration: { profile_id: 'synthetic', target_root: '/backup/old' },
    profiles: [{ id: 'synthetic', label: 'Synthetic offline target' }],
    source: { source_id: 'synthetic-source', database_engine: 'sqlite', paths: [], baseline_bytes: 1, ready: true, code: 'available' }, probe: null,
    schedule: { interval_seconds: 18000, next_due_at: null, current_attempt_id: null, last_local_at: null, last_remote_at: null, last_remote_recovery_point_at: null, recovery_point_age_seconds: null, last_failure_code: '' },
    readiness: { ready: false, code: 'probe_required', limitations: ['restore_not_verified'] } }
  const checks = ['source', 'connection', 'authentication', 'host_identity', 'destination', 'read_write', 'space', 'atomic_commit', 'sealing'].map(name => ({ name, status: 'passed', code: 'available' }))
  let pendingEnable
  f.state.extra = (url, options) => {
    if (url === '/api/management/backups/' && !options.method) return reply(structuredClone(value))
    if (url === '/api/management/backups/' && options.method === 'PUT') {
      Object.assign(value, { revision: 2, configuration: { profile_id: 'synthetic', target_root: '/backup/new' } }); return reply(structuredClone(value))
    }
    if (url === '/api/management/backups/probe/') {
      value.probe = { status: 'passed', checked_at: expiry, configuration_sha256: 'a'.repeat(64), checks, code: 'available' }; value.readiness.ready = true
      return reply(structuredClone(value))
    }
    if (url === '/api/management/backups/enabled/') return pendingEnable.promise
  }
  const view = await f.mount('./src/features/administration/BackupAdministration.vue', { ownerId: 71, getCsrf: async () => ({ 'X-CSRFToken': 'm4-review' }) })
  assert.equal(button(view, '开启五小时备份').props.disabled, true)
  const target = nodes(view.tree()).find(node => node.type === 'input' && node.props?.maxlength === '1024')
  await invoke(target.props['onUpdate:modelValue'], '/backup/new'); await settle(); await click(button(view, '保存禁用配置'))
  let reason = nodes(view.tree()).find(node => node.type === 'textarea'); await invoke(reason.props['onUpdate:modelValue'], 'Synthetic configuration change'); await submit(view); await settle()
  const save = f.calls.find(call => call.method === 'PUT'); assert.deepEqual(JSON.parse(save.options.body), { profile_id: 'synthetic', target_root: '/backup/new', expected_revision: 1, reason: 'Synthetic configuration change' })
  await click(button(view, '检测连接与存储位置')); assert.match(text(view.tree()), /本次检测通过，尚未生成或提交备份/)
  assert.equal(f.calls.some(call => call.url.endsWith('/enabled/')), false)
  await click(button(view, '开启五小时备份')); reason = nodes(view.tree()).find(node => node.type === 'textarea')
  await invoke(reason.props['onUpdate:modelValue'], 'Synthetic explicit enable'); pendingEnable = deferred()
  const write = submit(view); await settle(); await submit(view); await settle()
  assert.equal(f.calls.filter(call => call.url.endsWith('/enabled/')).length, 1)
  const enable = f.calls.find(call => call.url.endsWith('/enabled/')); assert.deepEqual(JSON.parse(enable.options.body), { enabled: true, expected_revision: 2, reason: 'Synthetic explicit enable' })
  assert.equal(enable.options.headers['X-CSRFToken'], 'm4-review'); assert.equal(enable.options.credentials, 'same-origin')
  pendingEnable.resolve(reply({ ...value, revision: 3, enabled: true, state: 'scheduled', schedule: { ...value.schedule, next_due_at: expiry } })); await write; await settle()
  assert.match(text(view.tree()), /尚不代表异地提交或恢复验证成功/); assert.ok(button(view, '关闭备份计划'))
})
