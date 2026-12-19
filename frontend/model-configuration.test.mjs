import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, parse } from '@vue/compiler-sfc'
import { createRenderer, getCurrentInstance, shallowRef } from 'vue'
import { settle, vnodeNodes, vnodeText } from './tests/app-fixture.mjs'

const registered = { id: 'registered', label: '本地已登记', models: ['candidate'] }
const managed = { status: 'configured', managed: true, label: '托管向量模型' }
const editable = { id: 12, purpose: 'embedding', label: '普通模型', model: 'editable', endpoint: 'https://embedding.example.test/v1' }
const blank = { results: [], availability: [], bindings: [] }

test('embedding shows the effective model in the same compact connection form as rerank', async t => {
  const url = new URL('./src/features/models/ModelConfigurationWorkbench.vue', import.meta.url)
  const { descriptor } = parse(await readFile(url, 'utf8'))
  const code = compileScript(descriptor, { id: 'model-workbench', inlineTemplate: true }).content
    .replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, 'const $1 = {}')
    .replace(/from (['"])([^'"]+)\1/g, (_, quote, path) =>
      "from '" + (path.startsWith('.') ? new URL(path + '.ts', url).href : import.meta.resolve(path)) + "'")
  const component = (await import('data:text/javascript;base64,' + Buffer.from(stripTypeScriptTypes(code)).toString('base64'))).default
  const data = { ...blank, effective_embedding: managed, registered_models: [registered], results: [editable],
    bindings: [{ purpose: 'embedding', profile_id: editable.id, revision: 7 }] }
  t.mock.method(globalThis, 'fetch', async url => ({ ok: true, json: async () => url.endsWith('=embedding') ? data : blank }))
  const tree = shallowRef()
  const renderer = createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const app = renderer.createApp({ ...component, setup(props, ctx) {
    const render = component.setup(props, ctx)
    const instance = getCurrentInstance()
    return () => { tree.value = render(instance.proxy, []); return null }
  } }, { getCsrf: async () => ({}), ownerId: 1 })
  app.mount({})
  t.after(() => app.unmount())
  await settle()
  const button = predicate => vnodeNodes(tree.value).find(n => n.type === 'button' && predicate(n))
  const card = () => button(n => n.props?.class?.includes('overview-chip') && vnodeText(n).includes('向量'))
  assert.match(card().props.class, /is-ready/)
  assert.match(vnodeText(card()), /向量\s*托管向量模型/)
  const connection = () => vnodeNodes(tree.value).find(n => n.type === 'form')
  const controls = () => vnodeNodes(connection()).filter(n => (n.type === 'button' && n.props.type === 'button') || n.type === 'input')
    .map(n => [n.type, n.props.type, vnodeText(n)])
  await button(n => n.props?.class?.includes('overview-chip') && vnodeText(n).includes('重排')).props.onClick()
  await settle()
  const rerankControls = controls()
  assert.ok(rerankControls.some(([type, , label]) => type === 'button' && label.includes('获取并选择模型')))
  await card().props.onClick()
  await settle()
  assert.deepEqual(controls().map(([type, kind]) => [type, kind]), rerankControls.map(([type, kind]) => [type, kind]))
  const saved = () => vnodeNodes(tree.value).find(n => n.type === 'ul' && n.props?.class === 'model-profiles')
  assert.match(vnodeText(saved()), /托管向量模型\s*当前启用/)
  assert.equal(vnodeNodes(saved()).filter(n => n.type === 'li' && n.props.class.includes('is-current')).length, 1)
  assert.ok(vnodeNodes(saved()).some(n => n.type === 'small' && n.props.class.includes('green') && vnodeText(n) === '当前启用'))
  assert.match(vnodeText(tree.value), /Embedding 模型\s*·\s*服务连接/)
  assert.match(vnodeText(connection()), /API 地址.*API Key.*已选模型\s*托管向量模型/s)
  assert.doesNotMatch(vnodeText(tree.value), /绑定|服务端管理|向量写入|跳过向量|普通模型|本地已登记|填入编辑|停用/)
  assert.ok(button(n => vnodeText(n) === '测试连通性' && !n.props.disabled))
  data.results = []
  data.bindings = []
  await button(n => n.props?.['aria-label'] === '刷新').props.onClick()
  await settle()
  assert.match(vnodeText(saved()), /托管向量模型\s*当前启用/)
  assert.match(vnodeText(tree.value), /共\s*1\s*项/)
  data.effective_embedding = { managed: true, status: 'unavailable', label: null }
  await button(n => n.props?.['aria-label'] === '刷新').props.onClick()
  await settle()
  assert.doesNotMatch(card().props.class, /is-ready/)
  assert.match(vnodeText(card()), /暂不可用/)
  assert.doesNotMatch(vnodeText(tree.value), /托管向量模型|当前启用|未绑定/)
  data.bindings = []
  for (const effective of [{ managed: false, status: 'unconfigured', label: null }, managed]) {
    data.effective_embedding = effective
    await button(n => n.props?.['aria-label'] === '刷新').props.onClick()
    await settle()
    if (!effective.managed) assert.deepEqual(controls(), rerankControls)
  }
  assert.match(vnodeText(connection()), /已选模型\s*托管向量模型/)
  data.effective_embedding = { ...managed, label: 'Example 2 GPU BF16' }
  await button(n => n.props?.['aria-label'] === '刷新').props.onClick()
  await settle()
  assert.match(vnodeText(card()), /Example 2$/)
  assert.equal(vnodeNodes(card()).find(n => n.type === 'strong').props.title, data.effective_embedding.label)
  assert.match(vnodeText(connection()), /Example 2 GPU BF16/)
})

test('only the effective embedding controls the card, independently of registration and editable bindings', async t => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const work = useModelConfigurations(async () => ({}))
  let data = { ...blank, registered_models: [registered], effective_embedding: managed }
  t.mock.method(globalThis, 'fetch', async () => ({ ok: true, json: async () => data }))
  await work.changePurpose('embedding')
  assert.deepEqual(work.modelCard('embedding'), { label: managed.label, configured: true, managed: true })
  assert.equal(work.form.value.model, '')
  assert.equal(work.form.value.profile_id, null)
  assert.equal(work.overview.value.embedding.activeProfile, null)
  data = { ...blank, registered_models: [registered] }
  await work.refresh()
  assert.deepEqual(work.modelCard('embedding'), { label: '未配置', configured: false, managed: false })
  data = { ...data, results: [editable], bindings: [{ purpose: 'embedding', profile_id: editable.id, revision: 7 }] }
  await work.refresh()
  assert.equal(work.modelCard('embedding').label, editable.label)
  for (const [status, isManaged, label] of [['unavailable', true, '暂不可用'], ['unavailable', false, '暂不可用'], ['unconfigured', false, '未配置']]) {
    data.effective_embedding = { status, managed: isManaged, label: null }
    await work.refresh()
    assert.deepEqual(work.modelCard('embedding'), { label, configured: false, managed: isManaged })
    assert.equal(work.overview.value.embedding.activeProfile?.id, isManaged ? undefined : editable.id)
  }
  data.effective_embedding = { ...managed, managed: false }
  await work.refresh()
  assert.deepEqual(work.modelCard('embedding'), { label: managed.label, configured: true, managed: false })
})

