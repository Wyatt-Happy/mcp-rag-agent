<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElDrawer, ElIcon, ElTag, ElTooltip } from 'element-plus'
import { ArrowLeft, ArrowRight, ChatDotSquare, Refresh, View } from '@element-plus/icons-vue'
import 'element-plus/es/components/drawer/style/css'
import { useDocumentContent } from './useDocumentContent'
import EvidenceFeedbackForm from '../reviews/EvidenceFeedbackForm.vue'
import SpreadsheetEvidence from './SpreadsheetEvidence.vue'
import DocumentGovernancePanel from './DocumentGovernancePanel.vue'
import DocumentDeletionPanel from './DocumentDeletionPanel.vue'
import DocumentStructurePanel from './DocumentStructurePanel.vue'
import FileNameLabel from './FileNameLabel.vue'
import type { DocumentStructureSource } from './useDocumentStructure'
import StandardGovernancePanel from './StandardGovernancePanel.vue'
import { parseQualityFlagMessage } from '../uploads/parseTaskMessages'

const props = defineProps<{ versionId: number; libraryId: number; artifactId?: number; getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ close: []; changed: []; preview: [versionId: number, locator?: Record<string, unknown>] }>()
const { data, loading, error, offset, hasNext, open, close, changePage, refresh, goToChunk, showChildren, showAll,
  history, historyVisible, historyLoading, historyOffset, historyHasNext, loadHistory, selectArtifact } = useDocumentContent()
const feedbackChunk = ref<string | null>(null)
const governanceSequence = ref(0)
const selectedArtifact = ref<number | null>(null)
const structureError = ref('')
watch(() => [props.versionId, props.libraryId, props.artifactId], () => {
  feedbackChunk.value = null; selectedArtifact.value = null; structureError.value = ''
  void open(props.versionId, props.libraryId, props.artifactId)
}, { immediate: true })
watch(data, async value => {
  feedbackChunk.value = null
  if (!value?.focus_chunk_id && !value?.parent_chunk_id) return
  await nextTick()
  if (data.value !== value) return
  const target = document.getElementById(value.focus_chunk_id ? `detail-${value.focus_chunk_id}` : 'detail-children')
  target?.focus(); target?.scrollIntoView({ block: 'nearest', behavior: 'auto' })
})
onBeforeUnmount(close)
function clearRetiredContent() { feedbackChunk.value = null; close(); governanceSequence.value += 1; emit('changed') }
function reloadContent() {
  if (structureError.value) {
    structureError.value = ''
    void open(props.versionId, props.libraryId, props.artifactId)
  } else void refresh()
}
function structureUnavailable(source: DocumentStructureSource) {
  const current = data.value
  if (!source || loading.value || !current?.artifact
      || current.version.id !== props.versionId || current.version.knowledge_base_id !== props.libraryId
      || source.versionId !== current.version.id || source.libraryId !== current.version.knowledge_base_id
      || source.artifactId !== current.artifact.id || source.generation !== current.artifact.generation
      || source.sourceHash !== current.version.sha256) return
  feedbackChunk.value = null; selectedArtifact.value = null; close()
  structureError.value = '文档结构无法确认，已清空文件内容，请重新加载当前文件'
}
function closeDetails() {
  feedbackChunk.value = null; selectedArtifact.value = null; structureError.value = ''; close(); emit('close')
}
function locateStructureChunk(reference: string) { void goToChunk(reference) }
async function inspectArtifact(id: number) {
  selectedArtifact.value = id
  await selectArtifact(id)
  await nextTick()
  if (data.value?.artifact?.id === selectedArtifact.value) {
    document.getElementById('file-parse-summary')?.focus()
  }
}
const versionLabels: Record<string, string> = {
  received: '已接收', processing: '处理中', review: '待审核', searchable: '可检索', failed: '失败', withdrawn: '已撤下',
}
const qualityLabels: Record<string, string> = { ready: '自动检查通过', review: '待人工检查', approved: '人工通过', rejected: '人工驳回' }
const qualityFlagLabels: Record<string, string> = {
  reading_order_unverified: '页面包含疑似多栏、交叉区域或未支持的文字方向，阅读顺序尚未核验；仅批准审核不能发布，请核对原页并重新处理。',
  feedback_reprocess_requires_review: '本次解析来自已核验反馈，请核对问题是否解决后再批准发布。',
  docx_numbering_unverified: '自动编号定义已保留，完整显示条款号仍需原文渲染核验。',
  docx_numbering_unresolved: '自动编号引用缺失或矛盾，需核对原文件；系统没有补造条款号。',
  xlsx_number_format_unverified: '数字的显示格式尚未核验，原始值未换算单位、百分比或日期。',
  xlsx_style_unresolved: '单元格样式来源缺失或矛盾，需核对原文件。',
  xlsx_format_inheritance_unverified: '行、列、条件或表格格式可能影响显示，需核验。',
  xlsx_multiple_header_rows_unverified: '文件声明了多层表头，层级语义仍需人工核对。',
  xlsx_header_definition_mismatch: '声明列名与原表头单元格不一致，需核对。',
  xlsx_row_exceeds_chunk_size: '完整单行超过处理预算，已保留原行并待审核。',
  formula_value_missing: '公式缓存值缺失；系统没有执行或补算公式。',
  formula_value_unverified: '公式缓存值可能陈旧，需核对。',
  hidden_content: '文件包含隐藏内容，需核对其适用范围。',
}
function evidenceLocator(locator: Record<string, unknown>) {
  if (locator.page) return `第 ${locator.page} 页`
  if (locator.sheet) return `${locator.sheet} ${locator.range || locator.cell || ''}`.trim()
  if (locator.clause || locator.section) return String(locator.clause || locator.section)
  if (locator.paragraph) return `第 ${locator.paragraph} 段`
  return '原文定位'
}
function previewContent(locator?: Record<string, unknown>) {
  const current = data.value
  if (!current || current.version.id !== props.versionId || current.version.knowledge_base_id !== props.libraryId) return
  const context = current.version.name.toLowerCase().endsWith('.pdf') && current.artifact ? {
    artifact_id: current.artifact.id, generation: current.artifact.generation,
    source_sha256: current.version.sha256, knowledge_base_id: current.version.knowledge_base_id,
  } : {}
  emit('preview', props.versionId, { ...locator, ...context })
  closeDetails()
}
</script>

