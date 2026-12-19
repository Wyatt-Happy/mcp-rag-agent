import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { vnodeNodes, vnodeText, selectFixtureModel, fixtureModelChoice } from './tests/app-fixture.mjs'

const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate) }
const nodes = vnodeNodes
const text = vnodeText
const event = fields => ({ preventDefault() {}, stopPropagation() {}, ...fields })
const invoke = (fn, value) => Array.isArray(fn) ? Promise.all(fn.map(f => f(value))) : fn?.(value)
const button = (view, name) => nodes(view.tree()).find(node => node.type === 'button' && (node.props?.['aria-label'] || text(node)).trim() === name)
const disabled = node => node?.props?.disabled === true || node?.props?.disabled === ''
async function click(node) { assert.ok(node, 'Actual rendered action required'); assert.equal(disabled(node), false); await invoke(node.props?.onClick, event()); await settle() }
const reply = (data, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const stamp = '2026-12-08T00:00:00Z'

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
  const url = new URL(relative, import.meta.url), id = `multi-session-${serial++}`
  const { descriptor } = parse(await readFile(url, 'utf8'), { filename: fileURLToPath(url) }), inline = Boolean(descriptor.scriptSetup)
  let source = inline ? compileScript(descriptor, { id, inlineTemplate: true, fs: { fileExists: existsSync, readFile: path => readFileSync(path, 'utf8') } }).content : descriptor.script.content
  source = await linkedImports(source.replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`).replace(/^import ['"][^'"]*css['"]\s*;?$/gm, ''), url)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// ${serial++}`).toString('base64')}`)).default
  let render
  if (!inline) {
    const compiled = compileTemplate({ source: descriptor.template.content, filename: relative, id, compilerOptions: { expressionPlugins: ['typescript'] } })
    assert.deepEqual(compiled.errors, [])
    render = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))).toString('base64')}`)).render
  }
  return { component, render }
}

