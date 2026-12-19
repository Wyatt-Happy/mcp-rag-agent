<script setup lang="ts">
import { computed } from 'vue'

type ScreeningEntity = { chunk_id: string; name: string; entity_type: string; identifier: string
  evidence_quote: string; confidence: number | null; source_locator: Record<string, unknown>; source_spans: unknown[] }
type ScreeningSummary = { state: 'completed' | 'deferred'; reason?: string
  source: { version_id: number; parse_artifact_id: number; parse_generation: number; parser_version: string }
  coverage: { selected_chunk_ids: unknown[]; total_chunks: number; truncated: boolean }
  model: { name: string }; classification?: { category: 'project' | 'standard' | 'knowledge' | 'unknown'; confidence: number | null }
  entities?: ScreeningEntity[] }
const props = defineProps<{ summary: ScreeningSummary | null }>()
const emit = defineEmits<{ preview: [versionId: number, locator: Record<string, unknown>] }>()
const categories = { project: '项目资料', standard: '标准资料', knowledge: '知识资料', unknown: '尚不能确定' }
const entityTypes: Record<string, string> = { project: '项目', pipeline: '管线', station: '站场', equipment: '设备',
  term: '术语', standard: '标准', clause: '条款' }
const summary = computed(() => props.summary && ['completed', 'deferred'].includes(props.summary.state) ? props.summary : null)
const candidates = computed(() => summary.value?.state === 'completed' && Array.isArray(summary.value.entities)
  ? summary.value.entities.filter(row => row && typeof row.name === 'string' && typeof row.evidence_quote === 'string') : [])
const coverage = computed(() => {
  const value = summary.value?.coverage
  return value && Array.isArray(value.selected_chunk_ids) && Number.isSafeInteger(value.total_chunks) && value.total_chunks >= 0
    ? { selected: value.selected_chunk_ids.length, total: value.total_chunks, truncated: value.truncated === true } : null
})
function confidence(value: unknown) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1
    ? `${(value * 100).toFixed(1)}%` : '未提供'
}
function locatorLabel(locator: Record<string, unknown>) {
  if (!locator || typeof locator !== 'object') return '原文定位'
  if (locator.page) return `第 ${locator.page} 页`
  if (locator.sheet) return `${locator.sheet} ${locator.range || locator.cell || ''}`.trim()
  return String(locator.clause || locator.section || (locator.paragraph ? `第 ${locator.paragraph} 段` : '原文定位'))
}
function canPreview(entity: ScreeningEntity) {
  return summary.value?.state === 'completed' && Number.isSafeInteger(summary.value.source?.version_id)
    && summary.value.source.version_id > 0 && candidates.value.includes(entity)
    && !!entity.source_locator && typeof entity.source_locator === 'object' && !Array.isArray(entity.source_locator)
}
function preview(entity: ScreeningEntity) {
  if (canPreview(entity)) emit('preview', summary.value!.source.version_id, entity.source_locator)
}
</script>

<template>
  <section v-if="summary" class="local-screening" aria-label="本地模型初筛建议">
    <h3>本地模型初筛建议</h3>
    <p class="screening-note">分类和实体均为待人工核验的候选意见；不改变文件密级、访问权限或发布状态。</p>
    <p v-if="summary.state === 'deferred'" role="status">本次本地初筛已延期，请查看任务状态或交由人工核验。</p>
    <template v-else>
      <p v-if="summary.classification">类别建议：{{ categories[summary.classification.category] || '尚不能确定' }} · 置信度 {{ confidence(summary.classification.confidence) }}</p>
      <p v-else>尚无可核验的类别建议</p>
      <p v-if="coverage">已检查 {{ coverage.selected }} / {{ coverage.total }} 个证据块。</p>
      <p v-if="coverage?.truncated" class="screening-warning" role="status">本次初筛只覆盖部分证据，未检查内容不能据此认定为没有相关实体。</p>
      <p v-if="!candidates.length">本次没有可展示的实体候选。</p>
      <ol v-else class="screening-candidates">
        <li v-for="(entity, index) in candidates" :key="index">
          <strong>{{ entity.name }}</strong><span> · {{ entityTypes[entity.entity_type] || '实体候选' }} · 待人工核验</span>
          <p v-if="entity.identifier">候选编号：{{ entity.identifier }}</p>
          <p>置信度：{{ confidence(entity.confidence) }}</p>
          <blockquote>{{ entity.evidence_quote }}</blockquote>
          <button v-if="canPreview(entity)" type="button" :aria-label="`查看 ${entity.name} 的原文依据`" @click="preview(entity)">{{ locatorLabel(entity.source_locator) }} · 查看原文依据</button>
          <p v-else>原文定位尚不可用</p>
        </li>
      </ol>
    </template>
    <p v-if="summary.source" class="screening-note">文件版本 {{ summary.source.version_id }} · 解析结果 {{ summary.source.parse_artifact_id }} · 解析代次 {{ summary.source.parse_generation }}</p>
    <p v-if="summary.model?.name" class="screening-note">初筛模型：{{ summary.model.name }}</p>
  </section>
</template>

<style scoped>
.local-screening { padding-block: 16px; border-top: 1px solid var(--mra-border); font-size: 12px; line-height: 1.7; }
.local-screening h3 { margin: 0; font-size: 14px; }
.screening-note { color: var(--mra-muted); }
.screening-warning { color: var(--mra-warning); background: var(--mra-warning-bg); padding: 10px; }
.screening-candidates { padding-left: 22px; }
.screening-candidates li { margin-bottom: 16px; overflow-wrap: anywhere; }
.screening-candidates p { margin-block: 6px; }
.screening-candidates blockquote { white-space: pre-wrap; margin: 8px 0; padding: 8px 12px; border-left: 3px solid var(--mra-border); background: var(--mra-surface-raised); }
.screening-candidates button { padding: 8px; border: 1px solid var(--mra-border); border-radius: 4px; background: var(--mra-surface); color: var(--mra-accent); font: inherit; cursor: pointer; }
.screening-candidates button:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
</style>
