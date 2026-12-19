<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElButton, ElInput, ElOption, ElRadioButton, ElRadioGroup, ElSelect, ElTag, ElTooltip } from 'element-plus'
import { ArrowLeft, ArrowRight, Check, Close, Refresh, Search, View } from '@element-plus/icons-vue'
import { useGraphCandidates } from './useGraphCandidates'
import FileNameLabel from '../documents/FileNameLabel.vue'
import 'element-plus/es/components/radio-group/style/css'
import 'element-plus/es/components/radio-button/style/css'

const props = defineProps<{ libraryId: string; getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ preview: [versionId: number, locator: any] }>()
const work = useGraphCandidates(props.getCsrf)
const { rows, sources, entityOptions, error, status, loading, pending, offset, hasNext } = work
const sourceQuery = ref(''); const selected = ref<any>(null); const kind = ref('entity')
const draft = reactive({ name: '', type: 'equipment', identifier: '', context: '', subject: null as number | null,
  object: null as number | null, predicate: 'connects', quote: '', rationale: '' })
const canSubmit = computed(() => Boolean(selected.value && draft.quote.trim() && draft.rationale.trim()
  && (kind.value === 'entity' && draft.name.trim()
    || kind.value === 'alias' && draft.name.trim() && draft.subject
    || kind.value === 'relation' && draft.subject && draft.object)))
const labels: Record<string, string> = { entity: '实体', alias: '别名', relation: '关系', candidate: '候选', pending: '待审核', confirmed: '已确认', rejected: '已驳回' }
const entityTypes = { project: '项目', pipeline: '管线', station: '站场', equipment: '设备', term: '术语', standard: '标准', clause: '条款' }
const relations = { belongs_to: '属于', references: '引用', applies_to: '适用', supersedes: '替代', connects: '连接', describes: '描述', same_as: '同一实体' }
watch(() => props.libraryId, () => {
  work.setScope(props.libraryId); selected.value = null; sourceQuery.value = ''
  draft.name = ''; draft.identifier = ''; draft.context = ''; draft.subject = null; draft.object = null
  draft.quote = ''; draft.rationale = ''; void work.refresh()
}, { immediate: true })
watch(sources, () => { if (!sources.value.some(source => source.chunk_id === selected.value?.chunk_id)) selected.value = null })
async function searchSources() { selected.value = null; await work.searchEvidence(sourceQuery.value) }
function choose(source: any) { selected.value = source; draft.quote = source.text.slice(0, 10000) }
async function submit() {
  if (!selected.value) return
  const payload = kind.value === 'entity' ? { canonical_name: draft.name, entity_type: draft.type, identifier: draft.identifier, context: draft.context }
    : kind.value === 'alias' ? { entity_id: draft.subject, name: draft.name }
      : { subject_id: draft.subject, object_id: draft.object, predicate: draft.predicate }
  await work.submit({ kind: kind.value, chunk_id: selected.value.chunk_id, evidence_quote: draft.quote, rationale: draft.rationale, payload })
}
</script>

