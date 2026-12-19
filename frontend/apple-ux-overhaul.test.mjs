import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { vnodeNodes, vnodeText } from './tests/app-fixture.mjs'
import { useToast, pushToast, clearToasts } from './src/ui/useToast.ts'
import { clearKnowledgeGraphCache, readKnowledgeGraphCache, prefetchKnowledgeGraph } from './src/features/knowledgeGraph/useKnowledgeGraph.ts'
import { useModelConfigurations } from './src/features/models/useModelConfigurations.ts'
import { cardTilt } from './src/ui/motionDirectives.ts'
import { buildSphereNodes, project3D, quatAlignToFront, rotateVecByQuat } from './src/features/knowledgeGraph/sphereLayout.ts'

const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate) }
let serial = 0

async function loadSfc(relative) {
  const url = new URL(relative, import.meta.url)
  const { descriptor } = parse(await readFile(url, 'utf8'), { filename: fileURLToPath(url) })
  let source = compileScript(descriptor, {
    id: `apple-ux-${serial++}`,
    inlineTemplate: true,
    fs: { fileExists: existsSync, readFile: path => readFileSync(path, 'utf8') },
  }).content
  source = source
    .replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, name) => `const ${name} = { __stub: '${name}' }`)
    .replace(/^import ['"][^'"]*css['"]\s*;?$/gm, '')
    .replace(/from (['"])([^'"]+)\1/g, (_, _q, spec) => {
      if (spec.startsWith('.')) return `from '${new URL(/\.[a-z]+$/i.test(spec) ? spec : `${spec}.ts`, url).href}'`
      return `from '${import.meta.resolve(spec)}'`
    })
  return (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source) + `\n// ${serial++}`).toString('base64')}`)).default
}

function mount(component, props = {}) {
  const reactiveProps = Vue.reactive(props)
  const treeRef = Vue.shallowRef()
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const app = renderer.createApp({
    setup: () => () => {
      const node = Vue.h(component, reactiveProps)
      return node
    },
  })
  const wrapped = {
    ...component,
    setup(p, ctx) {
      const renderFn = component.setup(p, ctx)
      return () => {
        treeRef.value = renderFn(Vue.getCurrentInstance().proxy, [])
        return null
      }
    },
  }
  const host = renderer.createApp({ setup: () => () => Vue.h(wrapped, reactiveProps) })
  host.mount({})
  app.unmount()
  return { tree: () => treeRef.value, props: reactiveProps, unmount: () => host.unmount() }
}

test('Toast store caps items at 3 and clears cleanly', () => {
  clearToasts()
  const { toasts } = useToast()
  pushToast('一', 'info', 5000)
  pushToast('二', 'success', 5000)
  pushToast('三', 'error', 5000)
  pushToast('四', 'success', 5000)
  assert.equal(toasts.value.length, 3)
  assert.deepEqual(toasts.value.map(item => item.message), ['二', '三', '四'])
  clearToasts()
  assert.equal(toasts.value.length, 0)
})

test('WorkspaceCommandPalette enforces role visibility and dispatches navigation events', async () => {
  const Palette = await loadSfc('./src/features/workspace/WorkspaceCommandPalette.vue')
  const events = []
  const cats = [{ id: 'models', label: '模型管理', icon: 'server', description: '配置模型', pages: [{ id: 'models', label: '模型连接' }] }]
  const userView = mount(Palette, {
    open: true,
    role: 'user',
    appearance: 'light',
    conversations: [{ id: 10, title: '读书会签到' }],
    managementCategories: cats,
    onSelectManagement: page => events.push(`manage:${page}`),
    onSelectConversation: id => events.push(`conv:${id}`),
    onClose: () => events.push('close'),
  })
  await settle()
  assert.doesNotMatch(vnodeText(userView.tree()), /模型连接/)
  assert.match(vnodeText(userView.tree()), /读书会签到/)
  const convBtn = vnodeNodes(userView.tree()).find(n => n.type === 'button' && vnodeText(n).includes('读书会签到'))
  assert.ok(convBtn)
  convBtn.props.onClick()
  await settle()
  assert.ok(events.includes('close'))
  assert.ok(events.includes('conv:10'))
  userView.unmount()

  const adminView = mount(Palette, {
    open: true,
    role: 'admin',
    appearance: 'dark',
    conversations: [],
    managementCategories: cats,
    onSelectManagement: page => events.push(`manage:${page}`),
    onClose: () => {},
  })
  await settle()
  assert.match(vnodeText(adminView.tree()), /模型连接/)
  const mgBtn = vnodeNodes(adminView.tree()).find(n => n.type === 'button' && vnodeText(n).includes('模型连接'))
  mgBtn.props.onClick()
  await settle()
  assert.ok(events.includes('manage:models'))
  adminView.unmount()
})

test('LoginExperience resets password visibility to hidden on submit', async () => {
  const Login = await loadSfc('./src/features/identity/LoginExperience.vue')
  let submitted = 0
  const view = mount(Login, {
    username: 'tester',
    password: 'SecretValue123!',
    busy: false,
    error: '',
    reduceMotion: true,
    onSubmit: () => submitted++,
  })
  await settle()
  const pwdInput = () => vnodeNodes(view.tree()).find(n => n.type === 'input' && n.props?.id === 'login-password')
  assert.equal(pwdInput().props.type, 'password')
  const toggleBtn = vnodeNodes(view.tree()).find(n => n.type === 'button' && n.props?.['aria-label'] === '显示密码')
  assert.ok(toggleBtn)
  toggleBtn.props.onClick()
  await settle()
  assert.equal(pwdInput().props.type, 'text')
  const form = vnodeNodes(view.tree()).find(n => n.type === 'form')
  form.props.onSubmit({ preventDefault() {} })
  await settle()
  assert.equal(submitted, 1)
  assert.equal(pwdInput().props.type, 'password')
  view.unmount()
})

test('ForcedPasswordChange renders accessible modal and SelfPasswordChange never leaks secret text', async () => {
  const Forced = await loadSfc('./src/features/identity/ForcedPasswordChange.vue')
  const Self = await loadSfc('./src/features/identity/SelfPasswordChange.vue')
  const forcedView = mount(Forced, { ownerId: 7, getCsrf: async () => ({ 'X-CSRFToken': 't' }) })
  await settle()
  assert.match(vnodeText(forcedView.tree()), /首次登录请修改密码/)
  assert.match(vnodeText(forcedView.tree()), /退出并重新登录/)
  forcedView.unmount()

  const selfView = mount(Self, { ownerId: 7, forced: true, getCsrf: async () => ({ 'X-CSRFToken': 't' }) })
  await settle()
  const pwdInputs = vnodeNodes(selfView.tree()).filter(n => n.type === 'input' && n.props?.type === 'password')
  assert.equal(pwdInputs.length, 3)
  pwdInputs[1].props['onUpdate:modelValue']('UltraSecretPass#99')
  await settle()
  const rendered = vnodeText(selfView.tree())
  assert.match(rendered, /强度：强/)
  assert.doesNotMatch(rendered, /UltraSecretPass#99/)
  selfView.unmount()
})

test('Knowledge graph cache isolates owners and clears completely on logout', async t => {
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage')
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, 'fetch')
  const map = new Map()
  globalThis.sessionStorage = {
    get length() { return map.size },
    key: i => [...map.keys()][i] ?? null,
    getItem: k => map.get(k) ?? null,
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: k => map.delete(k),
  }
  const graphFixture = {
    fingerprint: 'a'.repeat(64),
    truncated: false,
    nodes: [{
      id: 1,
      name: '设备A',
      type: 'equipment',
      aliases: [{
        id: 101,
        name: 'A号主泵',
        evidence: { version_id: 11, document_id: 1, locator: { page: 1 } },
      }],
    }],
    edges: [],
  }
  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => graphFixture })
  t.after(() => {
    clearKnowledgeGraphCache()
    if (prevStorage) Object.defineProperty(globalThis, 'sessionStorage', prevStorage); else delete globalThis.sessionStorage
    if (prevFetch) Object.defineProperty(globalThis, 'fetch', prevFetch); else delete globalThis.fetch
  })

  prefetchKnowledgeGraph(101)
  await settle()
  assert.ok(readKnowledgeGraphCache(101))
  assert.equal(readKnowledgeGraphCache(202), null)
  clearKnowledgeGraphCache()
  assert.equal(readKnowledgeGraphCache(101), null)
})

test('Model presets isolate owners and never store api_key in localStorage', () => {
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  const store = new Map()
  globalThis.localStorage = {
    get length() { return store.size },
    key: i => [...store.keys()][i] ?? null,
    getItem: k => store.get(k) ?? null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: k => store.delete(k),
  }
  try {
    const models = useModelConfigurations(async () => ({ 'X-CSRFToken': 't' }))
    models.loadPresets(101)
    for (const key of models.enabledPurposes.value) models.overviewState.value[key] = 'ready'
    models.overview.value.chat = {
      purpose: 'chat',
      activeProfile: { id: 1, purpose: 'chat', label: 'Qwen', endpoint: 'https://api.example.test/v1', model: 'qwen2.5-72b-instruct' },
      bindingRevision: 1,
      openCount: 1,
      openProfileIds: [1],
      profiles: [{ id: 1, purpose: 'chat', label: 'Qwen', endpoint: 'https://api.example.test/v1', model: 'qwen2.5-72b-instruct' }],
      availability: [{ profile_id: 1, is_open: true, revision: 1, verified_at: null }],
    }
    models.form.value.api_key = 'demo-value-must-not-persist'
    const saved = models.saveCurrentPreset('日常搭配')
    assert.ok(saved)
    assert.equal(models.presets.value.length, 1)
    for (const value of store.values()) {
      assert.doesNotMatch(value, /demo-value-must-not-persist/)
      assert.doesNotMatch(value, /api_key/)
    }
    models.loadPresets(202)
    assert.equal(models.presets.value.length, 0)
    models.loadPresets(101)
    assert.equal(models.presets.value.length, 1)
    assert.equal(models.presets.value[0].name, '日常搭配')
  } finally {
    if (prevStorage) Object.defineProperty(globalThis, 'localStorage', prevStorage); else delete globalThis.localStorage
  }
})

test('cardTilt directive mounts and unmounts safely in Node without DOM globals', () => {
  const classes = new Set()
  const fakeEl = {
    classList: {
      add: (...names) => names.forEach(n => classes.add(n)),
      remove: (...names) => names.forEach(n => classes.delete(n)),
    },
    style: { setProperty() {} },
  }
  cardTilt.mounted(fakeEl, { value: { maxTilt: 5, shift: 3 } })
  assert.ok(classes.has('ws-tilt-card'))
  cardTilt.updated(fakeEl, { value: { glare: false } })
  assert.ok(classes.has('ws-tilt-no-glare'))
  cardTilt.unmounted(fakeEl)
  assert.equal(fakeEl.__wsTiltOff, undefined)
})

test('KnowledgeGraphWorkspace renders fullscreen and directory controls', async t => {
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, 'fetch')
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const graphFixture = {
    fingerprint: 'b'.repeat(64),
    truncated: false,
    nodes: [{
      id: 1,
      name: '核心节点',
      type: 'project',
      aliases: [{ id: 1, name: '主节点', evidence: { version_id: 1, document_id: 1, locator: { page: 1 } } }],
    }],
    edges: [],
  }
  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => graphFixture })
  globalThis.window = {
    addEventListener() {},
    removeEventListener() {},
    setInterval: () => 1,
    clearInterval() {},
    matchMedia: () => ({ matches: true }),
  }
  t.after(() => {
    clearKnowledgeGraphCache()
    if (prevFetch) Object.defineProperty(globalThis, 'fetch', prevFetch); else delete globalThis.fetch
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else delete globalThis.window
  })
  const Graph = await loadSfc('./src/features/knowledgeGraph/KnowledgeGraphWorkspace.vue')
  const view = mount(Graph, { ownerId: 9, reduceMotion: true })
  await settle()
  const buttons = vnodeNodes(view.tree()).filter(n => n.type === 'button')
  assert.ok(buttons.some(b => b.props?.['aria-label'] === '全屏探索'))
  assert.ok(buttons.some(b => b.props?.['aria-label'] === '实体目录'))
  view.unmount()
})

test('sphereLayout distributes nodes in 3D, aligns target to front, and applies perspective', () => {
  const ids = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
  const edges = [[1, 2], [2, 3], [3, 4], [4, 5], [1, 6], [6, 7], [7, 8], [8, 9], [9, 10], [10, 11], [11, 12], [12, 1]]
  const nodes = buildSphereNodes(ids, edges)
  assert.equal(nodes.size, ids.length)
  let maxAbsZ = 0
  for (const st of nodes.values()) {
    const r = Math.hypot(st.bx, st.by, st.bz)
    assert.ok(Math.abs(r - 1) < 1e-4, `expected unit sphere radius, got ${r}`)
    maxAbsZ = Math.max(maxAbsZ, Math.abs(st.bz))
  }
  assert.ok(maxAbsZ > 0.35, `expected true 3D spherical spread, got maxAbsZ=${maxAbsZ}`)
  const sample = nodes.get(3)
  const q = quatAlignToFront({ x: sample.bx, y: sample.by, z: sample.bz })
  const rotated = rotateVecByQuat({ x: sample.bx, y: sample.by, z: sample.bz }, q)
  assert.ok(Math.abs(rotated.x) < 1e-4 && Math.abs(rotated.y) < 1e-4 && rotated.z > 0.9999)
  const front = project3D({ x: 0.4, y: 0.2, z: 0.85 }, 200, 400, 300)
  const back = project3D({ x: 0.4, y: 0.2, z: -0.85 }, 200, 400, 300)
  assert.ok(front.scale > back.scale && front.depth > back.depth)
})

test('App defines all 6 curated dual-mode theme palettes without snowfall residue', async () => {
  const appSource = await readFile(new URL('./src/App.vue', import.meta.url), 'utf8')
  for (const id of ['glacier', 'nebula', 'obsidian', 'aurora', 'sakura', 'champagne']) {
    assert.match(appSource, new RegExp(`id:\\s*'${id}'`))
  }
  assert.doesNotMatch(appSource, /ComposerSnowfall|composerSnow|snowPulse/)
})