test('invalid effective metadata clears its own card, including on refresh or permission loss', async t => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const work = useModelConfigurations(async () => ({}))
  let effective = managed
  t.mock.method(globalThis, 'fetch', async url => url.endsWith('=embedding')
    ? effective === undefined ? { ok: false, status: 403 } : { ok: true, json: async () => ({ ...blank, effective_embedding: effective }) }
    : { ok: true, json: async () => blank })
  await work.changePurpose('embedding')
  for (const invalid of [null, { ...managed, label: '  ' }, { ...managed, label: 'x'.repeat(129) },
    { ...managed, status: 'unavailable' }, { ...managed, managed: 'yes' }, { ...managed, status: 'ready' },
    { ...managed, status: 'unconfigured', label: null }, { ...managed, profile_id: 1 }, { ...managed, endpoint: 'hidden' }, undefined]) {
    effective = invalid
    const pending = work.loadAllPurposesOverview()
    assert.equal(work.modelCard('embedding').configured, false)
    await pending
    assert.equal(work.overview.value.embedding, null)
    assert.equal(work.overviewState.value.embedding, 'error')
    assert.equal(work.modelCard('embedding').configured, false)
    assert.equal(work.overviewState.value.chat, 'ready')
  }
})

test('managed embedding rejects stale ordinary actions and skips even old preset bindings', async t => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const work = useModelConfigurations(async () => ({}))
  const calls = []
  const second = { ...editable, id: 13, label: '普通备选' }
  const data = { results: [editable, second], availability: [], effective_embedding: managed,
    bindings: [{ purpose: 'embedding', profile_id: editable.id, revision: 7 }] }
  const chat = { ...editable, purpose: 'chat', id: 1, label: '对话' }
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (options.method === 'POST') {
      calls.push([url, JSON.parse(options.body)])
      return { ok: true, json: async () => ({}) }
    }
    return { ok: true, json: async () => url.endsWith('=embedding') ? data
      : url.endsWith('=chat') ? { ...blank, results: [chat] } : blank }
  })
  await work.changePurpose('embedding')
  await work.loadAllPurposesOverview('embedding')
  const preset = work.saveCurrentPreset('新搭配')
  assert.equal(preset.bindings.embedding, null)
  assert.equal(JSON.stringify(preset).includes(managed.label), false)
  await work.applyPreset({ ...preset, bindings: { ...preset.bindings, embedding: { profile_id: second.id }, chat: { profile_id: chat.id } } })
  assert.deepEqual(calls, [['/api/model-configurations/1/activate/', { expected_revision: 0 }]])
  assert.match(work.notice.value, /跳过.*向量/)
  assert.equal(work.profiles.value.length, 0)
  work.copy(second)
  assert.equal(work.form.value.profile_id, null)
  await work.operate(second, 'activate')
  await work.operate(editable, 'disable')
  work.models.value = ['editable']
  work.form.value.model = 'editable'
  await work.save()
  assert.equal(await work.applyBatchSelection(['editable'], 'editable'), null)
  assert.equal(calls.length, 1)
  assert.equal(work.modelCard('embedding').label, managed.label)
})

