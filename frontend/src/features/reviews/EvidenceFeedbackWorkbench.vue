<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElInput, ElTag, ElTooltip } from 'element-plus'
import { ArrowLeft, ArrowRight, Check, Close, Refresh, View } from '@element-plus/icons-vue'
import { useEvidenceFeedback } from './useEvidenceFeedback'
import FileNameLabel from '../documents/FileNameLabel.vue'

const props = defineProps<{ libraryId: string; getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ preview: [versionId: number, locator: Record<string, unknown>] }>()
const { rows, loading, error, offset, hasNext, pending, openLibrary, close, refresh, changePage, decide } = useEvidenceFeedback(props.getCsrf)
const reviewNotes = ref<Record<number, string>>({})
const statusLabels: Record<string, string> = { pending: '待核验', accepted: '核验通过', rejected: '已驳回' }
const categoryLabels: Record<string, string> = { content: '内容问题', locator: '定位问题', quality: '解析质量', other: '其他问题' }
const reprocessLabels: Record<string, string> = { queued: '排队中', processing: '解析中', review: '等待人工核对', done: '解析完成，尚未发布', failed: '解析失败', cancelled: '已取消', published: '已发布新解析代次' }
watch(() => props.libraryId, () => { reviewNotes.value = {}; void openLibrary(Number(props.libraryId)) }, { immediate: true })
onBeforeUnmount(close)
</script>

<template>
  <section class="feedback-workbench" aria-label="证据问题队列" :aria-busy="loading">
    <div class="feedback-heading"><h2>证据问题</h2>
      <ElTooltip content="刷新证据问题"><ElButton :icon="Refresh" aria-label="刷新证据问题" :disabled="loading || pending !== null" @click="refresh" /></ElTooltip>
    </div>
    <LoadingPulse v-if="loading" label="正在加载问题反馈" />
    <p v-if="error" class="feedback-error" role="alert">{{ error }}</p>
    <article v-for="row in rows" :key="row.id" class="feedback-row">
      <header><strong><FileNameLabel :name="row.document_name" /></strong><ElTag effect="plain" :type="row.status === 'accepted' ? 'success' : row.status === 'pending' ? 'warning' : 'info'">{{ statusLabels[row.status] }}</ElTag></header>
      <p class="feedback-metadata">反馈 #{{ row.id }} · 版本 #{{ row.version_id }} · {{ row.chunk_id }} · {{ categoryLabels[row.category] }}</p>
      <h3>原文证据</h3><p class="feedback-source">{{ row.source_text }}</p>
      <h3>问题说明</h3><p class="feedback-notes">{{ row.notes }}</p>
      <p v-if="row.review_notes" class="feedback-review-notes">审核说明：{{ row.review_notes }}</p>
      <p v-if="row.reprocess_task_id" class="feedback-review-notes">重处理任务 #{{ row.reprocess_task_id }}：{{ reprocessLabels[row.reprocess_status] || '请刷新核对状态' }}。<template v-if="row.reprocess_status !== 'published'">核验通过仅确认问题，新解析仍需人工核对后发布。</template></p>
      <p v-if="row.status === 'pending' && row.policy_current === false" class="feedback-review-notes">提交后的权限策略已变化。请重新核对当前原文与可见范围，再从文件详情提交新的反馈；旧记录保留。</p>
      <ElInput v-if="row.can_review" v-model="reviewNotes[row.id]" aria-label="反馈审核说明"
        type="textarea" :rows="2" :maxlength="500" :disabled="pending !== null" />
      <div class="feedback-actions">
        <ElTooltip content="定位原文"><ElButton :icon="View" :aria-label="`定位反馈原文 ${row.id}`" @click="emit('preview', row.version_id, row.locator)" /></ElTooltip>
        <ElButton v-if="row.can_review" :icon="Check" :disabled="pending !== null" @click="decide(row, 'accepted', reviewNotes[row.id] || '')">通过并重新解析</ElButton>
        <ElButton v-if="row.can_review" :icon="Close" :disabled="pending !== null" @click="decide(row, 'rejected', reviewNotes[row.id] || '')">驳回问题</ElButton>
        <span v-if="pending === row.id" role="status">正在提交决定</span>
      </div>
    </article>
    <p v-if="!rows.length && !loading && !error" class="feedback-state">当前知识库暂无可见问题反馈</p>
    <nav class="feedback-pagination" aria-label="问题反馈分页">
      <ElTooltip content="上一页问题"><ElButton :icon="ArrowLeft" aria-label="上一页问题" :disabled="loading || pending !== null || offset === 0" @click="changePage(-1)" /></ElTooltip>
      <span>第 {{ offset / 20 + 1 }} 页</span>
      <ElTooltip content="下一页问题"><ElButton :icon="ArrowRight" aria-label="下一页问题" :disabled="loading || pending !== null || !hasNext || offset >= 1000000" @click="changePage(1)" /></ElTooltip>
    </nav>
  </section>
</template>

<style scoped>
.feedback-workbench { margin-top: 28px; min-width: 0; }
.feedback-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; border-bottom: 1px solid var(--mra-border); padding-bottom: 14px; }
.feedback-heading h2 { font-size: 16px; }
.feedback-row { padding: 20px 0; border-bottom: 1px solid var(--mra-border); }
.feedback-row header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; font-size: 14px; }
.feedback-row header strong { min-width: 0; overflow-wrap: anywhere; }
.feedback-row header :deep(.el-tag) { flex-shrink: 0; }
.feedback-row h3 { font-size: 12px; color: var(--mra-muted); margin: 14px 0 6px; }
.feedback-metadata, .feedback-review-notes { font-size: 12px; color: var(--mra-muted); margin: 8px 0; overflow-wrap: anywhere; }
.feedback-source, .feedback-notes { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.65; font-size: 13px; margin-bottom: 12px; }
.feedback-source { border-left: 3px solid var(--mra-border); padding-left: 12px; }
.feedback-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 12px; }
.feedback-actions > span { font-size: 12px; color: var(--mra-muted); }
.feedback-state { color: var(--mra-muted); font-size: 13px; padding: 16px 0; margin: 0; }
.feedback-error { color: var(--mra-danger); background: var(--mra-danger-bg); padding: 12px; font-size: 13px; }
.feedback-pagination { display: flex; align-items: center; justify-content: center; gap: 12px; padding-top: 18px; font-size: 13px; }
.feedback-workbench :deep(.el-button) { margin: 0; height: 36px; min-width: 36px; }
</style>
