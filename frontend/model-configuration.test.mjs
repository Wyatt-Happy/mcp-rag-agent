import { test } from 'node:test'
import assert from 'node:assert/strict'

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
