import { prepareAppBrowser, vnodeText, vnodeNodes } from './app-fixture.mjs'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { useUploadQueue } from '../src/features/uploads/useUploadQueue.ts'

// Actual SFC setup and compiled VNode events, following the accepted F1 tool.
// This is controlled fetch/storage/event validation, not a browser layout test.
const PART = 1024 * 1024
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate) }
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
const reply = (data = {}, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => structuredClone(data) })
const identity = (id = 71, mode = 'auto') => ({ id, username: `synthetic-${id}`, role: 'user', capabilities: [], conversation_mode: mode, must_change_password: false })
const childNodes = node => Array.isArray(node?.children) ? node.children : []
const nodes = vnodeNodes
const text = vnodeText
const name = node => String(node?.props?.['aria-label'] || text(node)).trim()
const button = node => node?.type === 'button' || node?.type?.name === 'ElButton'
const invoke = (handler, value) => Array.isArray(handler) ? Promise.all(handler.map(fn => fn(value))) : handler?.(value)
const focusProbe = () => ({ isConnected: true, calls: 0, focus() { this.calls++ } })
const click = (node, trigger = focusProbe()) => {
  assert.ok(node, 'Expected a real rendered actionable control'); assert.notEqual(node.props?.disabled, true)
  return invoke(node.props?.onClick, { currentTarget: trigger, target: trigger, preventDefault() {}, stopPropagation() {} })
}
async function until(predicate, message) {
  const deadline = Date.now() + 2500
  while (!predicate() && Date.now() < deadline) await settle()
  assert.ok(predicate(), message)
}
async function expectedFingerprint(file) {
  let manifest = `mcp-rag-upload-v1\n${file.size}\n${PART}\n`
  const hash = async value => Buffer.from(await crypto.subtle.digest('SHA-256', value)).toString('hex')
  for (let offset = 0; offset < file.size; offset += PART) manifest += await hash(await file.slice(offset, offset + PART).arrayBuffer()) + '\n'
  return 'sha256-parts-v1:' + await hash(new TextEncoder().encode(manifest))
}

let serial = 0
async function loadSfc(relative) {
  const url = new URL(relative, import.meta.url), id = `automatic-upload-review-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8'))
  const inline = Boolean(descriptor.scriptSetup)
  prepareAppBrowser()
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true }).content : descriptor.script.content
  source = source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm,
    (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`)
    .replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '')
    .replace(/from (['"])([^'"]+)\1/g, (all, quote, specifier) => `from '${specifier.startsWith('.')
      ? new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, url).href : import.meta.resolve(specifier)}'`)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// actual setup ${serial++}`).toString('base64')}`)).default
  let render
  if (!inline) {
    const compiled = compileTemplate({ source: descriptor.template.content, filename: relative, id,
      compilerOptions: { expressionPlugins: ['typescript'] } })
    assert.deepEqual(compiled.errors, [])
    const code = stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))
    render = (await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)).render
  }
  return { component, render }
}
function view(definition) {
  let tree, state
  const component = { ...definition.component, setup(props, context) {
    const instance = Vue.getCurrentInstance()
    state = definition.component.setup(props, context)
    return () => { tree = typeof state === 'function' ? state(instance.proxy, []) : definition.render(Vue.proxyRefs(state), []); return null }
  } }
  return { component, tree: () => tree, state: () => state }
}
function environment(t) {
  const keys = ['window', 'document', 'fetch', 'sessionStorage', 'EventSource']
  const saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]), owned = []
  t.after(async () => {
    for (const close of owned.reverse()) close()
    await settle()
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] }
  })
  return { owned }
}
function trackedTarget(extra = {}) {
  const target = Object.assign(new EventTarget(), extra), listeners = new Map()
  const add = target.addEventListener.bind(target), remove = target.removeEventListener.bind(target)
  target.addEventListener = (type, fn, options) => { (listeners.get(type) || (listeners.set(type, new Set()), listeners.get(type))).add(fn); add(type, fn, options) }
  target.removeEventListener = (type, fn, options) => { listeners.get(type)?.delete(fn); remove(type, fn, options) }
  target.listenerCount = (types = [...listeners.keys()]) => types.reduce((sum, type) => sum + (listeners.get(type)?.size || 0), 0)
  return target
}

