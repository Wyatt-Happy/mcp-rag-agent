import { test } from 'node:test'
import assert from 'node:assert/strict'
import * as Vue from 'vue'
import { loadAppComponent, compileAppRender, prepareAppBrowser, vnodeNodes, vnodeText, settle, saveGlobals } from './tests/app-fixture.mjs'

const reply = data => ({ ok: true, status: 200, json: async () => data })
const timestamp = '2026-10-23T00:00:00Z'

test('actual current auto conversation preserves historical scope read-only and omits retired move control', async t => {
  saveGlobals(t)
  delete globalThis.window
  delete globalThis.document
  const calls = [], streams = []
  const values = new Map(), storage = { getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
  const style = () => ({ setProperty() {}, getPropertyValue() { return '' }, removeProperty() {} })
  const classList = () => ({ add() {}, remove() {}, toggle() {}, contains() { return false } })
  globalThis.localStorage = storage; globalThis.sessionStorage = storage
  globalThis.document = Object.assign(new EventTarget(), { cookie: 'csrftoken=move-review', hidden: false, activeElement: null,
    documentElement: { clientWidth: 1280, style: style(), dataset: {}, classList: classList(), setAttribute() {} },
    body: { style: style(), classList: classList() }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] })
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280, localStorage: storage, location: new URL('http://localhost/'),
    history: { replaceState() {} }, navigator: { userAgent: 'Controlled current conversation move review' },
    matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input); calls.push({ url, method: options.method || 'GET', options })
    if (url === '/api/identity/me/') return reply({ id: 71, username: 'synthetic-move-owner', role: 'user', capabilities: [], conversation_mode: 'auto', must_change_password: false })
    if (url.startsWith('/api/conversation/history/?view=sidebar')) return reply({ results: [{ id: 501, title: 'EXISTING-MOVE-CONVERSATION',
      created_at: timestamp, last_activity_at: timestamp, latest_run: { id: 700, status: 'completed' } }], next_cursor: null })
    if (url === '/api/conversation/history/501/') return reply({ id: 501, results: [{ id: 700, status: 'completed', answer_visible: true,
      question: 'Existing delivered question', answer: 'EXISTING-MOVE-DELIVERED-ANSWER', citations: [] }], next_before: null })
    if (url === '/api/conversation/history/501/scope/') return reply({ version: 'conversation-scope/v1', conversation_id: 501,
      conversation_revision: 13, project_id: null, project_revision: null, scope_definition: { version: 1, mode: 'files', document_ids: [301] } })
    throw new Error(`Unexpected controlled request: ${url}`)
  }
  globalThis.EventSource = class { constructor(url) { streams.push(url) } addEventListener() {} close() {} }
  prepareAppBrowser()

  const { component: definition, descriptor } = await loadAppComponent('move-review')
  const render = await compileAppRender(descriptor, 'move-review')
  let state, tree
  const component = { ...definition, setup(props, context) { state = definition.setup(props, context)
    return () => { tree = render(Vue.proxyRefs(state), []); return null } } }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const host = renderer.createApp(component); host.mount({})
  let unmounted = false
  const unmount = async () => { if (!unmounted) { unmounted = true; host.unmount(); await settle() } }
  t.after(unmount)
  await settle(); assert.equal(state.isAuthenticated.value, true); assert.equal(state.sidebarLoaded.value, true)
  const existing = vnodeNodes(tree).find(node => node.type === 'button' && node.props?.['aria-label'] === 'EXISTING-MOVE-CONVERSATION')
  assert.ok(existing, 'Original real recent action prerequisite')
  await existing.props.onClick({ preventDefault() {}, stopPropagation() {} }); await settle()
  assert.equal(state.conversationId.value, 501); assert.match(vnodeText(tree), /EXISTING-MOVE-DELIVERED-ANSWER/)
  assert.deepEqual(state.conversationScope.value.scope_definition, { version: 1, mode: 'files', document_ids: [301] })
  assert.equal(calls.filter(call => call.method !== 'GET').length, 0); assert.equal(streams.length, 0)
  assert.equal(vnodeNodes(tree).some(node => node.type?.__reviewStub === 'ConversationProjectMove'), false,
    'Retired ConversationProjectMove must not mount in App')
  assert.equal(vnodeNodes(tree).some(node => node.type === 'button' && /移动对话/.test(`${node.props?.['aria-label'] || ''} ${vnodeText(node)}`)), false,
    'Retired move-conversation button must not render in App')
  assert.equal(vnodeNodes(tree).some(node => node.type?.__reviewStub === 'ConversationGroupPicker'), false,
    'Existing conversation must not expose draft group picker')
  await unmount()
})
