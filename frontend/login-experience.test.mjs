import { test } from 'node:test'
import assert from 'node:assert/strict'
import { loadAppComponent, prepareAppBrowser, settle, saveGlobals } from './tests/app-fixture.mjs'

async function compileApp() {
  const { component, descriptor } = await loadAppComponent('login-experience')
  return { component, template: descriptor.template.content }
}

const fullIdentity = (overrides = {}) => ({
  id: 71,
  username: 'tester',
  role: 'user',
  conversation_mode: 'single',
  must_change_password: false,
  ...overrides,
})

test('L1 login screen hides engineering workspace before sign-in, submits credentials, and enters workspace on valid session', async t => {
  saveGlobals(t)
  delete globalThis.window
  delete globalThis.document
  const calls = []
  let loggedIn = false
  globalThis.EventSource = class { addEventListener() {} close() {} }
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    if (url === '/api/identity/csrf/') return { ok: true, status: 200 }
    if (url === '/api/identity/me/') return loggedIn
      ? { ok: true, status: 200, json: async () => fullIdentity() }
      : { ok: false, status: 401 }
    if (url === '/api/identity/login/') {
      loggedIn = true
      return { ok: true, status: 200, json: async () => ({ username: 'tester' }) }
    }
    if (url === '/api/knowledge-bases/') return { ok: true, status: 200, json: async () => ({ results: [{ id: 3, name: '标准库' }] }) }
    return { ok: true, status: 200, json: async () => ({ results: [] }) }
  }
  prepareAppBrowser()
  globalThis.document.cookie = 'csrftoken=l1-token'

  const { component, template } = await compileApp()
  const app = component.setup()
  await settle()

  assert.equal(app.isAuthenticated.value, false)
  assert.equal(app.checkingSession.value, false)
  assert.match(template, /<div v-else-if="!isAuthenticated"[^>]*><LoginExperience[^>]*\/><\/div>\s*<ForcedPasswordChange/)
  assert.doesNotMatch(template, /<div v-else-if="!isAuthenticated"[^>]*>[\s\S]*?library-picker[\s\S]*?<ForcedPasswordChange/)

  app.loginUsername.value = 'tester'
  app.password.value = 'synthetic-secret'
  await app.signIn()

  const loginCall = calls.find(call => call.url === '/api/identity/login/')
  assert.equal(loginCall.options.headers['X-CSRFToken'], 'l1-token')
  assert.deepEqual(JSON.parse(loginCall.options.body), { username: 'tester', password: 'synthetic-secret' })
  assert.equal(app.password.value, '')
  assert.equal(app.isAuthenticated.value, true)
  assert.equal(app.libraryId.value, '3')

  app.loginUsername.value = 'wrong-user'
  app.password.value = 'wrong-pass'
  globalThis.fetch = async url => url === '/api/identity/csrf/'
    ? { ok: true, status: 200 }
    : { ok: false, status: 401 }
  await app.signIn()
  assert.equal(app.password.value, '')
  assert.equal(app.isAuthenticated.value, false)
  assert.ok(app.error.value)
})

test('L1 initial session check stays gated until identity lookup resolves and restores valid sessions directly', async t => {
  saveGlobals(t)
  delete globalThis.window
  delete globalThis.document
  let releaseIdentity
  const identityGate = new Promise(resolve => { releaseIdentity = resolve })
  globalThis.EventSource = class { addEventListener() {} close() {} }
  globalThis.fetch = async url => {
    if (url === '/api/identity/me/') return identityGate
    if (url === '/api/knowledge-bases/') return { ok: true, status: 200, json: async () => ({ results: [{ id: 5, name: '主库' }] }) }
    return { ok: true, status: 200, json: async () => ({ results: [] }) }
  }
  prepareAppBrowser()

  const { component } = await compileApp()
  const app = component.setup()
  await settle()

  assert.equal(app.checkingSession.value, true)
  assert.equal(app.isAuthenticated.value, false)

  releaseIdentity({ ok: true, status: 200, json: async () => fullIdentity({ username: 'existing-user' }) })
  await settle()

  assert.equal(app.checkingSession.value, false)
  assert.equal(app.isAuthenticated.value, true)
  assert.equal(app.authenticatedUsername.value, 'existing-user')
  assert.equal(app.libraryId.value, '5')
})
