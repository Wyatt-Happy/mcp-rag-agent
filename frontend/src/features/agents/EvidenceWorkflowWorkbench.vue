<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { onBeforeUnmount, watch } from 'vue'
import { useEvidenceWorkflow } from './useEvidenceWorkflow'
import FileNameLabel from '../documents/FileNameLabel.vue'

const props = defineProps<{ libraryId: string; getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ preview: [versionId: number, locator: Record<string, unknown>] }>()
const { query, run, recent, enabled, loading, busy, error, openLibrary, refresh, inspect, act, start, close } = useEvidenceWorkflow(props.getCsrf)
const labels: Record<string, string> = { pending: '等待执行', running: '处理中', paused: '可继续', completed: '已完成', cancelled: '已取消', failed: '未完成' }
watch(() => props.libraryId, () => { void openLibrary(Number(props.libraryId)) }, { immediate: true })
onBeforeUnmount(close)
</script>

<template>
  <section class="evidence-workflow" aria-label="证据对照工作台">
    <p>先检索，再逐条核对证据，按原文件版本整理。结果为原文摘录，便于对照来源，不代表已确认工程结论。</p>
    <form @submit.prevent="start">
      <label>问题或关键词<input v-model="query" aria-label="证据对照问题" maxlength="2000" :disabled="busy || !enabled" /></label>
      <button type="submit" :disabled="busy || loading || !enabled">检索并核对</button>
      <button type="button" :disabled="busy || loading" @click="refresh">刷新运行记录</button>
    </form>
    <LoadingPulse v-if="loading" label="正在读取运行记录" />
    <p v-if="!enabled && !loading && !error">此功能尚未启用。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <div v-if="run" class="workflow-result">
      <h2>运行 #{{ run.id }} · {{ labels[run.status] || '状态待核对' }}</h2>
      <button type="button" :disabled="busy || loading" @click="inspect(run.id)">查询运行状态</button>
      <p v-if="run.status === 'unknown'" role="status">操作响应未收到，服务端可能仍在处理。请查询状态后再继续。</p>
      <LoadingPulse v-if="busy" label="正在检索和核对授权证据" />
      <button v-if="['pending', 'running', 'paused'].includes(run.status)" type="button" @click="act('cancel')">取消运行</button>
      <button v-if="!busy && ['pending', 'running', 'paused'].includes(run.status)" type="button" @click="act('execute')">继续运行</button>
      <p v-if="run.message">{{ run.message }}</p>
      <p v-if="run.truncated">本次最多核对 4 条证据，结果并非全部匹配内容。可缩小查询范围后重新核对。</p>
      <section v-for="group in run.groups || []" :key="group.version_id" class="workflow-source">
        <h3><FileNameLabel :name="group.document_name || `文件版本 #${group.version_id}`" /><template v-if="group.version_number"> · v{{ group.version_number }}</template></h3>
        <article v-for="item in (run.evidence || []).filter(row => row.version_id === group.version_id)" :key="item.chunk_id">
          <p class="source-text">{{ item.text }}</p>
          <button type="button" :aria-label="`查看来源 ${item.chunk_id}`" @click="emit('preview', item.version_id, item.locator)">查看原文位置</button>
        </article>
      </section>
    </div>
    <h2>最近运行</h2>
    <ul><li v-for="item in recent" :key="item.id"><button type="button" :disabled="busy || loading" @click="inspect(item.id)">#{{ item.id }} · {{ labels[item.status] || '状态待核对' }} · {{ item.query }}</button></li></ul>
    <p v-if="!recent.length && !loading">当前知识库暂无可见运行记录。</p>
  </section>
</template>

<style scoped>
.evidence-workflow { min-width: 0; }
.evidence-workflow form { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; }
.evidence-workflow label { flex: 1 1 260px; display: grid; gap: 6px; }
.evidence-workflow input { width: 100%; min-width: 0; }
.evidence-workflow p { line-height: 1.7; overflow-wrap: anywhere; }
.evidence-workflow h2 { margin-top: 24px; font-size: 17px; }
.workflow-source { border-top: 1px solid var(--mra-border); padding: 12px 0; }
.workflow-source h3 { font-size: 14px; }
.source-text { white-space: pre-wrap; border-left: 3px solid var(--mra-border); padding-left: 12px; }
.evidence-workflow li { margin: 8px 0; }
.evidence-workflow li button { text-align: left; overflow-wrap: anywhere; max-width: 100%; }
.evidence-workflow [role="alert"] { color: var(--mra-danger); }
</style>
