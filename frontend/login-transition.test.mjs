import { test } from 'node:test'
import assert from 'node:assert/strict'
import { loadAppComponent, prepareAppBrowser, settle, saveGlobals } from './tests/app-fixture.mjs'

async function compileApp() {
  const { component } = await loadAppComponent('login-transition')
  return component
}

const fullIdentity = (overrides = {}) => ({
  id: 71,
  username: 'tester',
  role: 'user',
  conversation_mode: 'single',
  must_change_password: false,
  ...overrides,
})

function setupTransitionEnv(t, { hidden = false, reduceMotion = false, fetchHandler } = {}) {
  saveGlobals(t, ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage', 'HTMLElement', 'setTimeout', 'clearTimeout'])
  delete globalThis.window
  delete globalThis.document
  const mediaListeners = new Set()
  const docListeners = new Map()
  const timers = []
  let nextTimer = 1

  const mediaQuery = {
    matches: reduceMotion,
    addEventListener(type, fn) { if (type === 'change') mediaListeners.add(fn) },
    removeEventListener(type, fn) { if (type === 'change') mediaListeners.delete(fn) },
  }

  globalThis.document = {
    cookie: 'csrftoken=transition-token',
    hidden,
    documentElement: { dataset: {}, style: { setProperty() {}, removeProperty() {} } },
    body: { style: {} },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, new Set())
      docListeners.get(type).add(fn)
    },
    removeEventListener(type, fn) {
      docListeners.get(type)?.delete(fn)
    },
  }
  globalThis.window = {
    innerWidth: 1280,
    location: new URL('http://localhost/'),
    history: { state: null, replaceState() {} },
    matchMedia: () => mediaQuery,
    setTimeout: (fn, ms) => {
      const entry = { id: nextTimer++, fn, ms, cleared: false }
      timers.push(entry)
      return entry.id
    },
    clearTimeout: id => {
      const entry = timers.find(item => item.id === id)
      if (entry) entry.cleared = true
    },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true },
  }
  globalThis.setTimeout = globalThis.window.setTimeout
  globalThis.clearTimeout = globalThis.window.clearTimeout
  globalThis.EventSource = class { addEventListener() {} close() {} }
  globalThis.fetch = fetchHandler
  prepareAppBrowser()

  return {
    timers,
    docListeners,
    mediaListeners,
    setHidden(value) { globalThis.document.hidden = value },
    setReduceMotion(value) {
      mediaQuery.matches = value
      for (const fn of [...mediaListeners]) fn({ matches: value })
    },
    triggerVisibility() {
      for (const fn of [...(docListeners.get('visibilitychange') || [])]) fn()
    },
  }
}