test('the active connection probe never submits the old profile, credentials or endpoint', async t => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const work = useModelConfigurations(async () => ({}))
  const probes = []
  let result = { source: 'current_embedding', label: managed.label }
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (options.method !== 'POST') return { ok: true, json: async () => ({ ...blank, effective_embedding: managed }) }
    probes.push([url, JSON.parse(options.body)])
    return { ok: true, json: async () => result }
  })
  work.form.value = { profile_id: null, api_key: 'unused', endpoint: 'https://stale.example.test/v1', model: 'editable' }
  work.purpose.value = 'embedding'
  await work.refresh()
  assert.deepEqual(work.form.value, { profile_id: null, api_key: '', endpoint: '', model: '' })
  await work.testConnection()
  assert.deepEqual(probes, [['/api/model-configurations/test/', { purpose: 'embedding', use_current: true }]])
  assert.equal(work.error.value, '')
  assert.match(work.notice.value, /连接正常/)
  assert.deepEqual(work.models.value, [])
  result = { ...result, label: 'different' }
  await work.testConnection()
  assert.equal(work.notice.value, '')
  assert.ok(work.error.value)
})

test('an old embedding editor refreshes the managed snapshot on a targeted conflict without retrying', async t => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const work = useModelConfigurations(async () => ({}))
  let writes = 0
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (options.method !== 'POST') return { ok: true, json: async () => writes
      ? { ...blank, effective_embedding: managed } : { ...blank, results: [editable] } }
    writes++
    return { status: 409, ok: false, json: async () => ({ code: 'embedding_managed' }) }
  })
  await work.changePurpose('embedding')
  await work.operate(editable, 'activate')
  assert.equal(writes, 1)
  assert.equal(work.error.value, '')
  assert.equal(work.notice.value, '')
  assert.equal(work.modelCard('embedding').label, managed.label)
  assert.deepEqual(work.profiles.value, [])
})