<template>
  <section class="graph-candidates" aria-label="实体证据候选">
    <header class="candidate-toolbar"><h2>证据候选</h2><ElTooltip content="刷新候选"><ElButton :icon="Refresh" aria-label="刷新候选" :disabled="loading || !libraryId" @click="work.refresh" /></ElTooltip></header>
    <p v-if="error" class="candidate-error" role="alert">{{ error }}</p><p v-if="status" role="status">{{ status }}</p><p v-if="loading" role="status" aria-live="polite">正在加载候选</p>
    <form class="candidate-evidence-search" @submit.prevent="searchSources">
      <ElInput v-model="sourceQuery" aria-label="候选来源检索" placeholder="查找来源证据" :maxlength="200" />
      <ElTooltip content="检索来源"><ElButton native-type="submit" :icon="Search" aria-label="检索候选来源" :disabled="!libraryId || !sourceQuery.trim()" /></ElTooltip>
    </form>
    <ol class="candidate-source-list"><li v-for="source in sources" :key="source.chunk_id">
      <div><strong><FileNameLabel :name="source.document_name" /> · 版本 {{ source.document_version }}</strong><p>{{ source.text }}</p><small>{{ source.locator }}</small></div>
      <ElButton :type="selected?.chunk_id === source.chunk_id ? 'primary' : 'default'" :disabled="pending !== null" @click="choose(source)">选择证据</ElButton>
    </li></ol><p v-if="!sources.length && sourceQuery && !loading" class="candidate-empty">未找到可用来源证据</p>
    <form v-if="selected" class="candidate-form" @submit.prevent="submit">
      <ElRadioGroup v-model="kind" aria-label="候选类型" :disabled="pending !== null"><ElRadioButton value="entity">实体</ElRadioButton><ElRadioButton value="alias">别名</ElRadioButton><ElRadioButton value="relation">关系</ElRadioButton></ElRadioGroup>
      <div class="candidate-fields">
        <label v-if="kind !== 'relation'">{{ kind === 'entity' ? '规范名称' : '别名' }}<ElInput v-model="draft.name" aria-label="候选名称" :maxlength="255" /></label>
        <label v-if="kind === 'entity'">实体类型<ElSelect v-model="draft.type" aria-label="实体类型"><ElOption v-for="(name, value) in entityTypes" :key="value" :label="name" :value="value" /></ElSelect></label>
        <label v-if="kind === 'entity'">规范编号<ElInput v-model="draft.identifier" aria-label="规范编号" :maxlength="128" /></label>
        <label v-if="kind === 'entity'">消歧上下文<ElInput v-model="draft.context" aria-label="消歧上下文" :maxlength="1000" /></label>
        <label v-if="kind !== 'entity'">{{ kind === 'alias' ? '目标实体' : '起点实体' }}<ElSelect v-model="draft.subject" filterable remote :remote-method="work.searchEntities" aria-label="起点或目标实体" placeholder="输入名称查找"><ElOption v-for="entity in entityOptions" :key="entity.id" :label="`${entity.name} · #${entity.id}`" :value="entity.id" /></ElSelect></label>
        <label v-if="kind === 'relation'">关系类型<ElSelect v-model="draft.predicate" aria-label="关系类型"><ElOption v-for="(name, value) in relations" :key="value" :label="name" :value="value" /></ElSelect></label>
        <label v-if="kind === 'relation'">终点实体<ElSelect v-model="draft.object" filterable remote :remote-method="work.searchEntities" aria-label="终点实体" placeholder="输入名称查找"><ElOption v-for="entity in entityOptions" :key="entity.id" :label="`${entity.name} · #${entity.id}`" :value="entity.id" /></ElSelect></label>
      </div>
      <label>原文摘录<ElInput v-model="draft.quote" type="textarea" :rows="3" aria-label="候选原文摘录" :maxlength="10000" /></label>
      <label>提交理由<ElInput v-model="draft.rationale" type="textarea" :rows="2" aria-label="候选提交理由" :maxlength="2000" /></label>
      <ElButton native-type="submit" type="primary" :icon="Check" :disabled="pending !== null || !canSubmit">提交候选</ElButton>
    </form>
    <article v-for="row in rows" :key="row.id" class="candidate-row">
      <header><strong>{{ labels[row.kind] }} #{{ row.id }}</strong><ElTag effect="plain">{{ labels[row.status] || row.status }}</ElTag><span>置信度：{{ row.confidence ?? '未知' }}</span></header>
      <dl><dt>建议</dt><dd>{{ row.payload }}</dd><dt>理由</dt><dd>{{ row.rationale }}</dd></dl>
      <blockquote>{{ row.evidence_quote }}</blockquote>
      <div class="candidate-row-actions"><ElTooltip content="查看候选来源"><ElButton :icon="View" :aria-label="`查看候选 ${row.id} 来源`" @click="emit('preview', row.version_id, row.locator)" /></ElTooltip><span>版本 #{{ row.version_id }} · {{ row.chunk_id }}</span></div>
      <p v-if="row.review_notes">审核：{{ row.review_notes }}</p>
      <template v-if="row.can_review"><ElInput v-model="row.notes" type="textarea" :rows="2" :aria-label="`候选 ${row.id} 审核说明`" :maxlength="500" :disabled="pending !== null" />
        <div class="candidate-row-actions"><ElButton :icon="Check" :disabled="pending !== null || !row.notes?.trim()" @click="work.review(row, 'confirmed', row.notes)">确认候选</ElButton><ElButton :icon="Close" :disabled="pending !== null || !row.notes?.trim()" @click="work.review(row, 'rejected', row.notes)">驳回</ElButton></div>
      </template>
    </article>
    <p v-if="!rows.length && !loading">暂无可见候选</p>
    <nav class="candidate-pagination" aria-label="候选分页"><ElTooltip content="上一页"><ElButton :icon="ArrowLeft" aria-label="上一页候选" :disabled="loading || offset === 0" @click="work.page(-1)" /></ElTooltip><span>第 {{ offset / 20 + 1 }} 页</span><ElTooltip content="下一页"><ElButton :icon="ArrowRight" aria-label="下一页候选" :disabled="loading || !hasNext" @click="work.page(1)" /></ElTooltip></nav>
  </section>
</template>

<style scoped>
.graph-candidates { min-width: 0; padding-top: 24px; }
.graph-candidates h2 { font-size: 16px; margin: 0; }
.candidate-toolbar, .candidate-evidence-search, .candidate-row-actions, .candidate-pagination, .candidate-row header { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.candidate-toolbar { justify-content: space-between; margin-bottom: 16px; }
.candidate-evidence-search { flex-wrap: nowrap; }
.candidate-source-list { padding: 0; list-style: none; }
.candidate-source-list li { display: flex; gap: 12px; align-items: start; padding: 16px 0; border-bottom: 1px solid var(--mra-border); }
.candidate-source-list li > div { min-width: 0; flex: 1; }
.candidate-source-list p { white-space: pre-wrap; max-height: 150px; overflow: auto; overflow-wrap: anywhere; font-size: 13px; }
.candidate-form { display: grid; gap: 14px; padding: 20px 0; }
.candidate-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.candidate-form label { display: grid; gap: 6px; font-size: 13px; }
.candidate-row { padding: 20px 0; border-top: 1px solid var(--mra-border); }
.candidate-row header span, .candidate-row-actions span { font-size: 12px; color: var(--mra-muted); }
.candidate-row dd { margin: 4px 0 12px; overflow-wrap: anywhere; font-size: 13px; }
.candidate-row dt { font-size: 12px; color: var(--mra-muted); }
.candidate-row blockquote { margin: 12px 0; padding: 8px 12px; border-left: 3px solid var(--mra-accent); background: var(--mra-surface-raised); white-space: pre-wrap; overflow-wrap: anywhere; }
.candidate-row-actions { margin: 12px 0; }
.candidate-error { color: var(--mra-danger); overflow-wrap: anywhere; }
.candidate-empty { color: var(--mra-muted); font-size: 13px; padding: 12px 0; }
.candidate-pagination { justify-content: flex-end; margin-top: 16px; }
.graph-candidates :deep(.el-button) { margin: 0; min-height: 36px; }
@media (max-width: 600px) { .candidate-fields { grid-template-columns: minmax(0, 1fr); } .candidate-source-list li { flex-direction: column; } }
</style>