<template>
  <ElDrawer class="file-detail" :model-value="true" :title="data?.version.name || '文件详情'"
    size="min(680px, 100vw)" :close-on-click-modal="true" :show-close="false" @close="closeDetails">
    <template #header><h2 class="file-detail-name"><FileNameLabel :name="data?.version.name || '文件详情'" /></h2></template>
    <div class="file-detail-toolbar">
      <span v-if="data">版本 v{{ data.version.version }} · {{ versionLabels[data.version.status] || data.version.status }}</span>
      <ElTooltip content="刷新文件详情"><ElButton :icon="Refresh" aria-label="刷新文件详情" :disabled="loading" @click="reloadContent" /></ElTooltip>
      <ElButton v-if="data" :disabled="loading || historyLoading" @click="loadHistory()">解析历史</ElButton>
    </div>
    <LoadingPulse v-if="loading" label="正在加载文件内容" />
    <p v-if="error" class="file-detail-error" role="alert">{{ error }}</p>
    <div v-if="structureError" class="file-detail-error" role="alert">
      <p>{{ structureError }}</p>
      <ElButton :disabled="loading" @click="reloadContent">重新加载当前文件</ElButton>
    </div>
    <DocumentDeletionPanel :version-id="versionId" :library-id="libraryId" :document-name="data?.version.name"
      :get-csrf="getCsrf" @changed="clearRetiredContent" />
    <DocumentGovernancePanel :key="`governance-${governanceSequence}`" :version-id="versionId" :library-id="libraryId" :get-csrf="getCsrf" />
    <StandardGovernancePanel v-if="data?.version.id === versionId && data.version.knowledge_base_id === libraryId"
      :version-id="versionId" :library-id="libraryId" :source-sha256="data.version.sha256" :get-csrf="getCsrf" @changed="reloadContent" />
    <template v-if="data">
      <dl class="file-metadata">
        <div><dt>文件大小</dt><dd>{{ data.version.size.toLocaleString() }} B</dd></div>
        <div><dt>接收时间</dt><dd>{{ new Date(data.version.created_at).toLocaleString('zh-CN') }}</dd></div>
        <div v-if="data.version.standard_number"><dt>标准编号</dt><dd>{{ data.version.standard_number }}</dd></div>
        <div v-if="data.version.equipment_tag"><dt>设备位号</dt><dd>{{ data.version.equipment_tag }}</dd></div>
        <div v-if="data.version.discipline"><dt>专业</dt><dd>{{ data.version.discipline }}</dd></div>
        <div v-if="data.version.effective_from"><dt>生效时间</dt><dd>{{ new Date(data.version.effective_from).toLocaleString('zh-CN') }}</dd></div>
        <div v-if="data.version.effective_to"><dt>失效时间</dt><dd>{{ new Date(data.version.effective_to).toLocaleString('zh-CN') }}</dd></div>
        <div class="file-hash"><dt>SHA-256</dt><dd>{{ data.version.sha256 }}</dd></div>
      </dl>
      <section v-if="historyVisible" class="file-parse-history" aria-label="解析历史">
        <h3>解析历史</h3>
        <p>仅显示当前权限允许查看的解析结果；选择某次结果后，证据和翻页均固定在该次解析。</p>
        <LoadingPulse v-if="historyLoading" label="正在加载解析历史" />
        <p v-else-if="!history.length">暂无可查看的解析结果</p>
        <ol v-else class="file-parse-history-list">
          <li v-for="item in history" :key="item.id">
            <ElButton :disabled="loading || historyLoading" :aria-current="data.artifact?.id === item.id ? 'true' : undefined"
              @click="inspectArtifact(item.id)">查看解析 {{ item.generation }}</ElButton>
            <span>{{ item.published ? '当前已发布' : '未作为当前证据发布' }} · {{ qualityLabels[item.quality_status] || item.quality_status }}</span>
            <time :datetime="item.created_at">{{ new Date(item.created_at).toLocaleString('zh-CN') }}</time>
          </li>
        </ol>
        <nav aria-label="解析历史分页" class="file-structure-actions">
          <ElButton :disabled="loading || historyLoading || historyOffset === 0" @click="loadHistory(historyOffset - 10)">上一页解析</ElButton>
          <span>第 {{ historyOffset / 10 + 1 }} 页</span>
          <ElButton :disabled="loading || historyLoading || !historyHasNext" @click="loadHistory(historyOffset + 10)">下一页解析</ElButton>
        </nav>
      </section>
      <div v-if="data.artifact" id="file-parse-summary" tabindex="-1" class="file-parse-summary">
        <h3>解析代次 {{ data.artifact.generation }}</h3>
        <ElTag :type="data.artifact.quality_status === 'rejected' ? 'danger' : data.artifact.quality_status === 'review' ? 'warning' : 'success'" effect="plain">
          {{ qualityLabels[data.artifact.quality_status] || data.artifact.quality_status }}
        </ElTag>
        <span>{{ data.artifact.parser_version }}</span>
        <ul v-if="data.artifact.quality_flags?.length"><li v-for="(flag, index) in data.artifact.quality_flags" :key="index">{{ qualityFlagLabels[String(flag)] || parseQualityFlagMessage(flag) }}</li></ul>
      </div>
      <p v-else class="file-detail-state">尚无可查看的解析产物</p>
      <DocumentStructurePanel v-if="data.artifact" :version-id="data.version.id" :library-id="data.version.knowledge_base_id"
        :artifact-id="data.artifact.id" :generation="data.artifact.generation" :source-sha256="data.version.sha256"
        :disabled="loading || historyLoading" @chunk="locateStructureChunk" @unavailable="structureUnavailable" />
      <div class="file-chunks-heading"><h3>证据块</h3><span>本页 {{ data.results.length }} 块</span></div>
      <nav v-if="data.parent_chunk_id" id="detail-children" tabindex="-1" aria-label="父子证据范围" class="file-structure-actions">
        <span>正在查看 {{ data.parent_chunk_id }} 的子块</span>
        <ElButton :disabled="loading" @click="goToChunk(data.parent_chunk_id)">返回父块</ElButton>
        <ElButton :disabled="loading" @click="showAll">查看全部证据</ElButton>
      </nav>
      <article v-for="chunk in data.results" :key="chunk.chunk_id" :id="`detail-${chunk.chunk_id}`" tabindex="-1" class="file-chunk">
        <header><strong>{{ evidenceLocator(chunk.locator) }}</strong><span>{{ chunk.is_current && data.version.status === 'searchable' ? '已发布' : '未发布' }}</span>
          <ElTooltip content="定位原文"><ElButton :icon="View" :aria-label="`定位原文 ${chunk.chunk_id}`" @click="previewContent(chunk.locator)" /></ElTooltip>
          <ElTooltip v-if="chunk.is_current && data.version.status === 'searchable'" content="反馈证据问题">
            <ElButton :icon="ChatDotSquare" :aria-label="`反馈证据问题 ${chunk.chunk_id}`" @click="feedbackChunk = chunk.chunk_id" />
          </ElTooltip>
        </header>
        <nav v-if="chunk.parent_chunk_id || chunk.has_children" aria-label="证据结构导航" class="file-structure-actions">
          <ElButton v-if="chunk.parent_chunk_id" :disabled="loading" :aria-label="`查看 ${chunk.chunk_id} 的父块`" @click="goToChunk(chunk.parent_chunk_id)">查看父块</ElButton>
          <ElButton v-if="chunk.has_children" :disabled="loading" :aria-label="`查看 ${chunk.chunk_id} 的子块`" @click="showChildren(chunk.chunk_id)">查看子块</ElButton>
        </nav>
        <p v-if="chunk.section_path?.length" class="file-chunk-section">{{ chunk.section_path.join(' / ') }}</p>
        <details v-if="chunk.context_header" class="file-chunk-context"><summary>查看结构上下文（标题、表头及格式提示）</summary><p class="file-chunk-text">{{ chunk.context_header }}</p></details>
        <SpreadsheetEvidence v-if="chunk.table_data?.kind === 'xlsx_rows'" :metadata="chunk.table_data" />
        <details v-if="chunk.table_data?.kind === 'xlsx_rows'"><summary>查看原始行文本</summary><p class="file-chunk-text">{{ chunk.text }}</p></details>
        <p v-else class="file-chunk-text">{{ chunk.text }}</p>
        <details class="file-chunk-context">
          <summary>对照检索投影</summary>
          <template v-if="chunk.projection">
            <p>当前索引代次 {{ chunk.projection.generation }}。下列内容用于检索，不替代上方证据正文或原文件。</p>
            <p v-if="chunk.projection.model_context_status === 'accepted'">上下文包含模型生成的辅助前缀，不可作为原文引用。</p>
            <h4>检索上下文</h4><p class="file-chunk-text">{{ chunk.projection.context_text || '无附加上下文' }}</p>
            <h4>实际索引文本</h4><p class="file-chunk-text">{{ chunk.projection.search_text }}</p>
            <details><summary>上下文来源标识</summary><ul><li v-for="source in chunk.projection.context_source_ids" :key="source">{{ source }}</li></ul></details>
          </template>
          <p v-else>当前没有可核验的已发布检索投影，可能尚未建索引、来源已变化或此块不参与召回。</p>
        </details>
        <small>{{ chunk.chunk_id }}</small>
        <EvidenceFeedbackForm v-if="feedbackChunk === chunk.chunk_id" :library-id="libraryId"
          :chunk-id="chunk.chunk_id" :get-csrf="getCsrf" @close="feedbackChunk = null" />
      </article>
      <nav class="file-chunks-pagination" aria-label="证据块分页">
        <ElTooltip content="上一页证据"><ElButton :icon="ArrowLeft" aria-label="上一页证据"
          :disabled="loading || offset === 0" @click="changePage(-1)" /></ElTooltip>
        <span>第 {{ offset / 20 + 1 }} 页</span>
        <ElTooltip content="下一页证据"><ElButton :icon="ArrowRight" aria-label="下一页证据"
          :disabled="loading || !hasNext || offset >= 1000000" @click="changePage(1)" /></ElTooltip>
      </nav>
    </template>
  </ElDrawer>