test('a late probe cannot replace a different tab and a denied probe clears stale active state', async t => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const work = useModelConfigurations(async () => ({}))
  let release
  const gate = new Promise(r => { release = r })
  let calls = 0
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (options.method !== 'POST') return { ok: true, json: async () => url.endsWith('=embedding')
      ? { ...blank, effective_embedding: managed } : blank }
    if (++calls === 1) {
      await gate
      return { ok: true, json: async () => ({ source: 'current_embedding', label: managed.label }) }
    }
    return { ok: false, status: 403 }
  })
  await work.changePurpose('embedding')
  const pending = work.testConnection()
  await settle()
  await work.changePurpose('rerank')
  release()
  await pending
  assert.equal(work.notice.value, '')
  assert.equal(work.purpose.value, 'rerank')
  await work.changePurpose('embedding')
  await work.testConnection()
  assert.equal(work.modelCard('embedding').configured, false)
  assert.match(work.error.value, /权限/)
  assert.equal(work.notice.value, '')
})

test('an unrelated binding conflict still surfaces without auto-retrying the operation', async t => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const work = useModelConfigurations(async () => ({}))
  const requests = t.mock.method(globalThis, 'fetch', async (url, options) => options.method !== 'POST'
    ? { ok: true, json: async () => ({ ...blank, results: [editable] }) }
    : { ok: false, status: 409, json: async () => ({ detail: 'changed' }) })
  await work.changePurpose('embedding')
  await work.operate(editable, 'activate')
  assert.equal(requests.mock.callCount(), 2)
  assert.match(work.error.value, /配置已变更/)
})

test('legacy writer endpoints are not editable even if included as ordinary embedding profiles', async t => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const work = useModelConfigurations(async () => ({}))
  const legacy = { purpose: 'embedding_write', profile_id: 16, revision: 2 }
  const data = { bindings: [legacy], results: [{ ...editable, id: 16 }, editable],
    availability: [{ profile_id: 16, revision: 1, is_open: true, verified_at: null }] }
  const requests = t.mock.method(globalThis, 'fetch', async () => ({ ok: true, json: async () => data }))
  await work.changePurpose('embedding')
  assert.deepEqual(work.profiles.value, [editable])
  assert.deepEqual(work.overview.value.embedding.profiles, [editable])
  assert.deepEqual(work.availability.value, [])
  assert.equal(work.modelCard('embedding').configured, false)
  work.copy(data.results[0])
  assert.equal(work.form.value.profile_id, null)
  await work.operate(data.results[0], 'activate')
  assert.equal(requests.mock.callCount(), 1)
})

