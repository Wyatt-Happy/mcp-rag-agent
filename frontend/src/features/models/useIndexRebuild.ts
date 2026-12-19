import { ref } from 'vue'

export type SearchIndexGeneration = {
  id: number; generation: number; status: 'building' | 'active' | 'failed' | 'superseded'
  embedding_version: string; embedding_dimension: number; model: string
  profile_id: number | null; binding_revision: number | null; chunk_count: number; error: string
}
export type SearchIndexState = {
  knowledge_base_id: number; can_rebuild: boolean; needs_rebuild: boolean
  active: SearchIndexGeneration | null; latest: SearchIndexGeneration | null
}

export function useIndexRebuild(getCsrf: () => Promise<Record<string, string>>) {
  const snapshot = ref<SearchIndexState | null>(null)
  const busy = ref(false)
  const error = ref('')
  const notice = ref('')
  let libraryId = 0
  let sequence = 0
  let controller: AbortController | null = null

  function close() {
    sequence += 1; controller?.abort(); controller = null; libraryId = 0
    snapshot.value = null; busy.value = false; error.value = ''; notice.value = ''
  }
  function endpoint() { return `/api/search/index/?knowledge_base_id=${libraryId}` }
  function validate(payload: SearchIndexState) {
    const generations = [payload?.active, payload?.latest].filter(item => item !== null)
    if (!payload || payload.knowledge_base_id !== libraryId || typeof payload.can_rebuild !== 'boolean'
        || typeof payload.needs_rebuild !== 'boolean' || generations.some(item => !item
          || !Number.isSafeInteger(item.id) || item.id < 1 || !Number.isSafeInteger(item.generation) || item.generation < 1
          || !['building', 'active', 'failed', 'superseded'].includes(item.status)
          || typeof item.model !== 'string') || payload.active && payload.active.status !== 'active') {
      throw new Error('索引状态与当前知识库不一致，请刷新')
    }
  }
  async function refresh() {
    if (busy.value || !libraryId) return
    const request = ++sequence
    controller?.abort(); controller = new AbortController()
    snapshot.value = null; busy.value = true; error.value = ''; notice.value = ''
    try {
      const response = await fetch(endpoint(), { credentials: 'same-origin', signal: controller.signal })
      if (request !== sequence) return
      if (!response.ok) throw new Error('索引状态无管理权限或暂不可用，请刷新')
      const payload = await response.json()
      if (request !== sequence) return
      validate(payload); snapshot.value = payload
    } catch (failure) {
      if (request === sequence) error.value = failure instanceof Error ? failure.message : '索引状态暂不可用'
    } finally { if (request === sequence) busy.value = false }
  }
  async function open(selectedLibrary: number | null | undefined) {
    close()
    if (!Number.isSafeInteger(selectedLibrary) || !selectedLibrary || selectedLibrary < 1) return
    libraryId = selectedLibrary
    await refresh()
  }
  async function rebuild() {
    if (busy.value || !snapshot.value?.can_rebuild || snapshot.value.latest?.status === 'building') return
    const request = ++sequence
    const url = endpoint()
    const payload = { knowledge_base_id: libraryId, expected_generation: snapshot.value.active?.generation ?? 0 }
    controller?.abort(); controller = new AbortController()
    busy.value = true; error.value = ''; notice.value = ''
    try {
      const csrf = await getCsrf()
      if (request !== sequence) return
      const response = await fetch(url, { method: 'POST', credentials: 'same-origin', signal: controller.signal,
        headers: { ...csrf, 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
      if (request !== sequence) return
      if (response.status === 409) {
        snapshot.value = null
        throw new Error('索引代次或语义检索配置已变更，请刷新索引状态后重建')
      }
      if (response.status === 503) {
        const failed = await response.json()
        if (request !== sequence) return
        if (!failed || !Object.hasOwn(failed, 'knowledge_base_id')) {
          snapshot.value = null
          error.value = '索引重建服务暂不可用，请刷新状态后重试'
          return
        }
        validate(failed); snapshot.value = failed
        error.value = '索引重建失败，旧索引未切换；请刷新状态后重试'
        return
      }
      if (!response.ok) {
        snapshot.value = null
        throw new Error('索引重建无管理权限或暂不可用，请刷新')
      }
      const updated = await response.json()
      if (request !== sequence) return
      validate(updated); snapshot.value = updated
      notice.value = updated.latest?.status === 'building' ? '正在构建索引，请稍后刷新状态'
        : updated.active && updated.active.generation > payload.expected_generation
          ? '索引重建完成，已切换至新索引' : '尚未确认索引切换，请刷新状态'
    } catch (failure) {
      if (request === sequence) {
        snapshot.value = null
        error.value = failure instanceof Error ? failure.message : '未确认索引重建结果，请刷新状态'
      }
    } finally { if (request === sequence) busy.value = false }
  }
  return { snapshot, busy, error, notice, open, close, refresh, rebuild }
}