test('L1.2 transition triggers only on genuine sign-in completion with an active valid identity in the same epoch', async t => {
  let meReply = { ok: false, status: 401 }
  let loginReply = { ok: false, status: 401 }
  let releaseSecondLogin

  setupTransitionEnv(t, {
    fetchHandler: async url => {
      if (url === '/api/identity/csrf/') return { ok: true, status: 200 }
      if (url === '/api/identity/me/') return typeof meReply === 'function' ? meReply() : meReply
      if (url === '/api/identity/login/') return typeof loginReply === 'function' ? loginReply() : loginReply
      if (url === '/api/knowledge-bases/') return { ok: true, status: 200, json: async () => ({ results: [{ id: 1, name: '库' }] }) }
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })

  const App = await compileApp()

  // 1. Unauthenticated startup does not trigger transition.
  const app = App.setup()
  await settle()
  assert.equal(app.isAuthenticated.value, false)
  assert.equal(app.loginTransitionActive.value, false)

  // 2. Non-200 login failure does not trigger transition.
  app.loginUsername.value = 'tester'
  app.password.value = 'wrong'
  await app.signIn()
  assert.equal(app.loginTransitionActive.value, false)
  assert.equal(app.isAuthenticated.value, false)

  // 3. Invalid/empty identity from /me after login 200 does not trigger transition.
  loginReply = { ok: true, status: 200, json: async () => ({ ok: true }) }
  meReply = { ok: true, status: 200, json: async () => ({ username: '', id: 0 }) }
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  await app.signIn()
  assert.equal(app.isAuthenticated.value, false)
  assert.equal(app.loginTransitionActive.value, false)

  // 4. Genuine login 200 + valid current identity with must_change_password === false triggers transition once.
  meReply = { ok: true, status: 200, json: async () => fullIdentity() }
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  await app.signIn()
  assert.equal(app.isAuthenticated.value, true)
  assert.equal(app.loginTransitionActive.value, true)
  app.finishLoginTransition()
  assert.equal(app.loginTransitionActive.value, false)

  // 5. Sign-out clears transition and stale sign-in completion from a superseded session does not start it.
  let releaseSecondCsrf
  const origFetch = globalThis.fetch
  globalThis.fetch = async url => url === '/api/identity/csrf/'
    ? new Promise(resolve => { releaseSecondCsrf = resolve })
    : origFetch(url)
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  const staleSignIn = app.signIn()
  await settle()
  app.forgetIdentity()
  assert.equal(app.isAuthenticated.value, false)
  assert.equal(app.loginTransitionActive.value, false)
  globalThis.fetch = origFetch
  releaseSecondCsrf({ ok: true, status: 200 })
  await staleSignIn
  assert.equal(app.loginTransitionActive.value, false)

  // 6. Existing session on page boot enters workspace directly without playing sign-in transition.
  setupTransitionEnv(t, {
    fetchHandler: async url => {
      if (url === '/api/identity/me/') return { ok: true, status: 200, json: async () => fullIdentity({ username: 'existing', id: 88 }) }
      if (url === '/api/knowledge-bases/') return { ok: true, status: 200, json: async () => ({ results: [{ id: 1, name: '库' }] }) }
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })
  const bootApp = (await compileApp()).setup()
  await settle()
  assert.equal(bootApp.isAuthenticated.value, true)
  assert.equal(bootApp.loginTransitionActive.value, false)
})

test('L1.2 transition settles idempotently on finish, skip, reduced motion, hidden tab, 9000ms fallback, and logout', async t => {
  let authed = false
  const env = setupTransitionEnv(t, {
    fetchHandler: async url => {
      if (url === '/api/identity/csrf/') return { ok: true, status: 200 }
      if (url === '/api/identity/me/') return authed
        ? { ok: true, status: 200, json: async () => fullIdentity() }
        : { ok: false, status: 401 }
      if (url === '/api/identity/login/') {
        authed = true
        return { ok: true, status: 200, json: async () => ({ ok: true }) }
      }
      if (url === '/api/identity/logout/') {
        authed = false
        return { ok: true, status: 200 }
      }
      if (url === '/api/knowledge-bases/') return { ok: true, status: 200, json: async () => ({ results: [{ id: 1, name: '库' }] }) }
      return { ok: true, status: 200, json: async () => ({ results: [] }) }
    },
  })

  const App = await compileApp()
  const app = App.setup()
  await settle()

  // 1. Bounded safety fallback (9000ms) and cleanup on finishLoginTransition().
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  await app.signIn()
  assert.equal(app.loginTransitionActive.value, true)
  const transitionTimers = env.timers.filter(item => item.ms === 9000)
  assert.equal(transitionTimers.length, 1, 'Transition safety fallback must match the 6s meteor animation with 9000ms timeout')
  assert.equal(env.mediaListeners.size, 2)
  assert.equal(env.docListeners.get('visibilitychange')?.size, 1)

  app.finishLoginTransition()
  app.finishLoginTransition() // Idempotent repeat call
  assert.equal(app.loginTransitionActive.value, false)
  assert.equal(transitionTimers[0].cleared, true)
  assert.equal(env.mediaListeners.size, 1)
  assert.equal(env.docListeners.get('visibilitychange')?.size || 0, 0)

  // 2. Safety fallback timer firing settles active transition.
  await app.signOut()
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  await app.signIn()
  assert.equal(app.loginTransitionActive.value, true)
  const fallbackTimer = env.timers.filter(item => item.ms === 9000).at(-1)
  assert.ok(fallbackTimer)
  fallbackTimer.fn()
  assert.equal(app.loginTransitionActive.value, false)

  // 3. Switching tab hidden settles active transition.
  await app.signOut()
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  await app.signIn()
  assert.equal(app.loginTransitionActive.value, true)
  env.setHidden(true)
  env.triggerVisibility()
  assert.equal(app.loginTransitionActive.value, false)
  env.setHidden(false)

  // 4. Logout cancels transition and old timer callbacks cannot touch a later session.
  await app.signOut()
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  await app.signIn()
  assert.equal(app.loginTransitionActive.value, true)
  const priorTimer = env.timers.filter(item => item.ms === 9000).at(-1)
  await app.signOut()
  assert.equal(priorTimer.cleared, true)
  assert.equal(app.loginTransitionActive.value, false)

  // Relog in a new session, then invoke stale prior timer callback manually: must not affect new session.
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  await app.signIn()
  assert.equal(app.loginTransitionActive.value, true)
  priorTimer.fn()
  assert.equal(app.loginTransitionActive.value, true, 'Old timer callback must not end a later session transition')
  app.finishLoginTransition()

  // 5. Reduced motion skips transition completely (both via system media query and saved preference).
  await app.signOut()
  env.setReduceMotion(true)
  app.loginUsername.value = 'tester'
  app.password.value = 'secret'
  await app.signIn()
  assert.equal(app.isAuthenticated.value, true)
  assert.equal(app.loginTransitionActive.value, false)

  await app.signOut()
  env.setReduceMotion(false)
  const autoStorage = new Map([['mra.workspace.ui.v1.71', JSON.stringify({ reduceMotion: true })]])
  globalThis.window.localStorage = { getItem: key => autoStorage.get(key) ?? null, setItem() {}, removeItem() {} }
  globalThis.localStorage = globalThis.window.localStorage
  const autoApp = (await compileApp()).setup()
  await settle()
  await autoApp.signOut()
  autoApp.loginUsername.value = 'tester'
  autoApp.password.value = 'secret'
  const origMe = globalThis.fetch
  globalThis.fetch = async (url, options) => url === '/api/identity/me/'
    ? { ok: true, status: 200, json: async () => fullIdentity({ conversation_mode: 'auto' }) }
    : origMe(url, options)
  await autoApp.signIn()
  assert.equal(autoApp.isAuthenticated.value, true)
  assert.equal(autoApp.reduceMotion.value, true)
  assert.equal(autoApp.loginTransitionActive.value, false)
})