async function fixture(t, initialUrl = 'http://localhost/') {
  const keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage', 'HTMLElement']
  const saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)])
  const owned = [], calls = [], streams = []
  const localMap = new Map(), sessionMap = new Map()
  const makeStorage = map => ({ getItem: k => map.get(k) ?? null, setItem: (k, v) => map.set(k, String(v)), removeItem: k => map.delete(k) })
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} })
  const classes = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.HTMLElement = class {}
  globalThis.localStorage = makeStorage(localMap)
  globalThis.sessionStorage = makeStorage(sessionMap)
  globalThis.document = Object.assign(new EventTarget(), {
    cookie: 'csrftoken=multi-test', hidden: false, activeElement: null,
    documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classes(), setAttribute() {} },
    body: { style: style(), classList: classes() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
  })
  globalThis.window = Object.assign(new EventTarget(), {
    innerWidth: 1280, localStorage: globalThis.localStorage, location: new URL(initialUrl),
    history: { state: null, pushState(_s, _t, u) { globalThis.window.location = new URL(String(u), 'http://localhost/') }, replaceState(_s, _t, u) { globalThis.window.location = new URL(String(u), 'http://localhost/') } },
    navigator: { userAgent: 'Multi session test' }, matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  })
  const state = {
    nextCid: 601, nextRid: 701,
    sidebar: [{ id: 501, title: '会话501', created_at: stamp, last_activity_at: stamp, latest_run: { id: 700, status: 'completed' } }],
    runs: new Map([[700, { id: 700, status: 'completed', answer: 'OLD-501', citations: [], last_event_sequence: 2 }]]),
    histories: new Map([[501, { id: 501, results: [{ id: 700, status: 'completed', answer_visible: true, question: 'Q501', answer: 'OLD-501', citations: [] }], next_before: null }]]),
    extra: null,
  }
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input), method = options.method || 'GET'
    calls.push({ url, method, options })
    if (state.extra) { const r = await state.extra(url, options); if (r) return r }
    if (url === '/api/installation/status/') return reply({ status: 'initialized' })
    if (url === '/api/identity/me/') return reply({ id: 71, username: 'multi-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false })
    if (url === '/api/identity/csrf/') return reply({})
    if (url === '/api/identity/logout/') return reply({}, 204)
    if (url === '/api/conversation/history/' || url.startsWith('/api/conversation/history/?view=sidebar')) return reply({ results: state.sidebar, next_cursor: null })
    const scopeMatch = /^\/api\/conversation\/history\/(\d+)\/scope\/$/.exec(url)
    if (scopeMatch) return reply({ version: 'conversation-scope/v1', conversation_id: Number(scopeMatch[1]), conversation_revision: 1, project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'all' } })
    const histMatch = /^\/api\/conversation\/history\/(\d+)\/$/.exec(url)
    if (histMatch && method === 'GET') return reply(state.histories.get(Number(histMatch[1])) || { id: Number(histMatch[1]), results: [], next_before: null })
    if (url === '/api/conversation/runs/' && method === 'POST') {
      const body = JSON.parse(options.body)
      const cid = body.conversation_id ?? state.nextCid++
      const rid = state.nextRid++
      state.runs.set(rid, { id: rid, status: 'running', answer: '', citations: [], last_event_sequence: 1, stream_prefix: { answer: '', citations: [] } })
      if (!state.sidebar.some(item => item.id === cid)) {
        state.sidebar = [{ id: cid, title: body.question, created_at: stamp, last_activity_at: stamp, latest_run: { id: rid, status: 'running' } }, ...state.sidebar]
      }
      return reply({ id: rid, conversation_id: cid, scope_mode: 'auto', knowledge_base_id: null, status: 'queued' })
    }
    const runMatch = /^\/api\/conversation\/runs\/(\d+)\/$/.exec(url)
    if (runMatch && method === 'GET') return reply(state.runs.get(Number(runMatch[1])) || {}, state.runs.has(Number(runMatch[1])) ? 200 : 404)
    throw new Error(`Unexpected request: ${method} ${url}`)
  }
  globalThis.EventSource = class {
    constructor(url) { this.url = url; this.listeners = {}; this.closed = false; streams.push(this) }
    addEventListener(kind, fn) { this.listeners[kind] = fn }
    close() { this.closed = true }
    async emit(kind, payload, id) { await this.listeners[kind]?.({ data: JSON.stringify(payload), lastEventId: String(id) }); await settle() }
  }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  async function mount(relative, props = {}) {
    const d = await definition(relative), reactiveProps = Vue.reactive(props), treeRef = Vue.shallowRef(); let stateObj
    const component = { ...d.component, setup(p, context) { const instance = Vue.getCurrentInstance(); stateObj = d.component.setup(p, context); return () => { treeRef.value = typeof stateObj === 'function' ? stateObj(instance.proxy, []) : d.render(Vue.proxyRefs(stateObj), []); return null } } }
    const app = renderer.createApp({ setup: () => () => Vue.h(component, reactiveProps) }); app.mount({})
    let alive = true; const unmount = () => { if (alive) { alive = false; app.unmount(); treeRef.value = null } }; owned.push(unmount); await settle()
    return { tree: () => treeRef.value, state: () => stateObj, unmount }
  }
  t.after(async () => { for (const dispose of owned.reverse()) dispose(); await settle(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const app = await mount('./src/App.vue')
  selectFixtureModel(app.tree()); await settle()
  return { app, calls, streams, state, sessionMap, localMap, mount }
}

test('multi-session parallel: switching away parks active run in background without locking nav, highlights unread dot on finish and resumes SSE on return', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const f = await fixture(t)
  const s = f.app.state()

  // Session A starts running
  s.query.value = '问题A：读书会签到'; await s.ask(); await settle()
  assert.equal(s.conversationId.value, 601)
  assert.equal(s.runId.value, 701)
  const streamA = f.streams.at(-1)
  await streamA.emit('answer', { text: '部分回复A' }, 2)
  assert.equal(s.answer.value, '部分回复A')

  // Navigation buttons & New Chat must NOT be disabled while A runs
  assert.equal(disabled(button(f.app, '新聊天')), false)
  assert.equal(disabled(button(f.app, '文件')), false)

  // Switch to File section & open New Chat while A runs in background
  await click(button(f.app, '文件'))
  assert.equal(s.activeSection.value, 'files')
  assert.equal(streamA.closed, true, 'Background park closes SSE to preserve HTTP/1.1 connection slots')
  assert.equal(s.backgroundRuns.value[601]?.runId, 701)
  assert.equal(s.conversationBadgeStatus(601), 'running')

  // Open New Chat and launch Session B concurrently
  await click(button(f.app, '新聊天'))
  assert.equal(s.activeSection.value, 'search')
  assert.equal(s.conversationId.value, null)
  s.query.value = '问题B：储罐排放'; await s.ask(); await settle()
  assert.equal(s.conversationId.value, 602)
  assert.equal(s.runId.value, 702)
  assert.equal(s.conversationBadgeStatus(601), 'running')

  // While user views B, background poll checks A and sees it complete
  f.state.runs.set(701, { id: 701, status: 'completed', answer: '完整回复A', citations: [], last_event_sequence: 5 })
  f.state.histories.set(501, f.state.histories.get(501))
  f.state.histories.set(601, { id: 601, results: [{ id: 701, status: 'completed', answer_visible: true, question: '问题A：读书会签到', answer: '完整回复A', citations: [] }], next_before: null })
  t.mock.timers.tick(3500); await settle()
  assert.equal(s.backgroundRuns.value[601], undefined)
  assert.equal(s.conversationBadgeStatus(601), 'unread')

  // Switch back to 601: clears unread and fetches authoritative history
  await s.loadHistory(601); await settle()
  assert.equal(s.conversationBadgeStatus(601), '')
  assert.equal(s.historyTurns.value[0]?.answer, '完整回复A')

  // Switch back to B (still running): restores cached stream & reconnects SSE with after cursor
  f.state.runs.set(702, { id: 702, status: 'running', answer: '', citations: [], last_event_sequence: 1, stream_prefix: { answer: '片段B', citations: [] } })
  await s.loadHistory(602); await settle()
  assert.equal(s.runId.value, 702)
  assert.ok(f.streams.at(-1).url.includes('run_id=702'))

  // Same session cannot create a second concurrent run while active
  const runCountBefore = f.calls.filter(c => c.url === '/api/conversation/runs/' && c.method === 'POST').length
  s.query.value = '同会话插队问题'; await s.ask(); await settle()
  assert.equal(f.calls.filter(c => c.url === '/api/conversation/runs/' && c.method === 'POST').length, runCountBefore)

  // HTTP 429 on a new session shows gentle rate/concurrency limit message without breaking B
  await click(button(f.app, '新聊天'))
  f.state.extra = url => url === '/api/conversation/runs/' ? reply({ detail: 'too_many_runs' }, 429) : undefined
  s.query.value = '触发并发上限'; await s.ask(); await settle()
  assert.match(s.error.value, /并行问答已达上限|请求过快/)
  f.state.extra = null

  // Logout clears session pool, drafts and background timers cleanly
  s.query.value = '未发送草稿'
  await settle()
  assert.equal(f.sessionMap.get('mra.workspace.drafts.v1.71') !== undefined, true)
  await s.signOut(); await settle()
  assert.equal(s.isAuthenticated.value, false)
  assert.equal(Object.keys(s.backgroundRuns.value).length, 0)
  assert.equal(f.sessionMap.size, 0)
})

const report = (seq, label) => ({ action_id: `report:${seq}`, kind: 'narration',
  role: 'document', label, status: 'completed' })

test('a parked task restores only its draft until a fresh authorized prefix, including after a network failure', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const f = await fixture(t), s = f.app.state()
  s.query.value = '多步任务'; await s.ask(); await settle()
  const first = f.streams.at(-1)
  const task = { task_id: 1, title: '原任务', question: '原任务', intent: 'retrieve', status: 'running' }
  await first.emit('task', { ...task, status: 'pending' }, 1)
  await first.emit('task', task, 2)
  await first.emit('activity', report(3, '旧进度'), 3)
  await first.emit('business_tool', { task_id: 1, tool: 'assets.lookup', status: 'ok' }, 4)
  await first.emit('step', { task_id: 1, step_id: 'answer_generation', elapsed_ms: 0, status: 'started' }, 5)
  await first.emit('reasoning', { task_id: 1, step_id: 'answer_generation', status: 'delta', text: '旧推理' }, 6)
  await first.emit('answer', { task_id: 1, text: '旧片段' }, 7)
  await first.emit('citation', { task_id: 1, citations: [{ version_id: 99 }] }, 8)
  assert.equal(s.runSteps.value[0].reasoningStatus, 'streaming')
  assert.equal(s.runActivities.value.length, 2)
  assert.equal(s.answer.value, '旧片段')
  assert.equal(s.runTasks.value[0].citations[0].version_id, 99)
  s.query.value = '未提交草稿'; await settle()
  await click(button(f.app, '新聊天'))
  const pending = Promise.withResolvers()
  f.state.extra = url => url === '/api/conversation/runs/701/' ? pending.promise : undefined
  await s.loadHistory(601); await settle()
  const assertWaiting = () => {
    assert.equal(s.query.value, '未提交草稿')
    assert.equal(s.answer.value, '')
    assert.deepEqual(s.citations.value, [])
    assert.deepEqual(s.runTasks.value, [])
    assert.deepEqual(s.runActivities.value, [])
    assert.deepEqual(s.runSteps.value, [])
    assert.equal(f.streams.length, 1)
    assert.equal(s.runPending.value, true)
  }
  assertWaiting()
  pending.reject(new TypeError('offline')); await settle()
  assert.equal(s.runStatus.value, 'disconnected')
  assertWaiting()
  const current = report(9, '新进度')
  f.state.extra = null
  f.state.runs.set(701, { id: 701, status: 'running', answer: '', citations: [], tasks: [task], last_event_sequence: 10,
    stream_prefix: { answer: '新前缀', citations: [], task_id: 1 },
    artifacts: { steps: [], comparison: null, reasoning_deferred: false, activities: [current] } })
  t.mock.timers.tick(1500); await settle()
  assert.match(f.streams.at(-1).url, /run_id=701&after=10$/)
  assert.deepEqual(s.runActivities.value, [current])
  assert.equal(s.taskReplies.value[0].stream.text.value, '新前缀')
  await first.emit('answer', { task_id: 1, text: '旧连接迟到' }, 11)
  await f.streams.at(-1).emit('answer', { task_id: 1, text: '重复' }, 10)
  await f.streams.at(-1).emit('answer', { task_id: 1, text: '后续' }, 11)
  assert.equal(s.answer.value, '新前缀后续')
  assert.equal(s.query.value, '未提交草稿')
})

