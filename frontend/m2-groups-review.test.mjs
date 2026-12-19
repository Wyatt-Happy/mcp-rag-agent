import { vnodeNodes, vnodeText } from './tests/app-fixture.mjs'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'

const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate) }
const nodes = vnodeNodes
const text = vnodeText
const buttons = tree => nodes(tree).filter(node => node.type === 'button')
const label = node => String(node?.props?.['aria-label'] || text(node)).trim()
const event = extra => ({ preventDefault() {}, stopPropagation() {}, ...extra })
const invoke = (handler, value) => Array.isArray(handler) ? Promise.all(handler.map(fn => fn(value))) : handler?.(value)
const disabled = node => node?.props?.disabled === true || node?.props?.disabled === ''
const reply = (data = {}, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
async function click(node) { assert.ok(node, 'Actual rendered action required'); assert.equal(disabled(node), false); await invoke(node.props?.onClick, event()); await settle() }
const find = (view, name) => buttons(view.tree()).find(node => label(node) === name)
const baseGroup = { id: 81, name: 'M2-GROUP', revision: 3, is_system: false, is_creator: true, allowed_actions: ['invite', 'manage_files'], qa_available: true, member_count: 3, file_count: 2 }
const file = (id, personal = true) => ({ id, document_id: id + 100, version_id: id + 200, name: `M2-FILE-${id}.txt`, status: 'searchable', hidden: false, admin_disabled: false, revision: 4, administrative_control_revision: 0, shared_by: 'M2-SHARER', shared_at: '2026-10-28T09:42:00+00:00', allowed_actions: personal ? [] : ['set_visibility', 'remove'], ...(personal ? { excluded: false, removed: false, personal_revision: 0 } : {}) })
let serial = 0
async function definition(relative) {
  const url = new URL(relative, import.meta.url), id = `m2-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8')), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true }).content : descriptor.script.content
  source = source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`)
    .replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '')
    .replace(/from (['"])([^'"]+)\1/g, (_, quote, specifier) => `from '${specifier.startsWith('.') ? new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, url).href : import.meta.resolve(specifier)}'`)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// ${serial++}`).toString('base64')}`)).default
  let render
  if (!inline) { const compiled = compileTemplate({ source: descriptor.template.content, filename: relative, id, compilerOptions: { expressionPlugins: ['typescript'] } }); assert.deepEqual(compiled.errors, []); render = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))).toString('base64')}`)).render }
  return { component, render }
}
function bindRef(view, node, target) {
  for (const binding of Array.isArray(node.ref) ? node.ref : node.ref ? [node.ref] : []) {
    if (Vue.isRef(binding.r)) binding.r.value = target
    else if (typeof binding.r === 'string' && Vue.isRef(view.state()?.[binding.r])) view.state()[binding.r].value = target
    else if (typeof binding.r === 'function') binding.r(target, {})
  }
}
async function fixture(t, controlledTimers = false) {
  const keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage', 'HTMLElement', 'location']
  const saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]), owned = [], calls = [], streams = []
  const values = new Map(), storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} }), classes = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.HTMLElement = class {}; globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=m2-review', hidden: false, activeElement: null, documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classes(), setAttribute() {} }, body: { style: style(), classList: classes() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  const timers = new Map(); let timerId = 0
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, setTimeout: controlledTimers ? (callback, delay) => { const id = ++timerId; timers.set(id, { callback, delay }); return id } : setTimeout,
    clearTimeout: controlledTimers ? id => timers.delete(id) : clearTimeout, localStorage: storage, location: new URL('http://localhost/'), history: { replaceState() {} }, navigator: { userAgent: 'M2 actual component review' }, matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  globalThis.location = globalThis.window.location
  const state = { group: { ...baseGroup }, shareStatus: 201, detail: null, member: null, remove: null, uploaded: null, share: 'pending' }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), method = options.method || 'GET', parsed = new URL(url, 'http://localhost'); calls.push({ url, method, options })
    if (parsed.pathname === '/api/installation/status/') return reply({ status: 'initialized' })
    if (parsed.pathname === '/api/identity/me/') return reply({ id: 71, username: 'm2-review-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false })
    if (parsed.pathname === '/api/identity/csrf/') return reply({})
    if (parsed.pathname === '/api/identity/logout/') return reply({}, 204)
    if (parsed.pathname === '/api/groups/creation-capability/') return reply({ can_create_group: true, revision: 1 })
    if (parsed.pathname === '/api/uploads/progress/') return reply({ owner_id: 71, results: state.progress ? [state.progress] : [], has_next: false, next_before: null })
    if (parsed.pathname === '/api/conversation/history/') return reply({ results: [], next_cursor: null })
    if (state.extra) { const response = await state.extra(url, options); if (response) return response }
    if (parsed.pathname === '/api/groups/') return reply({ results: [state.group], limit: 30, offset: 0, has_next: false })
    if (parsed.pathname === '/api/groups/81/') return state.detail ? state.detail(url, options) : reply(state.group)
    if (parsed.pathname === '/api/groups/81/memberships/') return state.member ? state.member(url, options) : reply({ results: [{ user_id: 71, display_name: 'M2 MEMBER', is_creator: true, allowed_actions: [] }], limit: 30, offset: 0, has_next: false })
    if (parsed.pathname === '/api/groups/81/share-candidates/') return reply({ results: [{ version_id: 301, document_id: 201, name: 'M2 OWN SOURCE' }], limit: 30, offset: 0, has_next: false })
    if (parsed.pathname === '/api/groups/81/files/' && method === 'GET') return reply({ results: [file(901, parsed.searchParams.get('view') === 'personal'), file(902, parsed.searchParams.get('view') === 'personal')], limit: 50, offset: 0, has_next: false })
    if (parsed.pathname === '/api/groups/81/files/' && method === 'POST') { if (state.shareStatus !== 201) return reply({ detail: 'UNTRUSTED-DETAIL' }, state.shareStatus); const expected = JSON.parse(options.body).expected_revision; state.group = { ...state.group, revision: expected + 1 }; return reply({ group_id: 81, group_revision: expected + 1, file: { id: 999, document_id: 201, version_id: 301, name: 'M2 OWN SOURCE', revision: 1 } }, 201) }
    if (/\/api\/groups\/81\/files\/\d+\/$/.test(parsed.pathname) && method === 'DELETE') return state.remove ? state.remove(url, options) : reply({}, 204)
    if (parsed.pathname.includes('/preview/')) return reply({ id: 1101, knowledge_base_id: 1, source_sha256: 'a'.repeat(64), name: 'M2-FILE-901.txt', version: 1, content_type: 'text/plain', preview_available: true, text: 'M2 TRUE PREVIEW', truncated: false })
    if (parsed.pathname === '/api/documents/upload-policy/') return reply({ upload_scope: 'automatic', can_upload: true, max_file_bytes: 1048576, allowed_extensions: ['.txt'], reason_code: null })
    if (parsed.pathname.startsWith('/api/documents/upload-sessions/')) {
      if (parsed.pathname.endsWith('/cancel-group-share/')) state.share = 'cancelled'
      else if (method === 'POST' && parsed.pathname === '/api/documents/upload-sessions/') { const body = JSON.parse(options.body); state.uploaded = { id: 61, upload_id: '11111111-1111-1111-1111-111111111111', owner_id: 71, name: body.name, content_type: body.content_type, total_size: body.total_size, received_size: 0, source_fingerprint: body.source_fingerprint, status: 'uploading', error_code: '', routing_status: 'pending', routing_revision: 1, received_at: null, knowledge_base_id: null, completed_version_id: null, staging_cleanup_pending: false, cleanup_error: '' } }
      else if (method === 'PATCH') state.uploaded = { ...state.uploaded, received_size: 3 }
      else if (method === 'POST') state.uploaded = { ...state.uploaded, status: 'received', routing_revision: 2, received_at: '2026-10-23T00:00:00Z' }
      assert.ok(state.uploaded)
      const status = method === 'POST' ? parsed.pathname === '/api/documents/upload-sessions/' ? 201 : parsed.pathname.endsWith('/cancel-group-share/') ? 200 : 202 : 200
      return reply({ schema_version: 'group-share-v1', upload: state.uploaded, group_share: { group_id: 81, status: state.share, reason_code: state.share === 'cancelled' ? 'user_cancelled' : '' } }, status)
    }
    throw new Error(`Unexpected controlled request: ${method} ${url}`)
  }
  globalThis.EventSource = class { constructor(url) { streams.push(url) } addEventListener() {} close() {} }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  async function mount(relative, props = {}) {
    const d = await definition(relative), reactiveProps = Vue.reactive(props), treeRef = Vue.shallowRef(); let state, exposed
    const component = { ...d.component, setup(p, context) { const instance = Vue.getCurrentInstance(); state = d.component.setup(p, { ...context, expose(value) { exposed = value; context.expose(value) } }); return () => { treeRef.value = typeof state === 'function' ? state(instance.proxy, []) : d.render(Vue.proxyRefs(state), []); return null } } }
    const host = renderer.createApp({ setup: () => () => Vue.h(component, reactiveProps) }); host.mount({}); let alive = true
    const unmount = () => { if (alive) { alive = false; host.unmount(); treeRef.value = null } }; owned.push(unmount); await settle()
    return { tree: () => treeRef.value, treeRef, props: reactiveProps, state: () => state, exposed: () => exposed, unmount }
  }
  async function attach(parent, name, path) {
    const child = () => nodes(parent.tree()).find(node => node.type?.__reviewStub === name); assert.ok(child(), `Actual parent must render ${name}`)
    const view = await mount(path, { ...child().props }); if (view.exposed()) bindRef(parent, child(), view.exposed())
    owned.push(Vue.watch(parent.treeRef, () => { const node = child(); if (!node) view.unmount(); else Object.assign(view.props, node.props) }, { flush: 'sync' }))
    return view
  }
  t.after(async () => { for (const dispose of owned.reverse()) dispose(); await settle(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const app = await mount('./src/App.vue'); assert.equal(app.state().isAuthenticated.value, true)
  await click(find(app, '项目组')); const groups = await attach(app, 'GroupWorkspace', './src/features/documents/GroupWorkspace.vue')
  assert.match(text(groups.tree()), /M2-GROUP/)
  return { app, groups, calls, streams, state, mount, attach, storage, timers }
}
async function groupUpload(f) {
  const upload = await f.attach(f.app, 'AutomaticUploadDialog', './src/features/uploads/AutomaticUploadDialog.vue')
  await click(buttons(f.groups.tree()).find(node => node.props?.title === 'M2-GROUP')); await click(find(f.groups, '上传并共享'))
  const share = await f.attach(f.groups, 'GroupFileShare', './src/features/documents/GroupFileShare.vue')
  await click(find(share, '选择本地文件上传并共享'))
  assert.match(text(upload.tree()), /目标组.*M2-GROUP/)
  const input = nodes(upload.tree()).find(node => node.type === 'input' && node.props?.['aria-label'] === '选择上传文件')
  await invoke(input.props.onChange, event({ target: { files: [new File(['abc'], 'm2.txt', { type: 'text/plain' })], value: 'file' } })); await settle()
  await click(find(upload, '确认上传'))
  return upload
}

test('M2 actual App group drawer reads personal files and restores the original preview without a run', async t => {
  const f = await fixture(t)
  await click(buttons(f.groups.tree()).find(node => node.props?.title === 'M2-GROUP'))
  assert.equal(find(f.groups, '资料 2')?.props['aria-pressed'], true)
  assert.equal(find(f.groups, '成员 3')?.props['aria-pressed'], false)
  await click(find(f.groups, '成员 3'))
  assert.match(text(f.groups.tree()), /M2 MEMBER/)
  assert.ok(find(f.groups, '邀请'))
  await click(find(f.groups, '资料 2'))
  assert.ok(buttons(f.groups.tree()).some(node => node.props?.title === 'M2-FILE-901.txt'))
  assert.equal(f.calls.some(call => call.url.includes('view=manage')), false)
  assert.equal(find(f.groups, '移出本组'), undefined)
  await click(buttons(f.groups.tree()).find(node => node.props?.title === 'M2-FILE-901.txt'))
  assert.equal(f.app.state().preview.value.text, 'M2 TRUE PREVIEW')
  assert.equal(nodes(f.groups.tree()).some(node => node.type === 'dialog'), false)
  const preview = nodes(f.app.tree()).find(node => node.type?.__reviewStub === 'DocumentPreviewPanel')
  await invoke(preview.props.onClose); await settle()
  assert.ok(nodes(f.groups.tree()).some(node => node.type === 'dialog'))
  assert.equal(f.calls.some(call => call.method !== 'GET'), false); assert.equal(f.streams.length, 0)
})

test('M2 original share and explicit group management use fresh CAS and preserve per-item failures', async t => {
  const f = await fixture(t); await click(buttons(f.groups.tree()).find(node => node.props?.title === 'M2-GROUP'))
  await click(find(f.groups, '上传并共享'))
  const share = await f.attach(f.groups, 'GroupFileShare', './src/features/documents/GroupFileShare.vue')
  f.state.group = { ...f.state.group, revision: 17 }
  await invoke(nodes(share.tree()).find(node => node.type === 'input' && node.props?.type === 'checkbox').props.onChange, event()); await settle()
  f.state.shareStatus = 409; await click(find(share, '共享所选（1）'))
  assert.match(text(share.tree()), /不会自动重试/); assert.doesNotMatch(text(share.tree()), /UNTRUSTED/)
  assert.equal(f.calls.filter(call => call.method === 'POST').length, 1, 'A conflict never automatically repeats the share')
  f.state.shareStatus = 201; f.state.group = { ...f.state.group, revision: 21 }
  await click(find(share, '共享所选（1）'))
  const posts = f.calls.filter(call => call.method === 'POST')
  assert.equal(posts.length, 2); assert.equal(JSON.parse(posts[1].options.body).expected_revision, 21)
  assert.equal(posts[1].options.headers['X-CSRFToken'], 'm2-review')
  await click(find(f.groups, '选择')); assert.ok(f.calls.some(call => call.url.includes('view=manage')))
  const selection = nodes(f.groups.tree()).find(node => node.type === 'input' && node.props?.['aria-label'] === '选择 M2-FILE-901.txt')
  await invoke(selection.props['onUpdate:modelValue'], [901, 902]); await settle()
  await click(find(f.groups, '移出本组（2）'))
  assert.equal(f.calls.some(call => call.method === 'DELETE'), false)
  f.state.remove = url => reply({}, url.includes('/901/') ? 204 : 409)
  await click(find(f.groups, '确认移出'))
  assert.match(text(f.groups.tree()), /已移出本组/); assert.match(text(f.groups.tree()), /版本已变化/)
  const removed = f.calls.filter(call => call.method === 'DELETE'); assert.equal(removed.length, 2)
  assert.ok(removed.every(call => /^\/api\/groups\/81\/files\/90[12]\/$/.test(call.url)))
  assert.equal(f.streams.length, 0)
})

test('M2 group local upload reuses actual queue and keeps 202 pending until explicit server share status', async t => {
  const f = await fixture(t)
  const upload = await groupUpload(f)
  const start = f.calls.find(call => call.method === 'POST' && call.url.startsWith('/api/documents/upload-sessions/?'))
  assert.ok(start, text(upload.tree())); assert.equal(JSON.parse(start.options.body).share_to_group_id, 81)
  assert.match(start.url, /projection=group-share-v1/)
  assert.match(text(upload.tree()), /等待正式版本合格后共享/)
  assert.doesNotMatch(text(upload.tree()), /已共享到目标组/)
  assert.match(text(upload.tree()), /处理 30%/, 'Receiving all bytes does not complete the pipeline')
  assert.equal(find(upload, '取消上传'), undefined, 'Accepted work does not offer an upload cancellation that is no longer active')
  const pendingReady = { id: 61, upload_id: f.state.uploaded.upload_id, name: 'm2.txt', revision: 2, status: 'finished', routing_status: 'assigned',
    version_id: 301, version_generation: 1, received_bytes: 3, total_bytes: 3, received_percent: 100, progress_percent: 100,
    stage: 'qa_ready', terminal: true, qa_ready: true, reason_code: '', retry_action: 'none', chunk_count: 5, updated_at: '2026-11-03T00:00:00Z', failed_pages: [] }
  f.state.progress = pendingReady; await click(find(upload, '刷新上传状态'))
  assert.match(text(upload.tree()), /可问答，项目组共享状态待确认/)
  assert.match(text(upload.tree()), /处理 99%/)
  assert.match(text(upload.tree()), /等待正式版本合格后共享/)
  assert.equal(find(upload, '取消上传'), undefined)
  assert.doesNotMatch(text(upload.tree()), /份文件处理完成/, 'QA readiness does not imply that a pending group share succeeded')
  f.state.progress = { ...pendingReady, stage: 'index_pending', qa_ready: false, terminal: false, progress_percent: 70 }
  await click(find(upload, '刷新上传状态'))
  await click(find(upload, '取消待处理共享'))
  const cancel = f.calls.filter(call => call.url.endsWith('/cancel-group-share/'))
  assert.equal(cancel.length, 1); assert.deepEqual(JSON.parse(cancel[0].options.body), {})
  assert.match(text(upload.tree()), /共享意图已取消/)
  const row = { id: 61, upload_id: f.state.uploaded.upload_id, name: 'm2.txt', revision: 2, status: 'finished', routing_status: 'assigned',
    version_id: 301, version_generation: 1, received_bytes: 3, total_bytes: 3, received_percent: 100, progress_percent: 70,
    stage: 'failed', terminal: true, qa_ready: false, reason_code: 'mineru_page_coverage_incomplete', retry_action: 'contact_administrator', chunk_count: 5, updated_at: '2026-11-03T00:00:00Z', failed_pages: [2] }
  f.state.progress = row
  await click(find(upload, '刷新上传状态'))
  assert.match(text(upload.tree()), /处理 70%/); assert.match(text(upload.tree()), /解析结果存在缺页/)
  f.state.progress = { ...row, progress_percent: 100 }
  await click(find(upload, '刷新上传状态'))
  assert.match(text(upload.tree()), /后台处理状态未确认/)
  assert.match(text(upload.tree()), /处理 70%/, 'An invalid premature 100 projection cannot replace the last verified state')
  f.state.progress = { ...row, stage: 'qa_ready', qa_ready: true, progress_percent: 100, reason_code: '', failed_pages: [] }
  await click(find(upload, '刷新上传状态'))
  assert.match(text(upload.tree()), /1 份文件处理完成（100%）/)
  assert.equal(find(upload, '刷新上传状态'), undefined)
  assert.equal(f.calls.some(call => call.url.includes('/runs/')), false)
  const delayed = deferred(); f.state.member = () => delayed.promise
  await click(buttons(f.groups.tree()).find(node => node.props?.title === 'M2-GROUP'))
  const dialog = nodes(f.groups.tree()).find(node => node.type === 'dialog')
  await invoke(dialog.props.onCancel, event()); delayed.resolve(reply({}, 401)); await settle()
  assert.equal(f.app.state().isAuthenticated.value, true)
})

test('group readiness stays at 99 until a real shared receipt arrives on the next poll; rejection remains a failure', async t => {
  for (const terminal of ['shared', 'rejected']) {
    const f = await fixture(t, true), upload = await groupUpload(f)
    f.state.uploaded = { ...f.state.uploaded, status: 'finished', routing_status: 'assigned', completed_version_id: 301, knowledge_base_id: 7 }
    f.state.progress = { id: 61, upload_id: f.state.uploaded.upload_id, name: 'm2.txt', revision: 2, status: 'finished', routing_status: 'assigned',
      version_id: 301, version_generation: 1, received_bytes: 3, total_bytes: 3, received_percent: 100, progress_percent: 100,
      stage: 'qa_ready', terminal: true, qa_ready: true, reason_code: '', retry_action: 'none', chunk_count: 5, updated_at: '2026-11-03T00:00:00Z', failed_pages: [] }
    await click(find(upload, '刷新上传状态'))
    assert.match(text(upload.tree()), /处理 99%/)
    const scheduled = [...f.timers].find(([, timer]) => timer.delay === 4000)
    assert.ok(scheduled, 'Pending group sharing keeps the real status poll active')
    f.state.share = terminal
    f.timers.delete(scheduled[0]); scheduled[1].callback(); await settle()
    if (terminal === 'shared') {
      assert.match(text(upload.tree()), /1 份文件处理完成（100%）/)
      assert.equal(find(upload, '刷新上传状态'), undefined)
    } else {
      assert.match(text(upload.tree()), /项目组共享未获准/); assert.match(text(upload.tree()), /处理 99%/)
      assert.doesNotMatch(text(upload.tree()), /份文件处理完成/)
    }
    assert.equal([...f.timers.values()].some(timer => timer.delay === 4000), false, 'A terminal sharing receipt stops automatic polling')
    assert.equal(f.calls.filter(call => call.method === 'POST' && call.url.startsWith('/api/documents/upload-sessions/?')).length, 1)
    f.app.unmount(); upload.unmount(); f.groups.unmount()
  }
})

test('group member removal uses capability and preflight CAS, selecting only this group files', async t => {
  const f = await fixture(t)
  const members = [
    { user_id: 71, display_name: 'OWNER', is_creator: true, allowed_actions: [] },
    { user_id: 72, display_name: 'MEMBER', is_creator: false, allowed_actions: ['remove_member'] },
  ]
  f.state.member = () => reply({ results: members, limit: 30, offset: 0, has_next: false })
  const preflight = { group_id: 81, group_revision: 9, member: { user_id: 72, display_name: 'MEMBER', revision: 6 },
    results: [{ id: 911, document_id: 31, version_id: 41, name: 'FIRST ORIGINAL.pdf', revision: 2 },
      { id: 912, document_id: 32, version_id: 42, name: 'SECOND ORIGINAL.pdf', revision: 3 }],
    total: 2, limit: 100, offset: 0, has_next: false }
  let rejected = false
  f.state.extra = (url, options) => {
    if (new URL(url, location.origin).pathname !== '/api/groups/81/memberships/72/removal/') return
    if (options.method === 'POST') return rejected ? reply({}, 409)
      : reply({ group_id: 81, group_revision: 10, user_id: 72, membership_revision: 7,
        removed_file_ids: JSON.parse(options.body).files.map(file => file.id), removed_file_count: JSON.parse(options.body).files.length,
        removed_files: JSON.parse(options.body).files.map(file => ({ id: file.id, revision: file.expected_revision + 1 })) })
    return reply(preflight)
  }
  await click(buttons(f.groups.tree()).find(node => node.props?.title === 'M2-GROUP'))
  await click(find(f.groups, '成员 3'))
  assert.equal(find(f.groups, '移除成员：OWNER'), undefined)
  await click(find(f.groups, '移除成员：MEMBER'))
  assert.deepEqual(nodes(f.groups.tree()).filter(node => node.type === 'input' && String(node.props?.['aria-label']).startsWith('移出本组：')).map(node => node.props['aria-label']), ['移出本组：FIRST ORIGINAL.pdf', '移出本组：SECOND ORIGINAL.pdf'])
  const input = nodes(f.groups.tree()).find(node => node.type === 'input' && node.props?.['aria-label'] === '移出本组：FIRST ORIGINAL.pdf')
  assert.ok(input)
  await invoke(input.props['onUpdate:modelValue'], [911]); await settle()
  await click(find(f.groups, '确认移除成员'))
  let posts = f.calls.filter(call => call.method === 'POST' && call.url.endsWith('/memberships/72/removal/'))
  assert.equal(posts.length, 1)
  assert.deepEqual(JSON.parse(posts[0].options.body), { expected_group_revision: 9, expected_membership_revision: 6,
    files: [{ id: 911, expected_revision: 2 }] })
  assert.equal(posts[0].options.credentials, 'same-origin')
  assert.equal(posts[0].options.headers['X-CSRFToken'], 'm2-review')
  assert.equal(f.calls.some(call => call.url.includes('private-deletion') || call.url.includes('moderation')), false)
  await click(find(f.groups, '移除成员：MEMBER'))
  rejected = true
  await click(find(f.groups, '确认移除成员'))
  assert.match(text(f.groups.tree()), /已变化.*重新读取/)
  assert.equal(disabled(find(f.groups, '确认移除成员')), true)
  posts = f.calls.filter(call => call.method === 'POST' && call.url.endsWith('/memberships/72/removal/'))
  assert.deepEqual(JSON.parse(posts.at(-1).options.body).files, [], 'No selection keeps every shared file')
  members[1].allowed_actions = []
  await click(buttons(f.groups.tree()).find(node => node.props?.title === 'M2-GROUP'))
  await click(find(f.groups, '成员 3'))
  assert.equal(find(f.groups, '移除成员：MEMBER'), undefined)
  assert.equal(f.streams.length, 0)
})

test('closing member confirmation isolates a late preflight and performs no mutation', async t => {
  const f = await fixture(t), delayed = deferred()
  f.state.member = () => reply({ results: [{ user_id: 72, display_name: 'LATE MEMBER', is_creator: false, allowed_actions: ['remove_member'] }], limit: 30, offset: 0, has_next: false })
  f.state.extra = url => url.includes('/memberships/72/removal/') ? delayed.promise : undefined
  await click(buttons(f.groups.tree()).find(node => node.props?.title === 'M2-GROUP'))
  await click(find(f.groups, '成员 3'))
  const action = find(f.groups, '移除成员：LATE MEMBER')
  const pending = invoke(action.props.onClick, event()); await settle()
  const confirmation = nodes(f.groups.tree()).find(node => node.type === 'dialog' && node.props?.['aria-label'] === '移除项目组成员')
  assert.ok(confirmation); await invoke(confirmation.props.onCancel, event())
  delayed.resolve(reply({}, 401)); await pending; await settle()
  assert.equal(nodes(f.groups.tree()).some(node => node.props?.['aria-label'] === '移除项目组成员'), false)
  assert.equal(f.app.state().isAuthenticated.value, true)
  assert.equal(f.calls.some(call => call.method !== 'GET'), false)
})

test('M2 actual group creation, invitation code and code join', async t => {
  const f = await fixture(t)
  const approval = (type, fields = {}) => ({ id: 411, approval_id: 411, type, status: 'pending', revision: 2, group_id: 81, applicant_id: 71, membership_clearance: null, notification_pending: false, target_summary: { group_id: 81, group_name: 'M2-GROUP' }, submitted_at: '2026-10-23T00:00:00Z', decided_at: null, decider_id: null, reason: '', decision_reason: '', allowed_actions: ['approve', 'reject'], ...fields })
  f.state.extra = (url, options) => {
    const path = new URL(url, location.origin).pathname, method = options.method || 'GET'
    if (path === '/api/groups/creation-candidates/') return reply({ results: [{ version_id: 301, document_id: 201, name: 'M2 CREATE SOURCE' }], limit: 30, offset: 0, has_next: false })
    if (path === '/api/groups/' && method === 'POST') {
      return reply({ group_id: 82, name: 'M2 NEW GROUP', creator_id: 71, sharing_clearance: 0, version_ids: [301], created_at: '2026-10-23T00:00:00Z', replayed: false }, 201)
    }
    if (path === '/api/groups/81/invitations/') return reply({ id: 321, group_id: 81, revision: 1, expires_at: '2026-10-24T00:00:00Z', max_uses: 1, uses: 0, revoked: false, invitation_token: 'M2_SHORT_TOKEN' }, 201)
    if (path === '/api/groups/81/join-requests/') return reply(approval('group_join', { status: 'approved', revision: 2, membership_clearance: 1, decided_at: '2026-10-23T01:00:00Z', decider_id: 71, allowed_actions: [] }), 202)
  }
  const getCsrf = async current => { assert.equal(current?.(), true); return { 'X-CSRFToken': 'm2-review' } }
  const input = async (view, type, value, index = 0) => { const node = nodes(view.tree()).filter(node => node.type === type)[index]; assert.ok(node); await invoke(node.props['onUpdate:modelValue'], value); await settle() }
  const creation = await f.mount('./src/features/documents/GroupCreationRequest.vue', { ownerId: 71, getCsrf })
  await click(find(creation, '创建组')); await input(creation, 'input', 'M2 NEW GROUP')
  await click(buttons(creation.tree()).find(node => node.props?.title === 'M2 CREATE SOURCE'))
  await click(buttons(creation.tree()).filter(node => label(node) === '创建组').at(-1))
  assert.match(text(creation.tree()), /组已创建/)
  const created = f.calls.find(call => call.url === '/api/groups/' && call.method === 'POST'), createBody = JSON.parse(created.options.body)
  assert.deepEqual(Object.keys(createBody).sort(), ['idempotency_key', 'name', 'reason', 'version_ids']); assert.equal(createBody.name, 'M2 NEW GROUP'); assert.deepEqual(createBody.version_ids, [301]); assert.match(createBody.idempotency_key, /^[a-f0-9]{48}$/)
  const membership = await f.mount('./src/features/documents/GroupMembershipActions.vue', { ownerId: 71, getCsrf })
  f.state.group = { ...baseGroup, revision: 19 }
  await membership.exposed().open('invite', baseGroup); await settle() // the code is issued on opening
  assert.deepEqual(JSON.parse(f.calls.find(call => call.url === '/api/groups/81/invitations/').options.body), { expected_revision: 19 })
  const values = nodes(membership.tree()).filter(node => node.type === 'input').map(node => node.props.value)
  assert.deepEqual(values, ['MCP.81.M2_SHORT_TOKEN', 'http://localhost/#group-invite=MCP.81.M2_SHORT_TOKEN'])
  await membership.exposed().open('join', null, 'MCP.81.M2_SHORT_TOKEN'); await settle()
  await invoke(nodes(membership.tree()).find(node => node.type === 'form').props.onSubmit, event()); await settle()
  assert.match(text(membership.tree()), /已加入该组/)
  const joined = JSON.parse(f.calls.find(call => call.url === '/api/groups/81/join-requests/').options.body)
  assert.equal(joined.invitation_token, 'M2_SHORT_TOKEN'); assert.match(joined.idempotency_key, /^[a-f0-9]{48}$/)
  assert.ok([created].every(call => call.options.credentials === 'same-origin' && call.options.headers['X-CSRFToken'] === 'm2-review'))
  assert.equal(f.streams.length, 0)
})
