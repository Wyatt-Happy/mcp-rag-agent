import { computed, ref } from 'vue'

export type ModelPurpose = 'chat' | 'embedding' | 'classification' | 'graph' | 'rerank'
type Purpose = ModelPurpose
const purposes: string[] = ['chat', 'embedding', 'classification', 'graph', 'rerank']
export type ModelProfile = { id: number; purpose: Purpose; label: string; endpoint: string; model: string }
type Profile = ModelProfile
type Binding = { purpose: string; profile_id: number | null; revision: number }
type Availability = { profile_id: number; is_open: boolean; revision: number; verified_at: string | null }
type RegisteredModel = { id: string; label: string; models: string[] }
type EffectiveEmbedding =
  | { status: 'configured'; managed: boolean; label: string }
  | { status: 'unconfigured'; managed: false; label: null }
  | { status: 'unavailable'; managed: boolean; label: null }
type Inventory = { results: Profile[]; bindings: Binding[]; availability: Availability[]; registered_models?: RegisteredModel[]; activation_purposes?: Purpose[]; effective_embedding?: EffectiveEmbedding }
type ReadState = 'loading' | 'ready' | 'error'
export type PurposeSnapshot = {
  purpose: Purpose
  activeProfile: Profile | null
  effectiveEmbedding?: EffectiveEmbedding
  bindingRevision: number
  openCount: number
  openProfileIds: number[]
  profiles: Profile[]
  availability: Availability[]
}
export type ModelPreset = {
  id: string
  name: string
  updatedAt: string
  bindings: Record<Purpose, { profile_id: number; label: string; model: string; endpoint: string } | null>
  openChatProfileIds: number[]
}
export type BatchProgress = { done: number; total: number; current: string; succeeded: string[]; failed: Array<{ model: string; message: string }> }
type Callbacks = { changed?: () => void; identityExpired?: () => void }

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}
function integer(value: unknown, minimum = 0): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum
}
function text(value: unknown, limit: number): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= limit && !/[\u0000-\u001f]/u.test(value)
}
function effectiveEmbedding(value: unknown): value is EffectiveEmbedding {
  if (!record(value) || typeof value.managed !== 'boolean' || Object.keys(value).length !== 3) return false
  if (value.status === 'configured') return text(value.label, 128) && value.label.trim().length > 0
  return value.label === null && (value.status === 'unavailable' || (value.status === 'unconfigured' && !value.managed))
}
function inventory(value: unknown, requested: Purpose): value is Inventory {
  if (!record(value) || !Array.isArray(value.results) || value.results.length > 100
    || (value.purpose !== undefined && value.purpose !== requested)
    || ('effective_embedding' in value && (requested !== 'embedding' || !effectiveEmbedding(value.effective_embedding)))
    || !Array.isArray(value.bindings) || value.bindings.length > purposes.length + 1
    || !Array.isArray(value.availability) || value.availability.length > 100) return false
  const enabled = value.activation_purposes ?? purposes
  if (!Array.isArray(enabled) || !enabled.includes(requested) || new Set(enabled).size !== enabled.length
    || !enabled.every(p => purposes.includes(p))) return false
  const ids = new Set<number>()
  for (const profile of value.results) {
    if (!record(profile) || !integer(profile.id, 1) || ids.has(profile.id)
      || profile.purpose !== requested
      || !text(profile.label, 100) || !text(profile.endpoint, 500) || !text(profile.model, 128)
      || 'secret_ref' in profile || 'api_key' in profile || 'encrypted_api_key' in profile) return false
    ids.add(profile.id)
  }
  if (value.registered_models !== undefined && (!Array.isArray(value.registered_models)
    || value.registered_models.length > 8 || !value.registered_models.every(row => record(row)
      && text(row.id, 128) && text(row.label, 100) && Array.isArray(row.models)
      && row.models.length > 0 && row.models.length <= 8
      && row.models.every((model: unknown) => text(model, 128))
      && new Set(row.models).size === row.models.length))) return false
  // Older servers also returned the internal write binding alongside the display purposes.
  return value.bindings.every(row => record(row) && (row.purpose === 'embedding_write' || enabled.includes(row.purpose))
    && (row.profile_id === null || integer(row.profile_id, 1)) && integer(row.revision))
    && new Set(value.bindings.map(row => row.purpose)).size === value.bindings.length
    && value.availability.every(row => record(row) && integer(row.profile_id, 1)
      && typeof row.is_open === 'boolean' && integer(row.revision)
      && (row.verified_at === null || text(row.verified_at, 64)))
}