test('an active run without narration never restores private tool output or clarification before permission review', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const f = await fixture(t), s = f.app.state()
  s.query.value = '普通任务'; await s.ask(); await settle()
  const pending = { schema_version: 1, kind: 'missing_condition', request_id: '00000000-0000-4000-8000-000000000001',
    revision: 1, question: '旧澄清', options: [], selection_min: 0, selection_max: 0, expires_at: stamp }
  f.state.runs.set(701, { id: 701, status: 'awaiting_input', answer: '部分结果', citations: [], last_event_sequence: 4,
    pending_clarification: pending, clarification_reply: '旧补充', stream_prefix: null,
    artifacts: { steps: [], comparison: null, reasoning_deferred: false, activities: [
      { action_id: 'bt:1:3', kind: 'mcp', role: 'mcp', task_id: 1, tool_name: 'assets.lookup',
        label: '已取得回执', status: 'completed' },
    ] } })
  await f.streams.at(-1).emit('clarification', pending, 4)
  assert.equal(s.pendingClarification.value?.question, '旧澄清')
  assert.equal(s.answer.value, '部分结果')
  assert.equal(s.runActivities.value.length, 1)
  await click(button(f.app, '新聊天'))
  const access = Promise.withResolvers()
  f.state.extra = url => url === '/api/conversation/runs/701/' ? access.promise : undefined
  await s.loadHistory(601); await settle()
  const assertHidden = () => {
    assert.equal(s.pendingClarification.value, null)
    assert.equal(s.clarificationReply.value, '')
    assert.equal(s.answer.value, '')
    assert.deepEqual(s.runActivities.value, [])
  }
  assertHidden()
  access.resolve(reply({ id: 701, status: 'awaiting_input', answer: '', citations: [], last_event_sequence: 4,
    content_available: false, pending_clarification: null, stream_prefix: null }))
  await settle()
  assertHidden()
  assert.equal(s.runStatus.value, 'unknown')
  t.mock.timers.tick(10000); await settle()
  assert.equal(f.streams.length, 1)
})