test('legacy writer is ignored, a broken inventory only affects its own card, and stale replies cannot repopulate it', async t => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const kinds = ['chat', 'embedding', 'classification', 'graph', 'rerank']
  const bindings = [...kinds, 'embedding_write'].map((purpose, i) => ({ purpose, profile_id: i + 1, revision: 2 }))
  const original = globalThis.fetch
  t.after(() => { globalThis.fetch = original })
  const work = useModelConfigurations(async () => ({}))
  let broken = 'graph', release
  globalThis.fetch = async (url, options) => {
    assert.notEqual(options.method, 'POST')
    const purpose = url.split('=')[1]
    const profile = { id: kinds.indexOf(purpose) + 1, purpose, model: 'demo', endpoint: 'http://example.test/v1', label: purpose }
    return { ok: true, json: async () => ({ purpose, results: [profile], availability: [],
      bindings: purpose === broken ? [...bindings, bindings[0]] : bindings, activation_purposes: kinds }) }
  }
  await Promise.all([work.refresh(), work.loadAllPurposesOverview()])
  assert.equal(work.error.value, '')
  assert.deepEqual(work.bindings.value.map(b => b.purpose), kinds)
  assert.equal(work.overview.value.rerank.activeProfile.label, 'rerank')
  assert.equal(work.overview.value.graph, null)
  assert.equal(work.overviewState.value.graph, 'error')
  assert.equal(work.saveCurrentPreset('incomplete'), null)
  broken = ''
  await work.changePurpose('graph')
  assert.equal(work.overviewState.value.graph, 'ready')
  assert.equal(work.overview.value.graph.activeProfile.label, 'graph')
  const ok = globalThis.fetch
  const gate = new Promise(resolve => { release = resolve })
  globalThis.fetch = async (...args) => { await gate; return ok(...args) }
  const pending = work.loadAllPurposesOverview()
  work.clear()
  release()
  await pending
  assert.ok(Object.values(work.overview.value).every(snapshot => snapshot === null))
})

test('local screening selects an independent binding and clears credentials when changing purpose', async () => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const calls = []
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, json: async () => options.method === 'POST' ? { id: 28 } : {
      results: [{ id: 27, purpose: 'classification', label: 'screen-a', endpoint: 'http://screen.test/v1', model: 'screen-a' }],
      bindings: [{ purpose: 'chat', profile_id: null, revision: 4 }, { purpose: 'classification', profile_id: 27, revision: 2 }],
      availability: [],
    } }
  }
  const work = useModelConfigurations(async () => ({ 'X-CSRFToken': 'screen-test' }))
  await work.changePurpose('classification')
  assert.equal(calls[0].url, '/api/model-configurations/?purpose=classification')
  work.form.value.api_key = 'synthetic-screen-key'
  work.models.value = ['screen-a'] // save() only accepts a model from the fetched catalog
  await work.save()
  const creation = JSON.parse(calls.find(call => call.options.method === 'POST').options.body)
  assert.equal(creation.purpose, 'classification')
  assert.equal(creation.model, 'screen-a')
  assert.deepEqual(JSON.parse(calls.find(call => call.url.endsWith('/28/activate/')).options.body), { expected_revision: 2 })
  assert.equal(work.form.value.api_key, '')
  assert.match(work.notice.value, /初筛/)
  work.form.value.api_key = 'another-synthetic-key'
  await work.changePurpose('chat')
  assert.equal(work.form.value.api_key, '')
})

test('model configuration sends an independent version and switches with current revision', async () => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const calls = []
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, json: async () => options.method === 'POST' ? { id: 8 } :
      { results: [{ id: 8, purpose: 'chat', label: 'chat-a', endpoint: 'http://chat.test/v1', model: 'chat-a' }],
        bindings: [{ purpose: 'chat', profile_id: 3, revision: 4 }], availability: [] } }
  }
  const work = useModelConfigurations(async () => ({ 'X-CSRFToken': 'model-test' }))
  await work.refresh()
  assert.equal(calls[0].url, '/api/model-configurations/?purpose=chat')
  work.models.value = ['replacement-model']
  work.form.value.model = 'replacement-model'
  await work.save()
  const creation = JSON.parse(calls.find(call => call.options.method === 'POST').options.body)
  assert.equal(creation.model, 'replacement-model')
  assert.equal(creation.purpose, 'chat')
  const activation = calls.find(call => call.url.endsWith('/8/activate/'))
  assert.deepEqual(JSON.parse(activation.options.body), { expected_revision: 4 })
  assert.equal(activation.options.headers['X-CSRFToken'], 'model-test')
})

