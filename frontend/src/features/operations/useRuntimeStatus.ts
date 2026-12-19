import { ref } from 'vue'

export function useRuntimeStatus() {
  const snapshot = ref<any>(null); const error = ref(''); const loading = ref(false)
  let libraryId = ''; let generation = 0; let requestId = 0
  function setScope(value: string) {
    generation += 1; libraryId = value; snapshot.value = null; error.value = ''; loading.value = false
  }
  async function refresh() {
    snapshot.value = null; error.value = ''
    if (!libraryId) return
    const scope = generation; const attempt = ++requestId; loading.value = true
    try {
      const response = await fetch(`/api/operations/runtime/?knowledge_base_id=${encodeURIComponent(libraryId)}`, {
        credentials: 'same-origin', signal: AbortSignal.timeout(30_000) })
      if (!response.ok) throw new Error(response.status === 503 ? '运行状态暂不可用' : '运行状态不可见或访问权限已变化')
      const data = await response.json()
      if (scope !== generation || attempt !== requestId) return
      if (data.knowledge_base_id !== Number(libraryId) || !data.groups || !data.probes) throw new Error('运行状态响应不可用')
      snapshot.value = data
    } catch (failure) {
      if (scope === generation && attempt === requestId) error.value = failure instanceof Error ? failure.message : '运行状态暂不可用'
    } finally { if (scope === generation && attempt === requestId) loading.value = false }
  }
  return { snapshot, error, loading, setScope, refresh }
}