test('earlier turns are never replayed from cache and a history outage still resumes the authorized current run', async t => {
  const f = await fixture(t), s = f.app.state()
  s.query.value = '第一轮'; await s.ask(); await settle()
  await f.streams.at(-1).emit('complete', { answer: '旧业务内容', citations: [] }, 1)
  s.query.value = '第二轮'; await s.ask(); await settle()
  assert.equal(s.historyTurns.value[0].answer, '旧业务内容')
  s.query.value = '未发送草稿'; await settle()
  await click(button(f.app, '新聊天'))
  const access = Promise.withResolvers()
  f.state.extra = url => url === '/api/conversation/history/601/' ? access.promise : undefined
  const loading = s.loadHistory(601); await settle()
  assert.deepEqual(s.historyTurns.value, [])
  assert.equal(s.query.value, '未发送草稿')
  s.query.value = '等待期间修改的草稿'; await settle()
  access.resolve(reply({}, 503)); await loading; await settle()
  assert.deepEqual(s.historyTurns.value, [])
  assert.equal(s.query.value, '等待期间修改的草稿')
  assert.match(f.streams.at(-1).url, /run_id=702&after=1$/)
  assert.equal(f.streams.at(-1).closed, false)

  // On the next opening the failed history read is still outstanding.
  await click(button(f.app, '新聊天'))
  const pending = Promise.withResolvers()
  f.state.extra = url => url === '/api/conversation/history/601/' ? pending.promise : undefined
  const retry = s.loadHistory(601); await settle()
  assert.equal(f.calls.filter(item => item.url === '/api/conversation/history/601/').length, 2)
  await click(button(f.app, '新聊天'))
  assert.equal(s.backgroundRuns.value[601]?.runId, 702)
  pending.resolve(reply({ id: 601, next_before: null, results: [
    { id: 701, status: 'completed', answer_visible: true, answer: '迟到的答复', question: '第一轮', citations: [] },
  ] }))
  await retry; await settle()
  assert.deepEqual(s.historyTurns.value, [])
  const previousCalls = f.calls.length
  f.state.extra = url => url === '/api/conversation/history/601/' ? reply({}, 403) : undefined
  await s.loadHistory(601); await settle()
  assert.equal(s.query.value, '等待期间修改的草稿')
  assert.deepEqual(s.historyTurns.value, [])
  assert.equal(s.answer.value, '')
  assert.match(s.error.value, /撤销/)
  assert.equal(f.calls.slice(previousCalls).some(item => item.url === '/api/conversation/runs/702/'), false)
})