</template>

<style scoped>
.file-structure-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin: 12px 0; font-size: 12px; }
.file-parse-history { margin: 16px 0; padding: 12px; border: 1px solid var(--mra-border); border-radius: 8px; }
.file-parse-history p { font-size: 12px; line-height: 1.6; }
.file-parse-history-list { padding-left: 20px; }
.file-parse-history-list li { margin-bottom: 12px; overflow-wrap: anywhere; }
.file-parse-history-list span, .file-parse-history-list time { display: block; margin-top: 5px; font-size: 12px; }
.file-parse-history [aria-current="true"], #file-parse-summary:focus { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
.file-chunk:focus, .file-structure-actions:focus { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
.file-detail-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 36px; font-size: 13px; }
.file-detail :deep(.el-drawer__title) { line-height: 1.5; overflow-wrap: anywhere; }
.file-detail-name { min-width: 0; margin: 0; font-size: 18px; font-weight: var(--mra-weight-semibold, 600); }
.file-detail :deep(.el-button) { margin: 0; min-width: 36px; height: 36px; }
.file-metadata { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; padding-block: 20px; margin: 0; border-bottom: 1px solid var(--mra-border); }
.file-metadata dt { color: var(--mra-muted); font-size: 12px; margin-bottom: 5px; }
.file-metadata dd { margin: 0; font-size: 13px; overflow-wrap: anywhere; }
.file-hash { grid-column: 1 / -1; }
.file-hash dd { font-family: ui-monospace, monospace; font-size: 11px; }
.file-parse-summary { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 18px 0; }
.file-parse-summary h3, .file-chunks-heading h3 { font-size: 14px; margin: 0; }
.file-parse-summary > span { color: var(--mra-muted); font-size: 12px; }
.file-parse-summary ul { flex-basis: 100%; padding-left: 18px; color: var(--mra-warning); font-size: 12px; }
.file-chunks-heading { display: flex; align-items: center; justify-content: space-between; padding: 12px 0; font-size: 12px; color: var(--mra-muted); }
.file-chunk { border-top: 1px solid var(--mra-border); padding: 16px 0; }
.file-chunk header { display: flex; align-items: center; gap: 10px; font-size: 12px; }
.file-chunk header strong { min-width: 0; overflow-wrap: anywhere; }
.file-chunk header > span { color: var(--mra-muted); }
.file-chunk header :deep(.el-button) { margin-left: auto; }
.file-chunk-text { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.7; font-size: 13px; margin: 12px 0 8px; }
.file-chunk-section { color: var(--mra-muted); font-size: 12px; margin: 10px 0 0; }
.file-chunk details { margin-block: 12px; font-size: 12px; }
.file-chunk summary { cursor: pointer; line-height: 1.7; }
.file-chunk summary:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
.file-detail-state { color: var(--mra-muted); padding: 20px 0; font-size: 13px; }
.file-detail-error { color: var(--mra-danger); background: var(--mra-danger-bg); padding: 12px; font-size: 13px; }
.file-chunks-pagination { display: flex; justify-content: center; align-items: center; gap: 12px; padding: 14px 0; font-size: 13px; }
@media (max-width: 420px) { .file-metadata { grid-template-columns: minmax(0, 1fr); } }
</style>
