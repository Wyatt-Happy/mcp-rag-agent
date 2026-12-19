<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { managementRequest } from '../administration/managementHttp'
import UiIcon from '../../ui/UiIcon.vue'

// Only administrators may enable the instance's optional SearXNG endpoint.
type State = { enabled: boolean; revision: number; configured: boolean; updated_at: string | null }

const props = defineProps<{ getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ 'identity-expired': [] }>()
const state = ref<State | null>(null)
const reason = ref(''), error = ref(''), notice = ref(''), busy = ref(false)
let alive = true
const current = () => alive
const expired = () => emit('identity-expired')

async function refresh() {
  error.value = ''
  try { state.value = await managementRequest('/api/management/web-search/', current, expired) as State }
  catch (failure) { if (alive) error.value = failure instanceof Error ? failure.message : '读取失败' }
}
async function save(enabled: boolean) {
  if (!state.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try {
    const headers = await props.getCsrf()
    state.value = await managementRequest('/api/management/web-search/', current, expired, {
      method: 'PUT', headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled, expected_revision: state.value.revision, reason: reason.value.trim() }) }) as State
    notice.value = enabled ? '已开启。模型判断需要外部信息时会联网搜索。' : '已关闭。问答只使用内部资料。'
    reason.value = ''
  } catch (failure) {
    if (alive) error.value = failure instanceof Error && failure.name === 'ManagementHTTP409'
      ? '设置已被修改，已刷新，请确认后再保存。' : failure instanceof Error ? failure.message : '保存失败'
    if (alive) await refresh()
  } finally { if (alive) busy.value = false }
}
onMounted(refresh)
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <section class="web-search-admin" aria-label="联网搜索">
    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <div v-if="state" class="web-search-card">
      <header><UiIcon name="search" /><h2>联网搜索</h2>
        <span class="ws-badge" :class="state.enabled && state.configured ? 'green' : ''">{{ !state.configured ? '未配置' : state.enabled ? '已开启' : '已关闭' }}</span></header>
      <p class="muted">启用后，模型判断需要联网时会把检索词发给你配置的 SearXNG 实例。检索词可能包含问题中的敏感内容。回答会标注网络来源。</p>
      <p v-if="!state.configured" class="alert">请先在自己的部署环境配置 SearXNG（MCP_RAG_WEB_SEARCH_URL）。当前不会发出搜索请求。</p>
      <label class="web-search-reason">原因<input v-model="reason" maxlength="500" placeholder="例如：试用联网搜索" :disabled="busy"></label>
      <div class="web-search-actions">
        <button v-if="state.enabled" type="button" class="danger" :disabled="busy || !reason.trim()" @click="save(false)">关闭联网搜索</button>
        <button v-else type="button" class="primary" :disabled="!state.configured || busy || !reason.trim()" @click="save(true)">开启联网搜索</button>
      </div>
    </div>
    <p v-else-if="!error" class="muted" role="status">正在读取…</p>
  </section>
</template>

<style scoped>
.web-search-card { max-width: 760px; padding: 24px 26px; border-radius: 18px; background: var(--surface); border: 1px solid var(--border); box-shadow: var(--mra-shadow-card); }
.web-search-card header { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.web-search-card header :deep(.ws-icon) { color: var(--green); }
.web-search-card h2 { margin: 0; }
.web-search-card > p { margin: 0 0 14px; line-height: 1.8; }
.web-search-reason { display: grid; gap: 6px; max-width: 420px; margin: 4px 0 16px; }
.web-search-actions { display: flex; gap: 10px; }
</style>