function editableInventory(data: Inventory): Inventory {
  // Older responses can contain both a managed writer and retired reader profiles.
  if (data.effective_embedding?.managed) {
    return { ...data, results: [], registered_models: [], availability: [],
      bindings: data.bindings.filter(row => row.purpose !== 'embedding_write' && row.purpose !== 'embedding') }
  }
  const writer = data.bindings.find(row => row.purpose === 'embedding_write')
  if (!writer) return data
  return {
    ...data,
    bindings: data.bindings.filter(row => row.purpose !== 'embedding_write'),
    results: data.results.filter(profile => profile.id !== writer.profile_id),
    availability: data.availability.filter(row => row.profile_id !== writer.profile_id),
  }
}

export function useModelConfigurations(getCsrf: () => Promise<Record<string, string>>, callbacks: Callbacks = {}) {
  const purpose = ref<Purpose>('chat')
  const profiles = ref<Profile[]>([])
  const bindings = ref<Binding[]>([])
  const availability = ref<Availability[]>([])
  const registeredModels = ref<RegisteredModel[]>([])
  const models = ref<string[]>([])
  const modelOptions = computed(() => [
    ...registeredModels.value.filter(option => !option.models.some(model => models.value.includes(model)))
      .map(option => ({ id: option.id, label: option.label })),
    ...models.value.map(model => ({ id: model,
      label: registeredModels.value.find(option => option.models.includes(model))?.label ?? model })),
  ])
  const busy = ref(false)
  const error = ref('')
  const notice = ref('')
  const form = ref({ endpoint: '', api_key: '', model: '', profile_id: null as number | null })
  const overview = ref<Record<Purpose, PurposeSnapshot | null>>({
    chat: null, embedding: null, classification: null, graph: null, rerank: null,
  })
  const overviewState = ref<Record<Purpose, ReadState>>({
    chat: 'loading', embedding: 'loading', classification: 'loading', graph: 'loading', rerank: 'loading',
  })
  const enabledPurposes = ref<Purpose[]>([...purposes] as Purpose[])
  const overviewComplete = computed(() => enabledPurposes.value.every(p => overviewState.value[p] === 'ready'))
  const managedEmbedding = computed(() => {
    const effective = overview.value.embedding?.effectiveEmbedding
    return purpose.value === 'embedding' && overviewState.value.embedding === 'ready' && effective?.managed
      ? effective : null
  })
  const cardEpoch = { chat: 0, embedding: 0, classification: 0, graph: 0, rerank: 0 }
  const presets = ref<ModelPreset[]>([])
  const batchProgress = ref<BatchProgress | null>(null)
  let epoch = 0
  let controller: AbortController | null = null
  let currentOwnerId: number | null = null

  // The active profile is the editable binding. Only the server can identify the actual index writer.
  function modelCard(p: Purpose) {
    const state = overviewState.value[p]
    if (state !== 'ready') return { label: state === 'error' ? '读取失败，点击重试' : '读取中…', configured: false, managed: false }
    const snapshot = overview.value[p]
    const effective = snapshot?.effectiveEmbedding
    if (effective) return {
      label: effective.label ?? (effective.status === 'unavailable' ? '暂不可用' : '未配置'),
      configured: effective.status === 'configured',
      managed: effective.managed,
    }
    return { label: snapshot?.activeProfile?.label ?? '未配置', configured: !!snapshot?.activeProfile, managed: false }
  }
  function skipPresetBinding(p: Purpose) {
    const effective = overview.value[p]?.effectiveEmbedding
    return effective?.managed || effective?.status === 'unavailable'
  }
  function ordinaryBindingNotice(p: Purpose) {
    return overview.value[p]?.effectiveEmbedding?.status === 'unavailable' ? '已保存，向量模型暂不可用。' : ''
  }

  function presetKey(ownerId: number) {
    return `mcp-rag:model-presets:v1:${ownerId}`
  }
  function loadPresets(ownerId?: number | null) {
    if (typeof ownerId !== 'number' || !Number.isSafeInteger(ownerId) || ownerId < 1) {
      currentOwnerId = null; presets.value = []; return
    }
    currentOwnerId = ownerId
    try {
      const raw = globalThis.localStorage?.getItem(presetKey(ownerId))
      if (!raw) { presets.value = []; return }
      const parsed: unknown = JSON.parse(raw)
      if (!Array.isArray(parsed)) { presets.value = []; return }
      presets.value = parsed.filter((item): item is ModelPreset =>
        record(item) && text(item.id, 80) && text(item.name, 60) && text(item.updatedAt, 40)
        && record(item.bindings) && Array.isArray(item.openChatProfileIds)
        && item.openChatProfileIds.every(id => integer(id, 1))
        && purposes.every(p => {
          const entry = (item.bindings as Record<string, unknown>)[p]
          return entry === null || entry === undefined || (record(entry)
            && integer(entry.profile_id, 1) && text(entry.label, 100)
            && text(entry.model, 128) && text(entry.endpoint, 500)
            && !('api_key' in entry) && !('secret_ref' in entry))
        }))
    } catch {
      presets.value = []
    }
  }
  function persistPresets() {
    if (currentOwnerId === null) return
    try {
      globalThis.localStorage?.setItem(presetKey(currentOwnerId), JSON.stringify(presets.value.slice(0, 20)))
    } catch { /* ignore storage quota errors */ }
  }
  function saveCurrentPreset(name: string): ModelPreset | null {
    const trimmed = name.trim().slice(0, 60)
    if (!trimmed || !overviewComplete.value) return null
    const nextBindings = {} as ModelPreset['bindings']
    for (const p of purposes as Purpose[]) {
      const snap = overview.value[p]
      const active = skipPresetBinding(p) ? null : snap?.activeProfile
      nextBindings[p] = active ? {
        profile_id: active.id, label: active.label, model: active.model, endpoint: active.endpoint,
      } : null
    }
    const openChatProfileIds = overview.value.chat?.openProfileIds ? [...overview.value.chat.openProfileIds] : []
    const preset: ModelPreset = {
      id: `preset-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      name: trimmed,
      updatedAt: new Date().toISOString(),
      bindings: nextBindings,
      openChatProfileIds,
    }
    presets.value = [preset, ...presets.value.filter(item => item.name !== trimmed)].slice(0, 20)
    persistPresets()
    notice.value = `已保存搭配方案「${trimmed}」。`
    return preset
  }
  function renamePreset(id: string, name: string) {
    const trimmed = name.trim().slice(0, 60)
    if (!trimmed) return
    presets.value = presets.value.map(item => item.id === id ? { ...item, name: trimmed, updatedAt: new Date().toISOString() } : item)
    persistPresets()
  }
  function deletePreset(id: string) {
    presets.value = presets.value.filter(item => item.id !== id)
    persistPresets()
  }
  function setSnapshot(p: Purpose, data: Inventory) {
    if (data.activation_purposes) enabledPurposes.value = [...data.activation_purposes]
    const binding = data.bindings.find(item => item.purpose === p)
    const activeProfile = data.results.find(item => item.id === binding?.profile_id) ?? null
    const openProfileIds = p === 'chat' ? data.availability.filter(item => item.is_open).map(item => item.profile_id) : []
    overview.value[p] = { purpose: p, activeProfile, effectiveEmbedding: data.effective_embedding, bindingRevision: binding?.revision ?? 0,
      openCount: openProfileIds.length, openProfileIds, profiles: data.results, availability: data.availability }
    overviewState.value[p] = 'ready'
  }
  function finishSnapshot(p: Purpose, request: number) {
    if (request !== cardEpoch[p] || overviewState.value[p] === 'ready') return
    overview.value[p] = null
    overviewState.value[p] = 'error'
  }
  async function loadAllPurposesOverview(skip?: Purpose) {
    await Promise.all(enabledPurposes.value.filter(p => p !== skip).map(async p => {
      const req = ++cardEpoch[p]
      overviewState.value[p] = 'loading'
      try {
        const res = await fetch(`/api/model-configurations/?purpose=${p}`, { credentials: 'same-origin', cache: 'no-store' })
        if (req !== cardEpoch[p]) return
        if (res.status === 401) { callbacks.identityExpired?.(); return }
        if (!res.ok) return
        const data: unknown = await res.json()
        if (req === cardEpoch[p] && inventory(data, p)) setSnapshot(p, editableInventory(data))
      } catch { /* the failed card can be retried without leaving the page */ }
      finally { finishSnapshot(p, req) }
    }))
  }

  function clear() {
    enabledPurposes.value = [...purposes] as Purpose[]
    for (const p of enabledPurposes.value) {
      ++cardEpoch[p]
      overview.value[p] = null
      overviewState.value[p] = 'loading'
    }
    purpose.value = 'chat'
    clearEditor()
  }
  function clearEditor() {
    epoch += 1; controller?.abort(); controller = null
    profiles.value = []; bindings.value = []; availability.value = []; registeredModels.value = []; models.value = []
    busy.value = false; error.value = ''; notice.value = ''
    form.value = { endpoint: '', api_key: '', model: '', profile_id: null }
  }
  async function changePurpose(next: string) {
    if (!enabledPurposes.value.includes(next as Purpose)) return
    if (next === purpose.value) {
      if (overviewState.value[purpose.value] === 'error') await refresh()
      return
    }
    purpose.value = next as Purpose; clearEditor(); await refresh()
  }
  function registeredOption(model: string) {
    return registeredModels.value.find(option => option.id === model || option.models.includes(model))
  }
  function isRegistered(model: string) { return registeredOption(model) !== undefined }
  function modelLabel(model: string) { return registeredOption(model)?.label ?? model }
  function editableTarget(id: number | null) {
    if (purpose.value !== 'embedding') return true
    return !managedEmbedding.value && overviewState.value.embedding === 'ready'
      && (id === null || overview.value.embedding?.profiles.some(p => p.id === id))
  }
  function copy(profile: Profile) {
    if (busy.value || profile.purpose !== purpose.value || !editableTarget(profile.id)) return
    models.value = []; notice.value = ''; error.value = ''
    form.value = { endpoint: profile.endpoint, model: registeredOption(profile.model)?.id ?? profile.model,
      api_key: '', profile_id: profile.id }
  }
  async function refresh() {
    const request = ++epoch
    const requestedPurpose = purpose.value
    if (managedEmbedding.value && !busy.value) notice.value = ''
    const cardRequest = ++cardEpoch[requestedPurpose]
    overviewState.value[requestedPurpose] = 'loading'
    controller?.abort(); const pending = new AbortController(); controller = pending
    busy.value = true; error.value = ''; profiles.value = []; bindings.value = []; availability.value = []
    try {
      const response = await fetch(`/api/model-configurations/?purpose=${requestedPurpose}`, {
        credentials: 'same-origin', cache: 'no-store', signal: pending.signal,
      })
      if (request !== epoch) return
      if (response.status === 401) { callbacks.identityExpired?.(); throw new Error('登录已失效，请重新登录。') }
      if (!response.ok) throw new Error('无法加载模型配置，请确认管理权限后重试。')
      const raw: unknown = await response.json()
      if (request !== epoch) return
      if (!inventory(raw, requestedPurpose)) throw new Error('无法识别模型配置，请重新读取。')
      const data = editableInventory(raw)
      if (cardEpoch[requestedPurpose] === cardRequest) setSnapshot(requestedPurpose, data)
      profiles.value = data.results; bindings.value = data.bindings; availability.value = data.availability
      registeredModels.value = data.registered_models ?? []
      if (requestedPurpose === 'embedding' && (data.effective_embedding?.managed
        || form.value.profile_id !== null && !data.results.some(p => p.id === form.value.profile_id))) {
        form.value = { endpoint: '', api_key: '', model: '', profile_id: null }
        models.value = []
      }
      if (form.value.profile_id === null && !skipPresetBinding(requestedPurpose)) {
        const activeId = data.bindings.find(item => item.purpose === requestedPurpose)?.profile_id
        const active = data.results.find(item => item.id === activeId)
        if (active) form.value = { endpoint: active.endpoint, model: registeredOption(active.model)?.id ?? active.model,
          api_key: '', profile_id: active.id }
      }
    } catch (failure) {
      if (request === epoch && !pending.signal.aborted) error.value = failure instanceof Error ? failure.message : '加载失败，请重试。'
    } finally {
      if (request === epoch) { busy.value = false; controller = null }
      finishSnapshot(requestedPurpose, cardRequest)
    }
  }
  async function post(url: string, payload: unknown, request: number): Promise<unknown> {
    const headers = await getCsrf()
    if (request !== epoch) throw new Error('操作已取消。')
    const pending = new AbortController(); controller = pending
    const response = await fetch(url, { method: 'POST', credentials: 'same-origin', signal: pending.signal,
      headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
    if (request !== epoch) throw new Error('操作已取消。')
    if (response.status === 401) { callbacks.identityExpired?.(); throw new Error('登录已失效，请重新登录。') }
    if (response.status === 409 && purpose.value === 'embedding') {
      let conflict: unknown
      try { conflict = await response.json() } catch { /* use the ordinary conflict message */ }
      if (request === epoch && record(conflict) && (conflict.code === 'embedding_managed' || conflict.code === 'embedding_changed')) {
        // Reread once. Never replay a stale write or report that it succeeded.
        await refresh()
        throw new Error('向量配置已更新。')
      }
    }
    if (!response.ok && url.endsWith('/test/') && managedEmbedding.value) {
      if (response.status === 403) {
        ++cardEpoch.embedding
        overview.value.embedding = null
        overviewState.value.embedding = 'error'
        throw new Error('没有模型管理权限。')
      }
      throw new Error('向量服务连接失败。')
    }
    if (!response.ok) throw new Error(response.status === 409 ? '配置已变更或验证未通过，请刷新后重试。'
      : url.endsWith('/test/') ? '连接失败，请检查 API 地址、Key 和服务状态。' : '操作未生效，请确认管理权限、地址和模型能力。')
    const data: unknown = await response.json()
    if (request !== epoch) throw new Error('操作已取消。')
    controller = null
    return data
  }
  function credentialsChanged() {
    const registered = registeredOption(form.value.model)
    models.value = []; form.value.model = registered?.id ?? ''; notice.value = ''
  }
  async function testConnection() {
    const current = managedEmbedding.value
    if (busy.value || (current ? current.status !== 'configured' : !editableTarget(form.value.profile_id))) return
    const request = epoch
    const { endpoint, api_key, profile_id, model } = form.value
    const requestedPurpose = purpose.value
    busy.value = true; error.value = ''; notice.value = ''; models.value = []
    try {
      if (current) {
        const result = await post('/api/model-configurations/test/', { purpose: 'embedding', use_current: true }, request)
        if (request !== epoch || managedEmbedding.value !== current) return
        if (!record(result) || result.source !== 'current_embedding' || result.label !== current.label) {
          throw new Error('向量模型已变更，请刷新。')
        }
        notice.value = result.demo === true ? '演示模式，未连接实际模型。' : '连接正常。'
        return
      }
      const data = await post('/api/model-configurations/test/', {
        endpoint, api_key, ...(profile_id ? { profile_id } : {}),
        ...(requestedPurpose === 'embedding' ? { purpose: requestedPurpose, ...(model ? { model } : {}) } : {}),
      }, request)
      if (request !== epoch || endpoint !== form.value.endpoint || api_key !== form.value.api_key
        || requestedPurpose !== purpose.value || model !== form.value.model) return
      if (!record(data) || !Array.isArray(data.models) || data.models.length > 256 || !data.models.length
        || !data.models.every((item: unknown): item is string => text(item, 128)) || new Set(data.models).size !== data.models.length) throw new Error('模型目录无效，请重试。')
      const registered = registeredOption(model)
      if (registered ? data.source !== 'registered_artifact' || data.models.length !== 1
        || !data.models.every((item: string) => registered.models.includes(item))
        : data.source !== undefined && data.source !== 'remote_catalog') throw new Error('模型来源验证未通过，请重试。')
      models.value = data.models
      if (!models.value.includes(form.value.model)) form.value.model = models.value[0] ?? ''
      notice.value = registered ? '本地已登记模型的连通性验证通过；启用前会再次验证。'
        : '已获取目录；开放或启用前还会验证模型能力。'
    } catch (failure) {
      if (request === epoch) error.value = failure instanceof Error ? failure.message : '连接失败，请重试。'
    } finally { if (request === epoch) { busy.value = false; controller = null } }
  }
  function bindingRevision() { return bindings.value.find(item => item.purpose === purpose.value)?.revision ?? 0 }
  function availabilityRevision(id: number) { return availability.value.find(item => item.profile_id === id)?.revision ?? 0 }
  function isOpen(id: number) { return availability.value.some(item => item.profile_id === id && item.is_open) }
  function isCurrent(id: number) { return bindings.value.some(item => item.purpose === purpose.value && item.profile_id === id) }
  async function save(mode: 'replace' | 'open' = 'replace') {
    if (busy.value || !editableTarget(form.value.profile_id) || !models.value.includes(form.value.model) || mode === 'open' && purpose.value !== 'chat') return
    const request = epoch
    const requestedPurpose = purpose.value
    const expectedRevision = bindingRevision()
    busy.value = true; error.value = ''; notice.value = ''
    try {
      const profile = await post('/api/model-configurations/', { ...form.value, purpose: requestedPurpose }, request)
      if (!record(profile) || !integer(profile.id, 1)) throw new Error('配置响应无效，请刷新确认后重试。')
      await post(`/api/model-configurations/${profile.id}/${mode === 'open' ? 'open' : 'activate'}/`, {
        expected_revision: mode === 'open' ? 0 : expectedRevision,
      }, request)
      if (request !== epoch) return
      form.value.api_key = ''; form.value.profile_id = profile.id
      notice.value = requestedPurpose === 'embedding' ? ordinaryBindingNotice(requestedPurpose) || '已启用。相关旧索引等待重建，已发布文件和共享关系保留。'
        : requestedPurpose === 'graph' ? '已启用。图谱抽取在北京时间 22:00 至次日 06:00 运行，文件内容会发送到该模型。'
        : requestedPurpose === 'rerank' ? '已启用。之后的检索会先经过该模型重新排序。'
        : requestedPurpose === 'classification' ? '已启用。之后上传的文件由该模型做内容初筛。'
        : mode === 'open' ? '已验证并开放，用户可在后续问答中选择。'
        : '已验证并设为默认，依赖原模型的生成已中断。'
      callbacks.changed?.(); await refresh()
    } catch (failure) {
      if (request === epoch) error.value = failure instanceof Error ? failure.message : '保存失败，请刷新确认。'
    } finally { if (request === epoch) { busy.value = false; form.value.api_key = '' } }
  }
  async function operate(profile: Profile, action: 'open' | 'activate' | 'disable') {
    if (busy.value || profile.purpose !== purpose.value || !editableTarget(profile.id) || action === 'open' && purpose.value !== 'chat') return
    const request = epoch
    const expected = action === 'open' || action === 'disable' && purpose.value === 'chat'
      ? availabilityRevision(profile.id) : bindingRevision()
    busy.value = true; error.value = ''; notice.value = ''
    try {
      await post(`/api/model-configurations/${profile.id}/${action}/`, { expected_revision: expected }, request)
      if (request !== epoch) return
      notice.value = ordinaryBindingNotice(purpose.value) || (action === 'open' ? '模型已验证并开放。' : action === 'disable'
        ? '模型已停用，依赖它的在途任务已中断。' : purpose.value === 'embedding'
          ? '已切换语义模型，相关索引等待重建。' : '默认模型已切换。')
      callbacks.changed?.(); await refresh(); void loadAllPurposesOverview(purpose.value)
    } catch (failure) {
      if (request === epoch) error.value = failure instanceof Error ? failure.message : '操作失败，请刷新确认。'
    } finally { if (request === epoch) { busy.value = false; controller = null } }
  }
  async function applyBatchSelection(selectedModels: string[], defaultModel: string | null): Promise<BatchProgress | null> {
    if (busy.value || !editableTarget(form.value.profile_id) || !selectedModels.length) return null
    const unique = [...new Set(selectedModels.filter(m => models.value.includes(m)))]
    if (!unique.length) return null
    const request = epoch
    const requestedPurpose = purpose.value
    const endpoint = form.value.endpoint.trim()
    const apiKey = form.value.api_key
    const seedProfileId = form.value.profile_id
    const targetDefault = requestedPurpose === 'chat'
      ? (defaultModel && unique.includes(defaultModel) ? defaultModel : unique[0]!)
      : unique[0]!
    let currentBindingRev = bindingRevision()
    const progress: BatchProgress = { done: 0, total: unique.length, current: '', succeeded: [], failed: [] }
    batchProgress.value = { ...progress }
    busy.value = true; error.value = ''; notice.value = ''
    try {
      for (const modelName of unique) {
        if (request !== epoch) return null
        progress.current = modelName
        batchProgress.value = { ...progress, succeeded: [...progress.succeeded], failed: [...progress.failed] }
        try {
          const existing = profiles.value.find(p => p.purpose === requestedPurpose && p.endpoint === endpoint && p.model === modelName && editableTarget(p.id))
          let targetId: number
          if (existing) {
            targetId = existing.id
            if (apiKey) {
              const updated = await post('/api/model-configurations/', {
                endpoint, api_key: apiKey, model: modelName, profile_id: existing.id, purpose: requestedPurpose,
              }, request)
              if (record(updated) && integer(updated.id, 1)) targetId = updated.id
            }
          } else {
            const payload: Record<string, unknown> = { endpoint, api_key: apiKey, model: modelName, purpose: requestedPurpose }
            if (!apiKey && seedProfileId) payload.profile_id = seedProfileId
            const created = await post('/api/model-configurations/', payload, request)
            if (!record(created) || !integer(created.id, 1)) throw new Error('配置响应无效')
            targetId = created.id
          }
          if (requestedPurpose === 'chat') {
            const availRev = existing ? availabilityRevision(existing.id) : 0
            if (modelName === targetDefault) {
              const activated = await post(`/api/model-configurations/${targetId}/activate/`, { expected_revision: currentBindingRev }, request)
              if (record(activated) && integer(activated.revision)) currentBindingRev = activated.revision
              if (!isOpen(targetId)) {
                await post(`/api/model-configurations/${targetId}/open/`, { expected_revision: availRev }, request)
              }
            } else if (!existing || !isOpen(targetId)) {
              await post(`/api/model-configurations/${targetId}/open/`, { expected_revision: availRev }, request)
            }
          } else {
            const activated = await post(`/api/model-configurations/${targetId}/activate/`, { expected_revision: currentBindingRev }, request)
            if (record(activated) && integer(activated.revision)) currentBindingRev = activated.revision
          }
          progress.succeeded.push(modelName)
        } catch (failure) {
          if (request !== epoch) return null
          progress.failed.push({
            model: modelName,
            message: failure instanceof Error ? failure.message : '验证失败',
          })
        }
        progress.done += 1
        batchProgress.value = { ...progress, succeeded: [...progress.succeeded], failed: [...progress.failed] }
      }
      if (request !== epoch) return null
      form.value.api_key = ''
      if (progress.failed.length === 0) {
        notice.value = requestedPurpose === 'chat'
          ? `已验证并开放 ${progress.succeeded.length} 个模型，默认模型：${targetDefault}。`
          : ordinaryBindingNotice(requestedPurpose) || `已验证并启用 ${targetDefault}。`
      } else {
        notice.value = progress.succeeded.length ? `已完成 ${progress.succeeded.length} 个模型，另有 ${progress.failed.length} 个未通过验证。` : ''
        error.value = `${progress.failed.length} 个模型未能通过验证：${progress.failed.map(f => f.model).join('、')}`
      }
      callbacks.changed?.()
      await refresh()
      void loadAllPurposesOverview(purpose.value)
      return { ...progress }
    } finally {
      if (request === epoch) { busy.value = false; controller = null; form.value.api_key = '' }
    }
  }
  async function applyPreset(preset: ModelPreset) {
    if (busy.value) return
    const request = epoch
    busy.value = true; error.value = ''; notice.value = ''
    let switched = 0
    const failed: string[] = []
    try {
      await loadAllPurposesOverview()
      if (request !== epoch) return
      if (!overviewComplete.value) { error.value = '部分配置未能读取，重试成功后再切换。'; return }
      const skippedEmbedding = !!preset.bindings.embedding && skipPresetBinding('embedding')
      for (const p of purposes as Purpose[]) {
        if (request !== epoch) return
        const target = preset.bindings[p]
        if (!target || skipPresetBinding(p)) continue
        const snap = overview.value[p]
        if (!snap || !snap.profiles.some(profile => profile.id === target.profile_id)) { failed.push(p); continue }
        if (snap?.activeProfile?.id === target.profile_id) continue
        try {
          await post(`/api/model-configurations/${target.profile_id}/activate/`, {
            expected_revision: snap?.bindingRevision ?? 0,
          }, request)
          switched += 1
        } catch {
          failed.push(p)
        }
      }
      if (preset.openChatProfileIds.length && overview.value.chat) {
        const chatSnap = overview.value.chat
        for (const id of preset.openChatProfileIds) {
          if (request !== epoch) return
          if (chatSnap.openProfileIds.includes(id)) continue
          if (!chatSnap.profiles.some(profile => profile.id === id)) continue
          const availRev = chatSnap.availability.find(a => a.profile_id === id)?.revision ?? 0
          try {
            await post(`/api/model-configurations/${id}/open/`, { expected_revision: availRev }, request)
            switched += 1
          } catch {
            if (!failed.includes('chat')) failed.push('chat')
          }
        }
      }
      if (request !== epoch) return
      if (failed.length) {
        error.value = `搭配「${preset.name}」部分生效，以下用途未切换：${failed.join('、')}`
      } else if (skippedEmbedding) {
        notice.value = `已跳过向量绑定，其他用途变更 ${switched} 项。`
      } else {
        notice.value = switched > 0 ? `已切换至搭配方案「${preset.name}」（变更 ${switched} 项）。` : `当前已处于搭配方案「${preset.name}」。`
      }
      callbacks.changed?.()
      await refresh()
      await loadAllPurposesOverview(purpose.value)
    } finally {
      if (request === epoch) { busy.value = false; controller = null }
    }
  }
  return { purpose, profiles, bindings, availability, models, modelOptions, busy, error, notice, form,
    overview, overviewState, overviewComplete, enabledPurposes, presets, batchProgress,
    refresh, save, testConnection, copy, clear, changePurpose, credentialsChanged, operate,
    isOpen, isCurrent, isRegistered, modelLabel, modelCard, skipPresetBinding, managedEmbedding,
    loadPresets, saveCurrentPreset, renamePreset, deletePreset, loadAllPurposesOverview, applyBatchSelection, applyPreset }
}
