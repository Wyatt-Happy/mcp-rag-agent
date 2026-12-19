<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { onUnmounted, watch } from 'vue'
import { useIndexRebuild } from './useIndexRebuild'

const props = defineProps<{ libraryId: number; configurationRevision?: number; configurationBusy?: boolean
  getCsrf: () => Promise<Record<string, string>> }>()
const work = useIndexRebuild(props.getCsrf)
const { snapshot, busy, error, notice } = work
const statusLabels = { building: '构建中', active: '已发布', failed: '失败', superseded: '已替代' }
watch(() => [props.libraryId, props.configurationRevision] as const, ([library]) => { void work.open(library) }, { immediate: true })
onUnmounted(work.close)
</script>

<template>
  <section class="index-rebuild" aria-label="当前知识库索引">
    <div class="index-heading"><h3>当前知识库索引</h3><button type="button" :disabled="busy || configurationBusy" @click="work.refresh">刷新状态</button></div>
    <p>重建会使用当前语义检索配置处理整个知识库。构建成功后才切换，失败时保留原索引。</p>
    <LoadingPulse v-if="busy" label="正在处理索引请求，请等待。" />
    <p v-if="error" role="alert">{{ error }}</p><p v-if="notice" role="status">{{ notice }}</p>
    <template v-if="snapshot">
      <p v-if="snapshot.active">当前索引：第 {{ snapshot.active.generation }} 代；模型：{{ snapshot.active.model || '原索引配置' }}</p>
      <p v-else>当前知识库尚无可用索引。</p>
      <p v-if="snapshot.latest">最近构建：{{ statusLabels[snapshot.latest.status] }}（第 {{ snapshot.latest.generation }} 代）</p>
      <p v-if="!snapshot.can_rebuild">请先保存并启用语义检索配置，再重建索引。</p>
      <p v-else-if="snapshot.needs_rebuild">当前语义检索配置尚未应用到此知识库索引，请重建。</p>
      <button type="button" :disabled="busy || configurationBusy || !snapshot.can_rebuild || snapshot.latest?.status === 'building'" @click="work.rebuild">重建当前库索引</button>
    </template>
  </section>
</template>

<style scoped>
.index-rebuild { max-width: 560px; margin-top: 24px; border-top: 1px solid var(--border-color, var(--mra-border)); padding-top: 16px; }
.index-heading { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }
.index-heading h3 { margin: 0; }
.index-rebuild p { overflow-wrap: anywhere; }
</style>