test('switching active sessions hides cached reports until refreshed and ignores stale polls', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const f = await fixture(t), s = f.app.state()
  s.query.value = '汇报隔离'; await s.ask(); await settle()
  const stream = f.streams.at(-1)
  await stream.emit('activity', report(2, '上轮汇报'), 2)
  await click(button(f.app, '新聊天'))
  const requests = []
  f.state.extra = url => url === '/api/conversation/runs/701/'
    ? new Promise(resolve => requests.push(resolve)) : undefined
  t.mock.timers.tick(3500); await settle()
  assert.equal(requests.length, 1)
  await s.loadHistory(601); await settle()
  assert.equal(requests.length, 2)
  assert.deepEqual(s.runActivities.value, [])
  const current = report(3, '已复核进度')
  requests[1](reply({ ...f.state.runs.get(701), last_event_sequence: 3,
    artifacts: { steps: [], comparison: null, reasoning_deferred: false, activities: [current] } }))
  await settle()
  assert.deepEqual(s.runActivities.value, [current])
  await stream.emit('activity', report(4, '关闭后迟到'), 4)
  assert.deepEqual(s.runActivities.value, [current])
  await click(button(f.app, '新聊天'))
  requests[0](reply({ ...f.state.runs.get(701), status: 'completed', last_event_sequence: 2 }))
  await settle()
  assert.equal(s.backgroundRuns.value[601]?.lastEvent, 3)
  assert.deepEqual(s.runActivities.value, [])
  assert.doesNotMatch(JSON.stringify([...f.sessionMap]), /上轮汇报|已复核进度|关闭后迟到/)
})

test('browser Back, personal shortcuts and management return recheck the same parked conversation', async t => {
  const f = await fixture(t), s = f.app.state()
  s.authenticatedRole.value = 'admin'
  s.query.value = '同一个会话'; await s.ask(); await settle()
  const routes = [
    ['files', () => {
      window.location = new URL('http://localhost/chat/601')
      window.dispatchEvent(new Event('popstate'))
    }],
    ['settings', () => window.dispatchEvent(Object.assign(new Event('keydown'), { key: 'k', ctrlKey: true }))],
    ['manage', () => s.returnFromManagement()],
  ]
  for (const [index, [section, goBack]] of routes.entries()) {
    const previous = f.streams.at(-1), seq = index * 3 + 2
    await previous.emit('activity', report(seq, '旧进度'), seq)
    await previous.emit('answer', { text: '旧正文' }, seq + 1)
    assert.equal(s.runActivities.value.length, 1)
    s.selectWorkspaceSection(section); await settle()
    assert.equal(previous.closed, true)
    assert.equal(s.activeSection.value, section)
    const access = Promise.withResolvers()
    f.state.extra = url => url === '/api/conversation/runs/701/' ? access.promise : undefined
    goBack(); await settle()
    assert.equal(s.activeSection.value, 'search')
    assert.deepEqual(s.runActivities.value, [])
    assert.equal(s.answer.value, '')
    assert.equal(s.recovering.value, true)
    access.resolve(reply({ ...f.state.runs.get(701), last_event_sequence: seq + 2 }))
    await settle()
    assert.notEqual(f.streams.at(-1), previous)
    assert.ok(f.streams.at(-1).url.endsWith(`run_id=701&after=${seq + 2}`))
    assert.equal(s.backgroundRuns.value[601], undefined)
  }
})