test('catalog probe gets models without saving and clears key when leaving', async () => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options })
    return { ok: true, json: async () => ({ models: ['a', 'b'] }) }
  }
  const work = useModelConfigurations(async () => ({ 'X-CSRFToken': 'test' }))
  work.form.value.endpoint = 'http://localhost:8000'
  work.form.value.api_key = 'synthetic'
  await work.testConnection()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/api/model-configurations/test/')
  assert.deepEqual(JSON.parse(calls[0].options.body), { endpoint: 'http://localhost:8000', api_key: 'synthetic' })
  assert.equal(work.form.value.model, 'a')
  work.clear()
  assert.equal(work.form.value.api_key, '')
})

test('configuration access loss clears the visible model list and switching state', async () => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const work = useModelConfigurations(async () => ({}))
  work.profiles.value = [{ id: 7, endpoint: 'http://private.test' }]
  globalThis.fetch = async () => ({ ok: false, status: 403 })
  await work.refresh()
  assert.deepEqual(work.profiles.value, [])
  assert.ok(work.error.value)
  assert.equal(work.busy.value, false)
})

test('embedding configuration has an independent binding revision and keeps the form simple', async () => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const calls = []
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    return { ok: true, json: async () => options.method === 'POST' ? { id: 18 } : {
      results: [{ id: 17, purpose: 'embedding', label: 'embed-a', endpoint: 'http://embedding.test/v1', model: 'embed-a' }],
      bindings: [{ purpose: 'chat', profile_id: 11, revision: 4 }, { purpose: 'embedding', profile_id: 17, revision: 9 }],
      availability: [],
    } }
  }
  const work = useModelConfigurations(async () => ({ 'X-CSRFToken': 'embedding-test' }))
  await work.changePurpose('embedding')
  assert.equal(calls[0].url, '/api/model-configurations/?purpose=embedding')
  assert.deepEqual(work.profiles.value.map(profile => profile.id), [17])
  assert.equal(work.form.value.model, 'embed-a')
  work.models.value = ['embed-b']
  work.form.value.model = 'embed-b'
  work.form.value.api_key = 'synthetic-embedding-key'
  await work.save()
  const creation = JSON.parse(calls.find(call => call.options.method === 'POST').options.body)
  assert.deepEqual(creation, { endpoint: 'http://embedding.test/v1', api_key: 'synthetic-embedding-key', model: 'embed-b', profile_id: 17, purpose: 'embedding' })
  const activation = calls.find(call => call.url.endsWith('/18/activate/'))
  assert.deepEqual(JSON.parse(activation.options.body), { expected_revision: 9 })
  assert.equal(activation.options.headers['X-CSRFToken'], 'embedding-test')
  assert.equal(work.form.value.api_key, '')
  assert.match(work.notice.value, /旧索引等待重建/)
  assert.match(work.notice.value, /已发布文件和共享关系保留/)
})

test('switching purpose clears private inputs and ignores a late catalog', async () => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  let resolveCatalog
  let catalogSent
  const catalogReady = new Promise(resolve => { catalogSent = resolve })
  const catalog = new Promise(resolve => { resolveCatalog = resolve })
  globalThis.fetch = async (url) => {
    if (url.endsWith('/test/')) { catalogSent(); return catalog }
    return { ok: true, json: async () => ({ results: [], bindings: [], availability: [] }) }
  }
  const work = useModelConfigurations(async () => ({}))
  work.form.value = { endpoint: 'http://chat.test/v1', api_key: 'synthetic-chat-key', model: 'chat-a', profile_id: 3 }
  work.profiles.value = [{ id: 3, purpose: 'chat' }]
  work.bindings.value = [{ purpose: 'chat', profile_id: 3, revision: 4 }]
  work.models.value = ['old-catalog']
  const testing = work.testConnection()
  await catalogReady
  work.error.value = 'old error'; work.notice.value = 'old notice'
  await work.changePurpose('embedding')
  assert.deepEqual(work.form.value, { endpoint: '', api_key: '', model: '', profile_id: null })
  assert.deepEqual(work.models.value, [])
  assert.deepEqual(work.profiles.value, [])
  assert.deepEqual(work.bindings.value, [])
  assert.equal(work.error.value, '')
  assert.equal(work.notice.value, '')
  resolveCatalog({ ok: true, json: async () => ({ models: ['late-chat-model'] }) })
  await testing
  assert.deepEqual(work.models.value, [])
  assert.equal(work.form.value.model, '')
  assert.equal(work.notice.value, '')
  assert.equal(work.busy.value, false)
})

