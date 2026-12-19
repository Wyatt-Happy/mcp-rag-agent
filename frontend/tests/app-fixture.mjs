import { Comment, Transition } from 'vue'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileTemplate, parse } from '@vue/compiler-sfc'
import assert from 'node:assert/strict'

// Browser URL surfaces used by the real App startup and invitation handling.
// Preserve each test's controlled event targets, storage, timers and fetch routes.
export function prepareAppBrowser({ identity } = {}) {
  globalThis.window ??= new EventTarget()
  window.location ??= new URL('http://localhost/')
  window.history ??= { state: null, replaceState() {} }
  window.setTimeout ??= globalThis.setTimeout
  window.clearTimeout ??= globalThis.clearTimeout
  globalThis.document ??= new EventTarget()
  document.cookie ??= ''
  document.documentElement ??= { dataset: {}, style: { setProperty() {}, removeProperty() {} } }
  document.documentElement.dataset ??= {}
  document.body ??= { style: {} }
  document.querySelector ??= () => null
  document.getElementById ??= () => null
  document.createElement ??= tag => ({
    tagName: String(tag).toUpperCase(),
    style: {},
    dataset: {},
    setAttribute() {},
    removeAttribute() {},
    append() {},
    appendChild() {},
    click() {},
  })
  document.activeElement ??= null
  document.hidden ??= false
  document.visibilityState ??= 'visible'
  for (const target of [window, document]) {
    if (!target.addEventListener) {
      const events = new EventTarget()
      for (const method of ['addEventListener', 'removeEventListener', 'dispatchEvent']) target[method] = events[method].bind(events)
    }
  }
  // These tests start after installation; installation-specific behavior is
  // exercised by its own tests. Identity and every business request still use
  // the caller's exact controlled response, including malformed/refused data.
  const fetchBusiness = globalThis.fetch ?? (async () => ({ ok: true, status: 200, json: async () => ({}) }))
  globalThis.fetch = (input, options) => String(input) === '/api/installation/status/'
    ? Promise.resolve({ ok: true, status: 200, json: async () => ({ status: 'initialized' }) })
    : identity && String(input) === '/api/identity/me/'
      ? Promise.resolve({ ok: true, status: 200, json: async () => identity })
    : fetchBusiness(input, options)
}

export const singleIdentity = { id: 71, username: 'single-fixture', role: 'user', conversation_mode: 'single', must_change_password: false }

// Compiled components may carry content in default/named slots, not just the
// children array. Traverse those real VNodes so tests still observe the content.
export const vnodeChildren = node => Array.isArray(node?.children) ? node.children
  : node?.type === Transition || ['ConversationMessageViewport', 'ConversationPreviewLayout', 'DocumentPreviewPanel'].includes(node?.type?.__reviewStub)
    ? Object.values(node.children || {}).filter(value => typeof value === 'function').flatMap(slot => slot()) : []
export const vnodeNodes = node => Array.isArray(node) ? node.flatMap(vnodeNodes)
  : !node || typeof node !== 'object' ? [] : [node, ...vnodeChildren(node).flatMap(vnodeNodes)]
export const vnodeText = node => Array.isArray(node) ? node.map(vnodeText).join(' ')
  : typeof node === 'string' ? node : !node || typeof node !== 'object' ? ''
    : node.type === Comment ? ''
    : node.type?.__reviewStub === 'FileNameLabel' ? String(node.props?.name ?? '')
    : node.type?.__reviewStub === 'AnswerContent' ? String(node.props?.text ?? '')
    : node.type?.__reviewStub === 'InlineCitedAnswer' ? String(node.props?.text ?? '')
    : typeof node.children === 'string' ? node.children : vnodeText(vnodeChildren(node))

// App-only fixtures stub the independently tested model picker. Deliver its
// public selection events through the actual parent bindings before submitting.
export const fixtureModelChoice = { profile_id: 91, revision: 3 }
export function selectFixtureModel(tree) {
  const picker = vnodeNodes(tree).find(node => node.type?.__reviewStub === 'ConversationModelPicker')
  if (!picker) throw new Error('Expected the current conversation model picker')
  picker.props.onSelect({ ...fixtureModelChoice })
  picker.props.onReady(true)
}

export async function settle(rounds = 8) {
  for (let i = 0; i < rounds; i++) await new Promise(setImmediate)
}

let appSerial = 0
export async function loadAppSfc() {
  const url = new URL('../src/App.vue', import.meta.url)
  const { descriptor } = parse(await readFile(url, 'utf8'))
  return { url, descriptor }
}

export async function loadAppComponent(tag = 'app-fixture') {
  const { url, descriptor } = await loadAppSfc()
  const source = descriptor.script.content
    .replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { __reviewStub: '${binding}' }`)
    .replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '')
    .replace(/from (['"])([^'"]+)\1/g, (_, quote, specifier) => {
      if (specifier.startsWith('.')) {
        const target = new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, url).href
        return `from '${target}'`
      }
      return `from '${import.meta.resolve(specifier)}'`
    })
  const moduleCode = `${stripTypeScriptTypes(source)}\n// ${tag}-${appSerial++}`
  const component = (await import(`data:text/javascript;base64,${Buffer.from(moduleCode).toString('base64')}`)).default
  return { component, descriptor }
}

export async function compileAppRender(descriptor, id = 'app-fixture') {
  const compiled = compileTemplate({
    source: descriptor.template.content,
    filename: 'App.vue',
    id: `${id}-${appSerial++}`,
    compilerOptions: { expressionPlugins: ['typescript'] },
  })
  assert.deepEqual(compiled.errors, [])
  const code = stripTypeScriptTypes(compiled.code.replace(/from ["']vue["']/g, `from '${import.meta.resolve('vue')}'`))
  const { render } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)
  return render
}

export function saveGlobals(t, keys = ['window', 'document', 'fetch', 'EventSource', 'localStorage', 'sessionStorage', 'HTMLElement']) {
  const saved = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)])
  t.after(() => {
    for (const [key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor)
      else delete globalThis[key]
    }
  })
}