async function fixture(env, options = {}) {
  const state = { identity: identity(), policy: { upload_scope: 'automatic', can_upload: true, max_file_bytes: 4 * PART,
    allowed_extensions: ['.txt', '.pdf'], reason_code: null }, protocol: 'automatic', hook: null, ...options }
  const stored = options.stored || new Map(), sessions = options.sessions || new Map(), tokens = options.tokens || new Map()
  const calls = [], errors = [], callbackVersions = []
  const timers = new Map(); let timerId = 0
  const doc = trackedTarget({ cookie: 'csrftoken=automatic-upload-csrf', hidden: false, activeElement: focusProbe() })
  const win = trackedTarget({ setTimeout: options.controlledTimers ? (callback, delay) => { const id = ++timerId; timers.set(id, { callback, delay }); return id } : setTimeout,
    clearTimeout: options.controlledTimers ? id => timers.delete(id) : clearTimeout, matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  globalThis.document = doc; globalThis.window = win
  globalThis.sessionStorage = { getItem: key => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, value), removeItem: key => stored.delete(key) }
  const snapshot = session => Object.fromEntries(['id', 'upload_id', 'owner_id', 'name', 'content_type', 'total_size', 'received_size',
    'source_fingerprint', 'status', 'error_code', 'routing_status', 'routing_revision', 'received_at', 'knowledge_base_id',
    'completed_version_id', 'staging_cleanup_pending', 'cleanup_error'].map(key => [key, session[key]]))
  const receipt = session => session.share_to_group_id ? { schema_version: 'group-share-v1', upload: snapshot(session), group_share: { group_id: session.share_to_group_id, status: session.share_status || 'pending', reason_code: '' } } : snapshot(session)
  const handle = async call => {
    const { url, method, parsed, options: request } = call
    if (url === '/api/identity/me/' || url === '/api/identity/login/') return reply(state.identity)
    if (url === '/api/identity/csrf/') return reply({})
    if (url === '/api/identity/logout/') return reply({}, 204)
    if (url === '/api/knowledge-bases/') return reply({ results: [{ id: 7, name: '原单库', project: 3 }] })
    if (parsed.pathname === '/api/conversation/history/') return reply({ results: [], next_cursor: null })
    if (parsed.pathname === '/api/documents/') return reply({ results: [], offset: 0, limit: 50, has_next: false })
    if (parsed.pathname === '/api/documents/upload-policy/') return reply(state.policy)
    if (parsed.pathname === '/api/uploads/progress/') return reply({ owner_id: state.identity.id, results: [], poll_required: false, has_next: false, next_before: null })
    if (parsed.pathname === '/api/documents/upload-sessions/' && method === 'POST') {
      const body = JSON.parse(request.body), owner = Number(request.headers['X-Upload-Owner']), token = request.headers['Idempotency-Key']
      assert.ok(Number.isSafeInteger(owner) && owner > 0); assert.match(token, /^[a-zA-Z0-9._-]{1,128}$/)
      assert.match(body.source_fingerprint, /^sha256-parts-v1:[a-f0-9]{64}$/)
      if (state.protocol === 'automatic') {
        assert.ok(Object.keys(body).every(key => ['name', 'total_size', 'content_type', 'source_fingerprint', 'client_token', 'share_to_group_id'].includes(key)), 'Automatic metadata must contain no scope/parser fields')
        if (Object.hasOwn(body, 'client_token')) assert.equal(body.client_token, token)
      } else { assert.equal(body.knowledge_base_id, 7); assert.deepEqual(body.process_overrides, {}) }
      const key = `${owner}:${state.protocol}:${token}`
      let session = sessions.get(tokens.get(key))
      const replayed = Boolean(session)
      if (!session) {
        const id = sessions.size + 101
        session = { id, upload_id: crypto.randomUUID(), owner_id: owner, name: body.name, content_type: body.content_type,
          total_size: body.total_size, received_size: 0, source_fingerprint: body.source_fingerprint,
          status: 'uploading', error_code: '', routing_status: state.protocol === 'automatic' ? 'pending' : '',
          routing_revision: 1, received_at: null, knowledge_base_id: state.protocol === 'automatic' ? null : 7,
          completed_version_id: null, staging_cleanup_pending: false, cleanup_error: '', bytes: [], process_overrides: body.process_overrides || {}, share_to_group_id: body.share_to_group_id }
        sessions.set(id, session); tokens.set(key, id)
      }
      return reply(state.protocol === 'automatic' ? receipt(session) : { id: session.id, upload_id: session.upload_id, received_size: session.received_size }, replayed ? 200 : 201)
    }
    const match = parsed.pathname.match(/^\/api\/documents\/upload-sessions\/(\d+)\/$/)
    if (match) {
      const session = sessions.get(Number(match[1])); assert.ok(session, 'Only an actually created session can be read')
      if (Number(request.headers?.['X-Upload-Owner']) !== session.owner_id) return reply({}, 404)
      if (method === 'PATCH') {
        assert.equal(request.headers['Content-Type'], 'application/octet-stream')
        assert.equal(Number(request.headers['Upload-Offset']), session.received_size)
        assert.ok(request.body instanceof Blob && request.body.size <= PART)
        const bytes = new Uint8Array(await request.body.arrayBuffer()); session.bytes.push(bytes)
        session.received_size += bytes.length
      } else if (method === 'POST') {
        assert.equal(session.received_size, session.total_size)
        assert.deepEqual(JSON.parse(request.body), state.protocol === 'automatic' ? {} : { process_overrides: {} })
        session.status = state.protocol === 'automatic' ? 'received' : 'finished'; session.routing_revision++
        session.received_at = '2026-10-22T10:00:00Z'
        if (state.protocol === 'scoped') session.completed_version_id = session.id + 1000
      } else if (method === 'DELETE') {
        if (session.status === 'finished') return reply({}, 409)
        session.status = 'cancelled'; session.routing_status = 'cancelled'; session.routing_revision++
      }
      return state.protocol === 'automatic' ? reply(receipt(session), method === 'POST' ? 202 : 200)
        : reply(method === 'POST' ? { id: session.completed_version_id, status: 'received' } : { ...session })
    }
    throw new assert.AssertionError({ message: `Unexpected controlled request: ${method} ${url}` })
  }
  globalThis.fetch = async (input, request = {}) => {
    const call = { url: String(input), method: request.method || 'GET', options: request, parsed: new URL(String(input), 'http://controlled.invalid') }
    calls.push(call)
    try { return state.hook ? await state.hook(call, () => handle(call)) : await handle(call) }
    catch (failure) { if (failure instanceof assert.AssertionError) errors.push(failure); throw failure }
  }
  globalThis.EventSource = class { addEventListener() {} close() {} }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const appView = view(await loadSfc('../src/App.vue')), host = renderer.createApp(appView.component); host.mount({})
  const definitions = new Map([['FileWorkspace', await loadSfc('../src/features/documents/FileWorkspace.vue')]])
  const children = new Map(); let disposed = false
  function bindRef(node, value) {
    for (const binding of Array.isArray(node.ref) ? node.ref : node.ref ? [node.ref] : []) {
      const target = binding.r
      if (typeof target === 'string' && Vue.isRef(appView.state()?.[target])) appView.state()[target].value = value
      else if (Vue.isRef(target)) target.value = value
      else if (typeof target === 'function') target(value, {})
    }
  }
  function syncChildren() {
    for (const [key, child] of children) {
      if (!nodes(appView.tree()).some(node => node.type?.__reviewStub === key && node.key === child.key)) {
        bindRef(child.node, null); child.host.unmount(); children.delete(key)
      }
    }
    for (const node of nodes(appView.tree())) {
      const key = node.type?.__reviewStub, definition = definitions.get(key)
      if (!definition) continue
      let child = children.get(key)
      if (!child) {
        const props = Vue.reactive({ ...node.props }), childView = view(definition)
        const childHost = renderer.createApp({ setup: () => () => Vue.h(childView.component, { ...props }) })
        const publicParent = childHost.mount({})
        // The wrapper's sole real child exposes defineExpose to the parent ref.
        const publicChild = childHost._instance.subTree.component?.exposed || publicParent
        child = { key: node.key, props, view: childView, host: childHost, public: publicChild, node }; children.set(key, child)
      } else {
        for (const prop of Object.keys(child.props)) if (!(prop in (node.props || {}))) delete child.props[prop]
        Object.assign(child.props, node.props); child.node = node
      }
      bindRef(node, child.public)
    }
  }
  const flush = async () => { for (let i = 0; i < 3; i++) { await settle(); syncChildren() }; await settle(); if (errors.length) throw errors[0] }
  const unmount = () => { if (disposed) return; disposed = true; for (const child of children.values()) child.host.unmount(); children.clear(); host.unmount() }
  env.owned.push(unmount)
  await flush()
  const f = { state, calls, stored, sessions, tokens, snapshot, callbackVersions, doc, win, flush, unmount, timers,
    app: appView.state(), tree: () => appView.tree(), filesTree: () => children.get('FileWorkspace')?.view.tree(),
    uploadTree: () => children.get('AutomaticUploadDialog')?.view.tree(),
    allText: () => [text(appView.tree()), ...[...children.values()].map(child => text(child.view.tree()))].join(' '),
    navigation: label => nodes(appView.tree()).find(node => button(node) && name(node) === label),
    uploads: () => calls.filter(call => call.parsed.pathname.startsWith('/api/documents/upload-sessions/')),
    writes: () => calls.filter(call => call.parsed.pathname.startsWith('/api/documents/upload-sessions/') && ['POST', 'PATCH', 'DELETE'].includes(call.method)),
    creates: () => calls.filter(call => call.url === '/api/documents/upload-sessions/' && call.method === 'POST'),
    lists: () => calls.filter(call => call.parsed.pathname === '/api/documents/'),
    async loadDialog() { definitions.set('AutomaticUploadDialog', await loadSfc('../src/features/uploads/AutomaticUploadDialog.vue')); await flush() },
    async openGroup(group) { await children.get('AutomaticUploadDialog').public.openForGroup(group); await flush() },
  }
  return f
}
async function bootstrap(env, options) {
  const f = await fixture(env, options)
  assert.equal(f.app.isAuthenticated.value, true); assert.equal(f.app.conversationMode.value, 'auto')
  assert.equal(f.app.authenticatedUserId.value, (options?.identity || identity()).id)
  assert.equal(f.calls.filter(call => call.url === '/api/knowledge-bases/').length, 0)
  await click(f.navigation('文件')); await f.flush()
  assert.ok(nodes(f.filesTree()).some(node => node.type === 'section' && node.props?.['aria-label'] === '我的文件'), 'Original real FileWorkspace must mount successfully')
  assert.equal(f.lists().length, 1); assert.match(f.allText(), /暂无可见文件/)
  return f
}
async function automatic(env, options) {
  const f = await bootstrap(env, options)
  assert.ok(nodes(f.filesTree()).find(node => button(node) && /上传文件/.test(name(node))), 'A valid auto FileWorkspace is missing the upload plus action')
  // Missing new-component imports are never used to manufacture a RED.
  await f.loadDialog()
  return f
}
const uploadButton = (f, pattern) => nodes(f.uploadTree()).find(node => button(node) && pattern.test(name(node)))
const plus = f => nodes(f.filesTree()).find(node => button(node) && /上传文件/.test(name(node)))
const dialog = f => nodes(f.uploadTree()).find(node => node.type === 'dialog' || ['dialog', 'alertdialog'].includes(node.props?.role))
async function open(f, trigger = focusProbe()) { await click(plus(f), trigger); await f.flush(); assert.ok(dialog(f), 'The actual App action must open the actual dialog'); return trigger }
function row(f, filename) {
  const found = nodes(f.uploadTree()).filter(node => ['article', 'li'].includes(node.type) && text(node).includes(filename))
    .sort((a, b) => nodes(a).length - nodes(b).length)[0]
  assert.ok(found, `Expected actual upload row ${filename}`); return found
}
const rowButton = (f, filename, pattern) => nodes(row(f, filename)).find(node => button(node) && pattern.test(name(node)))
async function choose(f, files, resume = false) {
  const input = nodes(f.uploadTree()).find(node => node.type === 'input' && node.props?.type === 'file'
    && (resume ? /重新|原文件|续传/.test(name(node)) : !/重新|原文件|续传/.test(name(node))))
  assert.ok(input, 'Use the actual compiled file input change handler')
  const result = invoke(input.props.onChange, { target: { files, value: 'synthetic-selected' } })
  await result; await f.flush()
}
const confirm = f => click(uploadButton(f, /确认上传|开始上传/))
async function reselect(f, filename, file) { await click(rowButton(f, filename, /重新|原文件|续传/)); await choose(f, [file], true) }
function dispatch(f, type, files = null, types = ['Files'], target = 'document') {
  const event = new Event(type, { bubbles: true, cancelable: true })
  if (files !== null) Object.defineProperty(event, 'dataTransfer', { value: { types, files, items: files.map(file => ({ kind: 'file', getAsFile: () => file })) } })
  if (type === 'keydown') Object.defineProperty(event, 'key', { value: 'Escape' })
  // Node EventTarget has no document/window parent chain. Preserve the normal
  // document-to-window propagation for the same real registered handlers.
  if (target === 'window') f.win.dispatchEvent(event)
  else {
    f.doc.dispatchEvent(event)
    if (event.bubbles && !event.cancelBubble) f.win.dispatchEvent(event)
  }
  return event
}
async function legacyPositive(env) {
  const f = await fixture(env, { identity: identity(72, 'single'), protocol: 'scoped' })
  assert.equal(f.app.conversationMode.value, 'single'); assert.equal(f.calls.filter(call => call.url === '/api/knowledge-bases/').length, 1)
  assert.equal(f.navigation('文件'), undefined)
  const completed = [], queue = useUploadQueue(async () => ({ 'X-CSRFToken': 'automatic-upload-csrf' }), entry => completed.push(entry.versionId))
  await queue.openScope(72, 7); const file = new File(['legacy original'], 'legacy.txt', { type: 'text/plain' })
  await queue.addFiles([file], 7)
  assert.equal(queue.entries.value[0].state, 'received'); assert.deepEqual(completed, [1101])
  assert.equal(JSON.parse(f.creates()[0].options.body).knowledge_base_id, 7)
  assert.deepEqual(JSON.parse(f.creates()[0].options.body).process_overrides, {})
  assert.ok(f.stored.has('mcp-rag:uploads:v1:72:7'), 'Old scoped persistence namespace remains usable')
  await queue.suspend(); f.unmount(); return f
}

if (process.argv.includes('--fixture-check')) {
  const cleanups = [], env = environment({ after: fn => cleanups.push(fn) })
  try { const f = await bootstrap(env); f.unmount(); await legacyPositive(env); console.log('Valid original auto FileWorkspace and real scoped queue fixture: PASS') }
  finally { for (const cleanup of cleanups.reverse()) await cleanup() }
} else {
  test('upload actions follow policy and queue state, and navigate only on request', async t => {
    const env = environment(t)
    const allowed = { upload_scope: 'automatic', can_upload: true, max_file_bytes: 1024, allowed_extensions: ['.txt'], reason_code: null }
    const f = await automatic(env, { policy: { ...allowed, can_upload: false, reason_code: 'no_upload_target' } })
    await open(f)
    assert.ok(!uploadButton(f, /刷新上传能力/), 'No persistent upload-capability refresh')
    assert.ok(uploadButton(f, /^重试$/), 'Policy retry belongs in the error state')
    assert.ok(!uploadButton(f, /确认上传/), 'Nothing to confirm before selecting files')
    f.state.policy = allowed
    await click(uploadButton(f, /^重试$/)); await f.flush()
    assert.ok(!uploadButton(f, /^重试$/), 'Successful policy removes the retry')
    await choose(f, [new File(['selected'], 'progress.txt', { type: 'text/plain' })])
    const footer = nodes(dialog(f)).find(node => node.type === 'footer')
    const scrolling = nodes(dialog(f)).find(node => node.props?.class === 'upload-content')
    assert.ok(footer && scrolling && !nodes(scrolling).includes(footer), 'Confirmation sits outside the scrolling content')
    assert.equal(f.writes().length, 0)
    await confirm(f); await f.flush()
    assert.ok(dialog(f)); assert.ok(!uploadButton(f, /确认上传/), 'Confirmation disappears after enqueue')
    const progressTab = () => nodes(f.filesTree()).find(node => node.props?.id === 'workspace-progress-tab')
    assert.equal(progressTab().props['aria-selected'], false)
    const writes = f.writes().length
    await click(uploadButton(f, /^前往处理进度$/)); await f.flush()
    assert.ok(!dialog(f), 'Open processing closes the drawer')
    assert.equal(progressTab().props['aria-selected'], true)
    assert.equal(f.writes().length, writes, 'Navigation cannot write or cancel the upload session')
  })
  test('legacy Word uploads preserve original bytes and metadata under the server policy', async t => {
    const env = environment(t)
    const policy = { upload_scope: 'automatic', can_upload: true, max_file_bytes: 1024,
      allowed_extensions: ['.doc', '.docx'], reason_code: null }
    const f = await automatic(env, { policy })
    await open(f)
    const formats = ['application/msword', '', 'application/octet-stream']
    const source = Uint8Array.from([0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1])
    const files = formats.map((type, index) => new File([source], `巡护方案-${index}.DOC`, { type }))
    await choose(f, files)
    assert.match(f.allText(), /支持 \.doc、\.docx/)
    assert.equal(f.writes().length, 0)
    await confirm(f); await f.flush()
    assert.deepEqual([...f.sessions.values()].map(session => ({
      name: session.name, contentType: session.content_type, status: session.status,
      bytes: Buffer.concat(session.bytes),
    })), files.map(file => ({ name: file.name, contentType: file.type, status: 'received', bytes: Buffer.from(source) })))
  })
  test('pending group receipt reads are bounded, rotate fairly, and abort on dialog close', async t => {
    const env = environment(t), f = await automatic(env, { controlledTimers: true })
    await f.openGroup({ id: 81, name: 'FAIR GROUP', is_system: false })
    await choose(f, Array.from({ length: 5 }, (_, index) => new File([`original ${index}`], `group-${index}.txt`, { type: 'text/plain' })))
    await confirm(f); await f.flush()
    for (const session of f.sessions.values()) Object.assign(session, { status: 'finished', routing_status: 'assigned', knowledge_base_id: 7, completed_version_id: session.id + 1000 })
    let phase = 0
    const reads = new Map(), held = deferred(); let hold = false, heldSignal
    f.state.hook = async (call, next) => {
      if (call.parsed.pathname === '/api/uploads/progress/') {
        phase++
        const before = Number(call.parsed.searchParams.get('before'))
        const results = [...f.sessions.values()].filter(session => session.id < before).sort((a, b) => b.id - a.id).map(session => ({ id: session.id, upload_id: session.upload_id, name: session.name, revision: 3, status: 'finished', routing_status: 'assigned', version_id: session.completed_version_id, version_generation: 1,
          received_bytes: session.total_size, total_bytes: session.total_size, received_percent: 100, progress_percent: 100, stage: 'qa_ready', terminal: true, qa_ready: true, reason_code: '', retry_action: 'none', chunk_count: 1, updated_at: '2026-11-03T00:00:00Z' }))
        return reply({ owner_id: 71, results, has_next: false, next_before: null })
      }
      if (call.method === 'GET' && /\/api\/documents\/upload-sessions\/\d+\/$/.test(call.parsed.pathname)) {
        if (phase) { const ids = reads.get(phase) || []; ids.push(Number(call.parsed.pathname.split('/')[4])); reads.set(phase, ids) }
        if (hold) { heldSignal = call.options.signal; await held.promise }
      }
      return next()
    }
    await click(rowButton(f, 'group-0.txt', /刷新上传状态/)); await f.flush()
    assert.equal(reads.get(1).length, 4)
    const first = new Set(reads.get(1)), phaseAfterTransition = phase
    const tick = async () => { const pending = [...f.timers].find(([, timer]) => timer.delay >= 4000 && timer.delay <= 30000); assert.ok(pending); f.timers.delete(pending[0]); pending[1].callback(); await f.flush() }
    await tick()
    assert.equal(reads.get(2).length, 4)
    assert.equal(new Set([...first, ...reads.get(2)]).size, 5, 'The fifth group share is read on the next round instead of starving')
    assert.equal(phase, phaseAfterTransition + 1, `Known five-session page stops after one projection read per stable round: ${JSON.stringify([...reads])}`)
    assert.match(f.allText(), /处理 99%/)
    hold = true; const ticking = tick(); await until(() => heldSignal, 'Receipt fetch must use the poll lifecycle signal')
    await invoke(dialog(f).props.onCancel, { preventDefault() {} }); await f.flush()
    assert.equal(heldSignal.aborted, true)
    held.resolve(); await ticking; await f.flush()
    assert.equal(f.timers.size, 0)
    assert.equal(f.calls.filter(call => call.method === 'POST' && call.parsed.pathname === '/api/documents/upload-sessions/').length, 5)
  })
  test('whole pipeline projection covers 100 received queue entries through bounded known-session pages', async t => {
    const env = environment(t), f = await automatic(env); await open(f)
    const files = Array.from({ length: 100 }, (_, index) => new File([`original ${index}`], `queue-${index}.txt`, { type: 'text/plain' }))
    await choose(f, files); await confirm(f); await f.flush()
    assert.equal(f.creates().length, 100)
    let reads = 0
    f.state.hook = (call, next) => {
      if (call.parsed.pathname !== '/api/uploads/progress/') return next()
      reads++
      const before = Number(call.parsed.searchParams.get('before'))
      assert.ok(Number.isSafeInteger(before)); assert.equal(call.parsed.searchParams.get('limit'), '50')
      const candidates = [...f.sessions.values()].filter(session => session.id < before).sort((a, b) => b.id - a.id)
      const results = candidates.slice(0, 50).map(session => ({ id: session.id, upload_id: session.upload_id, name: session.name, revision: 3, status: 'finished', routing_status: 'assigned',
        version_id: session.id + 1000, version_generation: 1, received_bytes: session.total_size, total_bytes: session.total_size, received_percent: 100, progress_percent: 100,
        stage: 'qa_ready', terminal: true, qa_ready: true, reason_code: '', retry_action: 'none', chunk_count: 1, updated_at: '2026-11-03T00:00:00Z', failed_pages: [] }))
      return reply({ owner_id: 71, results, poll_required: false, has_next: candidates.length > 50, next_before: candidates.length > 50 ? results.at(-1).id : null })
    }
    await click(rowButton(f, 'queue-0.txt', /刷新上传状态/)); await f.flush()
    assert.ok(reads >= 2 && reads <= 4, `Expected bounded pages, got ${reads}`)
    assert.match(f.allText(), /100 份文件处理完成（100%）/)
    assert.equal(nodes(f.uploadTree()).some(node => node.props?.class === 'upload-row upload-entry'), false)
    assert.equal(f.creates().length, 100, 'Reading completion never resubmits accepted originals')
  })
  test('automatic intake: actual plus, policy, confirm-only bytes,202 receipt and assigned refresh; old scoped positive', async t => {
    const env = environment(t), f = await automatic(env), trigger = await open(f)
    const policies = f.calls.filter(call => call.parsed.pathname === '/api/documents/upload-policy/')
    assert.ok(policies.length); assert.ok(policies.every(call => call.url === '/api/documents/upload-policy/'))
    assert.equal(nodes(f.uploadTree()).some(node => node.type === 'select'), false, 'No KB/group/parser/model selector')
    await choose(f, [new File(['bad'], 'bad.exe')]); assert.match(f.allText(), /格式|不允许|不支持|拒绝/)
    assert.equal(f.writes().length, 0)
    const remove = rowButton(f, 'bad.exe', /移除|删除待选/); await click(remove); await f.flush()
    const file = new File(['a'.repeat(PART) + 'actual tail'], 'pipeline.txt', { type: 'text/plain' })
    const originalSlice = file.slice.bind(file), readSizes = []
    file.arrayBuffer = () => { throw new Error('Whole-file buffer is not allowed by fixture') }
    file.slice = (start, end) => { readSizes.push(end - start); return originalSlice(start, end) }
    await choose(f, [file]); assert.match(f.allText(), /pipeline\.txt/); assert.equal(f.writes().length, 0)
    const gate = deferred(); let held
    f.state.hook = async (call, next) => { if (call.method === 'PATCH' && !held) { held = call; await gate.promise }; return next() }
    const sending = confirm(f); await until(() => held, 'Actual confirmation must start the original byte queue'); await f.flush()
    assert.equal(Number(held.options.headers['Upload-Offset']), 0)
    assert.doesNotMatch(text(row(f, file.name)), /100\s*%|已安全接收|已正式入库/)
    gate.resolve(); await sending; await f.flush()
    const session = [...f.sessions.values()][0]
    assert.equal(session.source_fingerprint, await expectedFingerprint(file)); assert.equal(session.owner_id, 71)
    assert.ok(readSizes.every(size => size <= PART)); assert.equal(f.creates().length, 1)
    assert.deepEqual(f.uploads().filter(call => call.method === 'PATCH').map(call => Number(call.options.headers['Upload-Offset'])), [0, PART])
    assert.deepEqual(Buffer.concat(session.bytes.map(bytes => Buffer.from(bytes))), Buffer.from('a'.repeat(PART) + 'actual tail'))
    for (const call of f.writes()) { assert.equal(call.options.credentials, 'same-origin'); assert.equal(call.options.headers['X-CSRFToken'], 'automatic-upload-csrf'); assert.equal(call.options.headers['X-Upload-Owner'], '71') }
    assert.match(text(row(f, file.name)), /已安全接收|已接收|等待.*归属/)
    assert.doesNotMatch(text(row(f, file.name)), /可检索|可问答|解析完成|索引完成|版本\s*#?101\b/)
    assert.equal(f.app.uploadStatus.value, ''); assert.equal(f.lists().length, 1, '202 is not a version completion callback')
    session.status = 'finished'; session.routing_status = 'assigned'; session.routing_revision++
    session.knowledge_base_id = 7; session.completed_version_id = 901
    await click(rowButton(f, file.name, /刷新.*状态|查询.*状态/)); await f.flush()
    assert.match(text(row(f, file.name)), /已接收，后台处理状态待确认/); assert.equal(f.lists().length, 2)
    assert.doesNotMatch(text(row(f, file.name)), /可检索|可问答|解析完成|索引完成/)
    // This fixture does not mount a native dialog; represent focus inside it.
    f.doc.activeElement = null
    await invoke(dialog(f).props.onCancel, { preventDefault() {} }); await f.flush(); assert.ok(trigger.calls > 0, 'Escape closing restores the actual trigger focus')
    f.unmount(); await legacyPositive(env)
    const denied = await automatic(env, { policy: { upload_scope: 'automatic', can_upload: false, max_file_bytes: 100, allowed_extensions: ['.txt'], reason_code: 'no_upload_target' } })
    await open(denied); await choose(denied, [new File(['no'], 'denied.txt')])
    const submit = uploadButton(denied, /确认上传|开始上传/); assert.ok(!submit || submit.props.disabled)
    assert.equal(denied.writes().length, 0); assert.match(denied.allText(), /不可|权限|目标|暂时|无法/)
  })

  test('automatic recovery: real fingerprint/token, server offset, lost responses, conflicts, cancellation and malformed receipts', async t => {
    const env = environment(t), f = await automatic(env); await open(f)
    const file = new File(['b'.repeat(PART) + 'tail'], 'resume.txt', { type: 'text/plain' }), gate = deferred(); let held
    f.state.hook = async (call, next) => { const response = await next(); if (call.method === 'PATCH' && !held) { held = call; await gate.promise }; return response }
    await choose(f, [file]); const sending = confirm(f); await until(() => held, 'Original byte transfer must begin'); await f.flush()
    await click(rowButton(f, file.name, /暂停/)); await f.flush(); assert.equal(held.options.signal.aborted, true)
    gate.resolve(); await sending; await f.flush(); assert.match(text(row(f, file.name)), /暂停/)
    const create = f.creates()[0], token = create.options.headers['Idempotency-Key'], fingerprint = JSON.parse(create.options.body).source_fingerprint
    assert.equal(fingerprint, await expectedFingerprint(file))
    const automaticKeys = [...f.stored.keys()]; assert.equal(automaticKeys.length, 1)
    assert.notEqual(automaticKeys[0], 'mcp-rag:uploads:v1:71:7'); assert.doesNotMatch([...f.stored.values()].join(' '), /csrftoken|automatic-upload-csrf|bbbbbbbbbb/)
    f.unmount()
    const recovered = await automatic(env, { stored: f.stored, sessions: f.sessions, tokens: f.tokens }); await open(recovered)
    assert.match(text(row(recovered, file.name)), /等待.*原文件|重新.*原文件|续传/)
    const before = recovered.writes().length
    await reselect(recovered, file.name, new File(['b'.repeat(PART) + 'evil'], file.name, { type: file.type }))
    assert.match(text(row(recovered, file.name)), /不一致|不匹配/); assert.equal(recovered.writes().length, before)
    await reselect(recovered, file.name, file); await recovered.flush()
    assert.match(text(row(recovered, file.name)), /已安全接收|已接收|等待.*归属/)
    assert.equal(recovered.creates().length, 0); assert.equal(recovered.sessions.size, 1)
    assert.deepEqual(recovered.uploads().filter(call => call.method === 'PATCH').map(call => Number(call.options.headers['Upload-Offset'])), [PART])
    assert.equal([...recovered.tokens.keys()][0].split(':').at(-1), token)
    let lost = false
    recovered.state.hook = async (call, next) => { const response = await next(); if (call.url === '/api/documents/upload-sessions/' && !lost) { lost = true; throw new TypeError('synthetic lost creation') }; return response }
    await choose(recovered, [new File(['lost create'], 'lost.txt', { type: 'text/plain' })]); await confirm(recovered); await recovered.flush()
    assert.match(text(row(recovered, 'lost.txt')), /已接收，等待后台处理/)
    assert.ok(!rowButton(recovered, 'lost.txt', /重试|继续/))
    const creates = recovered.creates(); assert.equal(creates.length, 2); assert.equal(creates[0].options.headers['Idempotency-Key'], creates[1].options.headers['Idempotency-Key'])
    assert.equal(recovered.sessions.size, 2)
    for (const status of [409, 429, 503, 403]) {
      const filename = `failure-${status}.txt`; let failed = false
      recovered.state.hook = async (call, next) => call.method === 'PATCH' && !failed
        ? (failed = true, reply({ detail: 'UNTRUSTED-PRIVATE-PATH', ...(status === 503 ? { code: 'resource_pressure_unavailable' } : {}) }, status)) : next()
      await choose(recovered, [new File(['failure source'], filename, { type: 'text/plain' })]); const count = recovered.creates().length
      await confirm(recovered); await recovered.flush()
      assert.equal(recovered.creates().length, count + 1); assert.doesNotMatch(text(row(recovered, filename)), /已接收，等待后台处理|已安全接收|已正式入库|已取消/)
      const session = [...recovered.sessions.values()].find(item => item.name === filename)
      assert.equal(recovered.uploads().filter(call => call.method === 'PATCH' && call.url.endsWith(`/${session.id}/`)).length, 1)
      assert.match(text(row(recovered, filename)), /失败|暂停|冲突|变化|确认|权限|不可用|重试/)
      assert.doesNotMatch(recovered.allText(), /UNTRUSTED-PRIVATE-PATH/)
      if (status === 409) assert.ok(recovered.uploads().some(call => call.method === 'GET' && call.url === recovered.uploads().findLast(item => item.method === 'PATCH').url), '409 reads authoritative state without automatic completion retry')
    }
    recovered.state.hook = null
    const cancelRow = 'failure-503.txt' // Cancellation remains an active-transfer action; accepted work is no longer cancellable here.
    recovered.state.hook = async (call, next) => call.method === 'DELETE' ? reply({}, 503) : next()
    await click(rowButton(recovered, cancelRow, /取消/)); await recovered.flush(); assert.match(text(row(recovered, cancelRow)), /取消未确认|取消失败|重试取消/)
    recovered.state.hook = async (call, next) => { const response = await next(); if (call.method !== 'DELETE') return response
      const data = await response.json(); data.staging_cleanup_pending = true; data.cleanup_error = 'cleanup_failed'; return reply(data) }
    await click(rowButton(recovered, cancelRow, /取消/)); await recovered.flush()
    assert.match(text(row(recovered, cancelRow)), /已取消/); assert.match(text(row(recovered, cancelRow)), /清理/)
    for (const mutation of ['owner', 'boolean_revision', 'unconfirmed']) {
      recovered.state.hook = async (call, next) => { const response = await next(); if (call.method !== 'POST' || call.url === '/api/documents/upload-sessions/') return response
        const data = await response.json()
        if (mutation === 'owner') data.owner_id = 999
        else if (mutation === 'boolean_revision') data.routing_revision = true
        else { data.status = 'uploading'; data.received_at = null }
        return reply(data, 202) }
      const filename = `malformed-${mutation}.txt`; await choose(recovered, [new File(['source'], filename, { type: 'text/plain' })]); await confirm(recovered); await recovered.flush()
      assert.doesNotMatch(text(row(recovered, filename)), /已安全接收|已正式入库|可问答/); assert.match(text(row(recovered, filename)), /失败|无效|不一致|不匹配|未确认|重试/)
    }
    recovered.unmount()
    const owner = await automatic(env, { identity: identity(82), stored: f.stored, sessions: f.sessions, tokens: f.tokens }); await open(owner)
    assert.doesNotMatch(owner.allText(), /resume\.txt|lost\.txt/); assert.equal(owner.uploads().length, 0)
    owner.unmount()
    const denied = await automatic(env, { stored: f.stored, sessions: f.sessions, tokens: f.tokens,
      hook: (call, next) => call.method === 'GET' && /^\/api\/documents\/upload-sessions\/\d+\/$/.test(call.url) ? reply({}, 403) : next() })
    await open(denied)
    assert.ok(denied.uploads().some(call => call.method === 'GET'), 'A real recovery read must receive the controlled403')
    assert.equal(nodes(row(denied, file.name)).some(node => button(node) && /重新选择原文件|继续上传|重试上传/.test(name(node))), false,
      'An existing row denied by recovery403 must not offer continuing the upload')
    assert.match(text(row(denied, file.name)), /权限|不可用/)
  })

  test('automatic upload starts before the next fingerprint, caps transfers at two and refills the first free slot', async t => {
    const env = environment(t), f = await fixture(env)
    const queue = useUploadQueue(async () => ({}), () => {}, 'automatic')
    env.owned.push(() => { void queue.suspend() })
    await queue.openScope(71, null)
    const files = ['A', 'B', 'C'].map(name => new File([name], name + '.txt'))
    const hashing = deferred(), first = deferred(), second = deferred()
    const slice = files[1].slice.bind(files[1])
    let readingSecond = false
    files[1].slice = (...args) => {
      const part = slice(...args)
      if (!readingSecond) {
        readingSecond = true
        const read = part.arrayBuffer.bind(part)
        part.arrayBuffer = async () => { await hashing.promise; return read() }
      }
      return part
    }
    const patches = []
    f.state.hook = async (call, next) => {
      if (call.method === 'PATCH') {
        patches.push(call.parsed.pathname)
        if (patches.length === 1) await first.promise
        else if (patches.length === 2) await second.promise
      }
      return next()
    }
    const target = { id: 20, name: '双路组', is_system: false, systemConfirmed: false }
    const batch = queue.addFiles(files, null, undefined, 'native', target)
    try {
      await until(() => readingSecond, 'second fingerprint started')
      await f.flush()
      assert.equal(patches.length, 1, 'first upload must not wait for the full batch fingerprint')
      hashing.resolve()
      await until(() => queue.entries.value[2]?.state === 'queued' && patches.length >= 2, 'two transfers and one queued')
      assert.equal(f.sessions.size, 2)
      second.resolve()
      await until(() => patches.length === 3 && queue.entries.value[2].state === 'received', 'a blocked first file must not stall the batch')
      assert.deepEqual(queue.entries.value.map(row => row.state), ['uploading', 'received', 'received'])
      const order = f.uploads().map(call => call.method + ' ' + call.parsed.pathname)
      assert.ok(order.indexOf('POST /api/documents/upload-sessions/102/') < order.indexOf('PATCH /api/documents/upload-sessions/103/'))
    } finally { hashing.resolve(); first.resolve(); second.resolve(); await batch }
    assert.ok(queue.entries.value.every(row => row.state === 'received' && row.groupShare?.group_id === target.id))
    assert.ok(f.uploads().every(call => call.parsed.search === '?projection=group-share-v1'))
    assert.deepEqual([...f.sessions.values()].map(row => Buffer.from(row.bytes[0]).toString()), ['A', 'B', 'C'])
  })

  test('parallel pause, cancellation and owner change only stop their own automatic requests', async t => {
    const env = environment(t), f = await fixture(env)
    const queue = useUploadQueue(async () => ({}), () => {}, 'automatic')
    env.owned.push(() => { void queue.suspend() })
    await queue.openScope(71, null)
    const hold = deferred(), requests = []
    f.state.hook = async (call, next) => {
      if (call.method === 'PATCH') {
        requests.push(call)
        await Promise.race([hold.promise, new Promise(resolve => call.options.signal.addEventListener('abort', resolve, { once: true }))])
        call.options.signal.throwIfAborted()
      }
      return next()
    }
    const batch = queue.addFiles(['A', 'B', 'C', 'D', 'E'].map(name => new File([name], name + '.txt')), null)
    try {
      await until(() => requests.length === 2, 'two active uploads')
      const [a, b] = queue.entries.value
      queue.pause(a.id)
      await until(() => requests.length === 3, 'paused transfer released one slot')
      assert.equal(a.state, 'paused')
      assert.deepEqual(requests.map(call => call.options.signal.aborted), [true, false, false])
      await queue.cancel(b.id)
      await until(() => requests.length === 4, 'cancelled transfer released one slot')
      assert.equal(b.state, 'cancelled')
      assert.deepEqual(requests.map(call => call.options.signal.aborted), [true, true, false, false])
      await queue.openScope(72, null)
      assert.ok(requests.every(call => call.options.signal.aborted))
    } finally { hold.resolve(); await batch }
    assert.deepEqual(queue.entries.value, [])
    assert.equal(f.creates().length, 4)
    assert.equal(f.uploads().filter(call => call.method === 'DELETE').length, 1)
    assert.ok([...f.sessions.values()].every(row => !row.received_size))
  })

  test('one upload can finish while another retries a lost part and a third loses permission', async t => {
    const env = environment(t), f = await fixture(env)
    const queue = useUploadQueue(async () => ({}), () => {}, 'automatic')
    env.owned.push(() => { void queue.suspend() })
    await queue.openScope(71, null)
    let lost = false
    const hold = deferred()
    f.state.hook = async (call, next) => {
      if (call.method === 'PATCH' && call.url.endsWith('/101/') && !lost) {
        await next(); lost = true; throw new TypeError('part response lost')
      }
      if (call.method === 'GET' && call.url.endsWith('/101/') && lost) await hold.promise
      if (call.method === 'PATCH' && call.url.endsWith('/103/')) return reply({}, 403)
      return next()
    }
    const batch = queue.addFiles(['a'.repeat(PART) + 'tail', 'B', 'C'].map((data, i) => new File([data], i + '.txt')), null)
    try {
      await until(() => queue.entries.value[2]?.blocked, 'another upload was denied independently')
      assert.deepEqual(queue.entries.value.map(row => row.state), ['uploading', 'received', 'failed'])
    } finally { hold.resolve(); await batch }
    assert.deepEqual(queue.entries.value.map(row => row.state), ['received', 'received', 'failed'])
    assert.equal(f.sessions.size, 3)
    assert.deepEqual(f.uploads().filter(call => call.method === 'PATCH' && call.url.endsWith('/101/'))
      .map(call => Number(call.options.headers['Upload-Offset'])), [0, PART])
    assert.equal(queue.canResume(queue.entries.value[2].id), false)
  })

  test('automatic retry rechecks committed bytes and final receipt with the original group projection', async t => {
    const env = environment(t), f = await fixture(env)
    const queue = useUploadQueue(async () => ({}), () => assert.fail('automatic intake is not scoped completion'), 'automatic')
    env.owned.push(() => { void queue.suspend() })
    await queue.openScope(71, null)
    const target = { id: 17, name: '共享组', is_system: false, systemConfirmed: false }
    let lost = false
    f.state.hook = async (call, next) => {
      const response = await next()
      if (call.method === 'PATCH' && !lost) { lost = true; throw new TypeError('connection reset') }
      if (call.method === 'POST' && call.parsed.pathname.endsWith('/101/')) {
        Object.assign(f.sessions.get(101), { status: 'finished', routing_status: 'assigned', routing_revision: 3,
          knowledge_base_id: 7, completed_version_id: 811 })
        return reply({}, 502)
      }
      return response
    }
    const file = new File(['a'.repeat(PART), 'tail'], 'shared.txt')
    await queue.addFiles([file], null, undefined, 'native', target)
    const entry = queue.entries.value[0]
    assert.equal(entry.state, 'assigned')
    assert.equal(entry.versionId, 811)
    assert.equal(entry.groupShare.group_id, target.id)
    assert.equal(entry.received, file.size)
    assert.equal(entry.error, '')
    assert.deepEqual(f.uploads().map(call => call.method), ['POST', 'GET', 'PATCH', 'GET', 'PATCH', 'POST', 'GET'])
    assert.deepEqual(f.uploads().filter(call => call.method === 'PATCH').map(call => Number(call.options.headers['Upload-Offset'])), [0, PART])
    assert.ok(f.uploads().every(call => call.parsed.search === '?projection=group-share-v1' && call.options.headers['X-Upload-Owner'] === '71'))
    assert.equal(f.sessions.size, 1)
  })

  test('automatic retry checks a lost 202 and only repeats a finalize still pending on the server', async t => {
    const env = environment(t), f = await fixture(env)
    const queue = useUploadQueue(async () => ({}), () => {}, 'automatic')
    env.owned.push(() => { void queue.suspend() })
    await queue.openScope(71, null)
    let posts = 0
    f.state.hook = async (call, next) => {
      if (call.method === 'POST' && call.url.endsWith('/101/')) {
        if (++posts === 1) return reply({}, 503)
        await next()
        throw new DOMException('upload timed out', 'TimeoutError')
      }
      return next()
    }
    await queue.addFiles([new File(['a'], 'lost-finish.txt')], null)
    const entry = queue.entries.value[0]
    assert.equal(entry.state, 'received')
    assert.equal(entry.versionId, null)
    assert.equal(queue.canResume(entry.id), false)
    assert.deepEqual(f.uploads().map(call => call.method), ['POST', 'GET', 'PATCH', 'POST', 'GET', 'POST', 'GET'])
  })

  test('recovery GET cannot continue after permission revocation, a model change or an invalid fingerprint', async t => {
    const env = environment(t), f = await fixture(env)
    const queue = useUploadQueue(async () => ({}), () => {}, 'automatic')
    env.owned.push(() => { void queue.suspend() })
    await queue.openScope(71, null)
    for (const reason of ['revoked', 'model_changed', 'mismatch']) {
      const before = f.uploads().length
      let interrupted = false
      f.state.hook = async (call, next) => {
        if (call.method === 'PATCH') { interrupted = true; return reply({}, 504) }
        if (call.method === 'GET' && interrupted && call.url.includes('/upload-sessions/')) {
          if (reason === 'revoked') return reply({}, 403)
          const data = await (await next()).json()
          if (reason === 'mismatch') data.source_fingerprint = 'sha256-parts-v1:' + '0'.repeat(64)
          else data.error_code = reason
          return reply(data)
        }
        return next()
      }
      await queue.addFiles([new File(['a'], reason + '.txt')], null)
      const entry = queue.entries.value.at(-1)
      assert.deepEqual(f.uploads().slice(before).map(call => call.method), ['POST', 'GET', 'PATCH', 'GET'])
      assert.equal(entry.state, reason === 'model_changed' ? 'rejected' : 'failed')
      if (reason !== 'mismatch') assert.equal(queue.canResume(entry.id), false)
    }
  })

  test('automatic resource pressure preserves a zero-byte session and resumes without a new reservation', async t => {
    const env = environment(t), f = await fixture(env)
    const queue = useUploadQueue(async () => ({ 'X-CSRFToken': 'automatic-upload-csrf' }), () => {}, 'automatic')
    env.owned.push(() => { void queue.suspend() })
    await queue.openScope(71, null)
    f.state.hook = (call, next) => call.method === 'PATCH'
      ? reply({ code: 'resource_pressure_paused', detail: 'UNTRUSTED-PRIVATE-PATH' }, 429) : next()
    const file = new File(['paused at admission'], 'pressure.pdf', { type: 'application/pdf' })
    await queue.addFiles([file], null)
    const entry = queue.entries.value[0]
    assert.equal(entry.state, 'paused'); assert.equal(entry.received, 0)
    assert.match(entry.error, /资源压力较高.*保留断点/)
    assert.doesNotMatch(entry.error, /UNTRUSTED-PRIVATE-PATH/)
    assert.equal(f.sessions.size, 1)
    f.state.hook = null
    await queue.resume(entry.id)
    assert.equal(entry.state, 'received'); assert.equal(entry.received, file.size)
    assert.equal(f.creates().length, 1)
    assert.deepEqual(f.uploads().filter(call => call.method === 'PATCH').map(call => Number(call.options.headers['Upload-Offset'])), [0, 0])
  })

  test('automatic finish consumes the rejected snapshot and shows the safe PDF reason instead of offering repeated transfer', async t => {
    const env = environment(t), f = await fixture(env)
    const queue = useUploadQueue(async () => ({ 'X-CSRFToken': 'automatic-upload-csrf' }), () => {}, 'automatic')
    env.owned.push(() => { void queue.suspend() })
    await queue.openScope(71, null)
    f.state.hook = (call, next) => {
      if (call.method === 'POST' && /upload-sessions\/\d+\/$/.test(call.url)) {
        const session = [...f.sessions.values()].find(row => call.url.endsWith(`/${row.id}/`))
        session.status = 'rejected'; session.routing_status = 'failed'; session.routing_revision++; session.error_code = 'pdf_encrypted'
        return reply({ detail: 'pdf_encrypted' }, 400)
      }
      return next()
    }
    await queue.addFiles([new File(['encrypted PDF fixture'], 'locked.pdf', { type: 'application/pdf' })], null)
    const entry = queue.entries.value[0]
    assert.equal(entry.state, 'rejected')
    assert.match(entry.error, /PDF.*密码/)
    assert.doesNotMatch(entry.error, /扫描服务不可用/)
    assert.equal(queue.canResume(entry.id), false)
    assert.equal(f.uploads().filter(call => call.method === 'POST' && /upload-sessions\/\d+\/$/.test(call.url)).length, 1)
  })

  test('global files lifecycle: actual listeners, pending-only drop, nested escape, same queue and late owner/unmount isolation', async t => {
    const env = environment(t), f = await automatic(env)
    const file = new File(['global source'], 'global.txt', { type: 'text/plain' })
    assert.ok(f.doc.listenerCount() + f.win.listenerCount() > 0, 'Global handlers must really be registered')
    const plain = dispatch(f, 'dragover', [], ['text/plain', 'text/uri-list']); await f.flush(); assert.equal(plain.defaultPrevented, false)
    dispatch(f, 'dragenter', [file]); dispatch(f, 'dragenter', [file]); await f.flush()
    assert.match(f.allText(), /拖|投放|松开/)
    dispatch(f, 'dragleave', [file]); await f.flush(); assert.match(f.allText(), /拖|投放|松开/)
    dispatch(f, 'keydown'); await f.flush(); assert.equal(nodes(f.uploadTree()).some(node => /投放区域|拖放遮罩/.test(name(node))), false)
    dispatch(f, 'dragenter', [file]); dispatch(f, 'blur', null, [], 'window'); await f.flush()
    const drop = dispatch(f, 'drop', [file]); await f.flush(); assert.equal(drop.defaultPrevented, true)
    assert.ok(dialog(f)); assert.match(f.allText(), /global\.txt/); assert.equal(f.writes().length, 0)
    const gate = deferred(); let held
    f.state.hook = async (call, next) => { if (call.method === 'PATCH' && !held) { held = call; await gate.promise }; return next() }
    const sending = confirm(f); await until(() => held, 'Dropped files must start only on actual confirmation'); await f.flush()
    const confirmAgain = uploadButton(f, /确认上传|开始上传/); if (confirmAgain && !confirmAgain.props.disabled) click(confirmAgain)
    await invoke(dialog(f).props.onCancel, { preventDefault() {} }); await f.flush()
    assert.equal(held.options.signal.aborted, false, 'Closing only the UI must preserve its mounted queue')
    assert.equal(f.uploads().filter(call => call.method === 'DELETE').length, 0)
    await click(f.navigation('新聊天')); await f.flush(); assert.equal(held.options.signal.aborted, false)
    await click(f.navigation('文件')); await f.flush(); await open(f)
    assert.match(f.allText(), /global\.txt/); assert.equal(f.creates().length, 1)
    await f.app.signOut(); await f.flush(); assert.equal(held.options.signal.aborted, true)
    assert.equal(f.doc.listenerCount(['dragenter', 'dragover', 'dragleave', 'drop']) + f.win.listenerCount(['drop']), 0, 'Upload handlers end at logout; mounted App shell listeners remain until unmount')
    assert.equal(dispatch(f, 'drop', [file]).defaultPrevented, false, 'A logged-out workspace cannot intercept upload drops')
    f.state.identity = identity(82); f.app.loginUsername.value = 'synthetic-82'; f.app.password.value = 'synthetic-password'
    await f.app.signIn(); await f.flush(); await click(f.navigation('文件')); await f.flush(); await open(f)
    gate.resolve(); await sending; await f.flush()
    assert.equal(f.app.authenticatedUserId.value, 82); assert.doesNotMatch(f.allText(), /global\.txt/)
    assert.equal(f.creates().length, 1); assert.equal(f.uploads().filter(call => call.method === 'POST' && call.url !== '/api/documents/upload-sessions/').length, 0)
    f.unmount(); await settle(); assert.equal(f.doc.listenerCount() + f.win.listenerCount(), 0)
    const after = dispatch(f, 'drop', [file]); assert.equal(after.defaultPrevented, false)
    assert.equal(f.writes().filter(call => call.method === 'DELETE').length, 0, 'Abort never invents successful server cancellation')
  })
}