test('cached earlier turns with reports refresh through authorized history on return', async t => {
  const f = await fixture(t), s = f.app.state()
  s.query.value = '第一轮'; await s.ask(); await settle()
  const first = f.streams.at(-1)
  await first.emit('activity', report(2, '旧轮次汇报'), 2)
  await first.emit('complete', { answer: '答复', citations: [] }, 3)
  s.query.value = '第二轮'; await s.ask(); await settle()
  assert.equal(s.historyTurns.value[0].artifacts.activities[0].label, '旧轮次汇报')
  await click(button(f.app, '新聊天'))
  const current = report(1, '当轮进度')
  f.state.histories.set(601, { id: 601, next_before: null, results: [
    { ...f.state.runs.get(702), answer_visible: true, question: '第二轮',
      artifacts: { steps: [], comparison: null, reasoning_deferred: false, activities: [current] } },
    { id: 701, status: 'completed', answer_visible: true, question: '第一轮', answer: '答复', citations: [] },
  ] })
  await s.loadHistory(601); await settle()
  assert.equal(s.runId.value, 702)
  assert.deepEqual(s.historyTurns.value[0].artifacts.activities, [])
  assert.deepEqual(s.runActivities.value, [current])
  assert.ok(f.streams.at(-1).url.includes('run_id=702'))
})

test('a revoked background run loses its cached snapshot before reopening', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const f = await fixture(t), s = f.app.state()
  s.query.value = '撤权隔离'; await s.ask(); await settle()
  await f.streams.at(-1).emit('activity', report(2, '不再可见'), 2)
  await click(button(f.app, '新聊天'))
  f.state.runs.set(701, { ...f.state.runs.get(701), last_event_sequence: 3, content_available: false })
  t.mock.timers.tick(3500); await settle()
  assert.equal(s.backgroundRuns.value[601], undefined)
  await s.loadHistory(601); await settle()
  assert.deepEqual(s.runActivities.value, [])
  assert.equal(s.runId.value, null)
  assert.ok(f.calls.some(call => call.url === '/api/conversation/history/601/'))
})

test('deep link /chat/501 renders breadcrumb title, allows theme & account controls, and survives remount reload', async t => {
  const f = await fixture(t, 'http://localhost/chat/501')
  const s1 = f.app.state()
  assert.equal(s1.activeSection.value, 'search')
  assert.equal(s1.conversationId.value, 501)
  assert.equal(s1.breadcrumbTitle.value, '会话501')
  assert.equal(s1.historyTurns.value[0]?.answer, 'OLD-501')
  assert.equal(globalThis.window.location.pathname, '/chat/501')

  // Topbar theme toggle and bottom account menu must work immediately on deep-linked chat
  await click(button(f.app, '切换为深色'))
  assert.equal(s1.effectiveAppearance.value, 'dark')
  assert.equal(globalThis.document.documentElement.dataset.mraAppearance, 'dark')

  await click(button(f.app, '我的：multi-owner'))
  assert.equal(s1.accountMenuOpen.value, true)

  // Simulate full browser reload on /chat/501 preserving localStorage
  f.app.unmount(); await settle()
  const reloaded = await f.mount('./src/App.vue')
  const s2 = reloaded.state()
  assert.equal(s2.activeSection.value, 'search')
  assert.equal(s2.conversationId.value, 501)
  assert.equal(s2.breadcrumbTitle.value, '会话501')
  assert.equal(s2.historyTurns.value[0]?.answer, 'OLD-501')
  assert.equal(s2.effectiveAppearance.value, 'dark')
  assert.equal(globalThis.document.documentElement.dataset.mraAppearance, 'dark')
  assert.equal(globalThis.window.location.pathname, '/chat/501')
})