test('late configuration and error responses cannot overwrite the selected purpose', async () => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  let resolveChat
  const chat = new Promise(resolve => { resolveChat = resolve })
  globalThis.fetch = async (url) => url.endsWith('purpose=chat') ? chat : {
    ok: true, json: async () => ({ results: [{ id: 17, purpose: 'embedding', label: 'embed-a', endpoint: 'http://embedding.test/v1', model: 'embed-a' }],
      bindings: [{ purpose: 'embedding', profile_id: 17, revision: 9 }], availability: [] }),
  }
  const work = useModelConfigurations(async () => ({}))
  const refreshing = work.refresh()
  await work.changePurpose('embedding')
  resolveChat({ ok: false, status: 403 })
  await refreshing
  assert.equal(work.purpose.value, 'embedding')
  assert.equal(work.form.value.model, 'embed-a')
  assert.equal(work.bindings.value[0].revision, 9)
  assert.equal(work.error.value, '')
  assert.equal(work.busy.value, false)
})

test('a late successful list response cannot restore the previous purpose', async () => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  let resolveChat
  const chat = new Promise(resolve => { resolveChat = resolve })
  globalThis.fetch = async (url) => url.endsWith('purpose=chat') ? chat : {
    ok: true, json: async () => ({ results: [], bindings: [], availability: [] }),
  }
  const work = useModelConfigurations(async () => ({}))
  const refreshing = work.refresh()
  await work.changePurpose('embedding')
  resolveChat({ ok: true, json: async () => ({ results: [{ id: 3, purpose: 'chat', label: 'late', endpoint: 'http://chat.test/v1', model: 'late-chat-model' }],
    bindings: [{ purpose: 'chat', profile_id: 3, revision: 4 }], availability: [] }) })
  await refreshing
  assert.deepEqual(work.profiles.value, [])
  assert.deepEqual(work.bindings.value, [])
  assert.equal(work.form.value.model, '')
  assert.equal(work.error.value, '')
  assert.equal(work.busy.value, false)
})

test('switching purpose while saving cannot activate the old profile with the new revision', async () => {
  const { useModelConfigurations } = await import('./src/features/models/useModelConfigurations.ts')
  const calls = []
  let resolveSave
  let saveSent
  const saveReady = new Promise(resolve => { saveSent = resolve })
  const creation = new Promise(resolve => { resolveSave = resolve })
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options })
    if (options.method === 'POST') { saveSent(); return creation }
    return { ok: true, json: async () => ({ results: [], bindings: [{ purpose: 'embedding', profile_id: 17, revision: 9 }], availability: [] }) }
  }
  const work = useModelConfigurations(async () => ({}))
  work.bindings.value = [{ purpose: 'chat', profile_id: 3, revision: 4 }]
  work.form.value = { endpoint: 'http://chat.test/v1', api_key: 'synthetic-chat-key', model: 'chat-a', profile_id: 3 }
  // save() only accepts a model taken from the fetched catalog.
  work.models.value = ['chat-a']
  const saving = work.save()
  await saveReady
  await work.changePurpose('embedding')
  resolveSave({ ok: true, json: async () => ({ id: 8 }) })
  await saving
  assert.equal(calls.some(call => call.url.endsWith('/activate/')), false)
  assert.equal(work.purpose.value, 'embedding')
  assert.equal(work.form.value.api_key, '')
  assert.equal(work.error.value, '')
  assert.equal(work.notice.value, '')
})
