<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElInput, ElProgress, ElTag, ElTooltip } from 'element-plus'
import { Check, Close, Delete, Refresh, Upload, VideoPause, VideoPlay, View } from '@element-plus/icons-vue'
import 'element-plus/es/components/progress/style/css'
import { useUploadQueue, type PdfParserSelection } from './useUploadQueue'
import { parseQualityFlagMessage, parseTaskErrorMessage } from './parseTaskMessages'
import DocumentDetailsDrawer from '../documents/DocumentDetailsDrawer.vue'
import FileNameLabel from '../documents/FileNameLabel.vue'

type ParseTaskRow = {
  id: number; version_id: number; document_name: string; status: string; version_status: string
  actions: string[]; error_code: string; reviewNotes?: string; pause_reason?: string
  config_revision?: number; config_snapshot?: { actual_parser?: string; [key: string]: unknown }
  artifact: { id: number; quality_status: string; quality_flags: unknown[]; review_notes: string } | null
}
const props = defineProps<{
  libraryId: string; tasks: ParseTaskRow[]; loading: boolean; error: string; pending: number | null
  ownerId: number
  getCsrf: () => Promise<Record<string, string>>
}>()
const emit = defineEmits<{
  refresh: []; received: []; preview: [versionId: number, locator?: Record<string, unknown>]; action: [task: ParseTaskRow, action: string]
}>()
const selectedTask = ref<ParseTaskRow | null>(null)
const pdfParser = ref<PdfParserSelection>('native')
watch(() => [props.libraryId, props.ownerId], () => { selectedTask.value = null })
const policy = ref<{ max_file_bytes: number; allowed_extensions: string[] } | null>(null)
const policyError = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const resumeInput = ref<HTMLInputElement | null>(null)
const resumeEntryId = ref('')
let policyRequest = 0
let disposed = false
const { entries, persistenceError, addFiles, pause, resume, reattach, cancel, suspend, openScope, clearFinished, canResume } = useUploadQueue(
  props.getCsrf, entry => { if (!disposed && entry.libraryId === Number(props.libraryId)) emit('received') })
watch(() => [props.libraryId, props.ownerId], async () => {
  const requestId = ++policyRequest
  policy.value = null; policyError.value = ''; pdfParser.value = 'native'
  await suspend()
  if (!props.libraryId || !props.ownerId || requestId !== policyRequest || disposed) return
  try {
    const response = await fetch(`/api/documents/upload-policy/?knowledge_base_id=${encodeURIComponent(props.libraryId)}`,
      { credentials: 'same-origin', headers: { 'X-Upload-Owner': String(props.ownerId) }, signal: AbortSignal.timeout(30_000) })
    if (!response.ok) throw new Error('当前知识库无上传权限或暂不可用')
    const data = await response.json()
    if (!Number.isSafeInteger(data.max_file_bytes) || data.max_file_bytes < 1
        || !Array.isArray(data.allowed_extensions)) throw new Error('无法确认文件接入限制')
    if (requestId !== policyRequest || disposed) return
    await openScope(props.ownerId, Number(props.libraryId))
    if (requestId === policyRequest && !disposed) policy.value = data
  } catch (failure) {
    if (requestId === policyRequest && !disposed) policyError.value = failure instanceof Error ? failure.message : '无法读取文件接入限制'
  }
}, { immediate: true })
onBeforeUnmount(() => { disposed = true; policyRequest += 1; void suspend() })
async function selectOriginal(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]; input.value = ''
  if (file && resumeEntryId.value) await reattach(resumeEntryId.value, file)
}
async function selectFiles(event: Event) {
  const input = event.target as HTMLInputElement
  if (!input.files?.length || !policy.value) return
  const files = Array.from(input.files)
  input.value = ''
  await addFiles(files, Number(props.libraryId), policy.value, pdfParser.value)
}
const uploadLabels: Record<string, string> = {
  hashing: '校验原文件', awaiting_file: '等待原文件',
  queued: '等待上传', uploading: '上传中', paused: '已暂停', finalizing: '校验中', failed: '上传失败',
  cancelling: '取消中', cancel_failed: '取消未确认', cancelled: '已取消', received: '已接收',
}
const parseLabels: Record<string, string> = { queued: '排队', processing: '处理中', review: '待审核', done: '解析完成', failed: '解析失败', cancelled: '已取消' }
const qualityLabels: Record<string, string> = { ready: '自动检查通过', review: '待人工检查', approved: '人工通过', rejected: '人工驳回' }
function parseStatusLabel(task: ParseTaskRow) {
  const quality = task.artifact?.quality_status
  return task.status === 'review' && (quality === 'approved' || quality === 'rejected')
    ? qualityLabels[quality] : parseLabels[task.status] || task.status
}
function sizeLabel(bytes: number) { return bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / (1024 * 1024)).toFixed(1)} MiB` }
function progress(received: number, size: number) { return size > 0 ? Math.floor(received / size * 100) : 0 }
</script>

<template>
  <section class="uploads-workbench" aria-label="上传工作台">
    <div class="uploads-toolbar">
      <label class="uploads-parser-choice">PDF 解析方式
        <select v-model="pdfParser" aria-label="PDF 解析方式" :disabled="!policy">
          <option value="native">本地原生解析</option>
          <option value="mineru">MinerU（需外发审批和人工复核）</option>
        </select>
      </label>
      <ElButton type="primary" :icon="Upload" :disabled="!policy" @click="fileInput?.click()">上传文件</ElButton>
      <input ref="fileInput" class="uploads-input" type="file" multiple :accept="policy?.allowed_extensions.join(',')"
        aria-label="选择上传文件" @change="selectFiles">
      <input ref="resumeInput" class="uploads-input" type="file" aria-label="重新选择原文件" @change="selectOriginal">
      <span v-if="policy">单文件上限 {{ sizeLabel(policy.max_file_bytes) }}</span>
      <ElTooltip content="刷新解析任务"><ElButton :icon="Refresh" aria-label="刷新解析任务" :disabled="loading || !libraryId" @click="emit('refresh')" /></ElTooltip>
    </div>
    <p class="uploads-parser-note">选择只用于新添加的 PDF；已有上传保持创建时的解析配置。其他格式使用知识库默认处理。MinerU 仅在知识库已获准外发时运行，结果需人工复核。</p>
    <p v-if="policyError || error" class="uploads-error" role="alert">{{ policyError || error }}</p>
    <p v-if="persistenceError" class="uploads-error" role="alert">{{ persistenceError }}</p>
    <template v-if="entries.length">
      <div class="uploads-heading"><h2>文件接收</h2>
        <ElTooltip content="清理已接收和已取消记录"><ElButton :icon="Delete" aria-label="清理已接收和已取消记录" @click="clearFinished" /></ElTooltip>
      </div>
      <article v-for="entry in entries" :key="entry.id" class="upload-file-row">
        <div class="upload-file-name"><strong><FileNameLabel :name="entry.name" /></strong><span>{{ uploadLabels[entry.state] }}</span></div>
        <p class="uploads-parser-note">解析配置：{{ entry.processOverrides.parser_engine === 'mineru' ? 'MinerU（需人工复核）' : entry.processOverrides.parser_engine === 'pdfplumber' ? '本地原生解析' : '知识库默认处理（冻结记录）' }}</p>
        <ElProgress :percentage="progress(entry.received, entry.size)" :stroke-width="4" :show-text="false"
          :status="entry.state === 'received' ? 'success' : ['failed', 'cancel_failed'].includes(entry.state) ? 'exception' : undefined"
          :aria-label="`${entry.name} 已接收 ${entry.received} 字节，共 ${entry.size} 字节`" />
        <div class="upload-file-footer"><span>{{ sizeLabel(entry.received) }} / {{ sizeLabel(entry.size) }}<span v-if="entry.versionId"> · 版本 #{{ entry.versionId }}</span></span>
          <div class="upload-file-actions">
            <ElTooltip v-if="entry.state === 'awaiting_file'" content="重新选择原文件">
              <ElButton :icon="Upload" :aria-label="`重新选择原文件 ${entry.name}`" @click="resumeEntryId = entry.id; resumeInput?.click()" />
            </ElTooltip>
            <ElTooltip v-if="['queued', 'uploading'].includes(entry.state)" content="暂停上传"><ElButton :icon="VideoPause" :aria-label="`暂停上传 ${entry.name}`" @click="pause(entry.id)" /></ElTooltip>
            <ElTooltip v-if="canResume(entry.id)" :content="entry.state === 'paused' ? '继续上传' : '重试上传'">
              <ElButton :icon="entry.state === 'paused' ? VideoPlay : Refresh" :aria-label="`${entry.state === 'paused' ? '继续上传' : '重试上传'} ${entry.name}`" @click="resume(entry.id)" />
            </ElTooltip>
            <ElTooltip v-if="!['received', 'cancelled', 'cancelling'].includes(entry.state)" :content="entry.state === 'cancel_failed' ? '重试取消' : '取消上传'">
              <ElButton :icon="Close" :aria-label="`取消上传 ${entry.name}`" @click="cancel(entry.id)" />
            </ElTooltip>
          </div>
        </div>
        <p v-if="entry.error" class="uploads-file-error" role="status">{{ entry.error }}</p>
      </article>
    </template>
    <div class="uploads-heading"><h2>解析与审核</h2><span role="status">{{ loading ? '正在加载任务' : `${tasks.length} 个可见任务` }}</span></div>
    <article v-for="task in tasks" :key="task.id" class="parse-task-row">
      <header><strong><FileNameLabel :name="task.document_name" /></strong><ElTag effect="plain" :type="task.status === 'failed' || task.artifact?.quality_status === 'rejected' ? 'danger' : task.artifact?.quality_status === 'approved' ? 'success' : task.status === 'review' ? 'warning' : 'info'">{{ parseStatusLabel(task) }}</ElTag></header>
      <div class="parse-task-metadata"><span>任务 #{{ task.id }} · 版本 #{{ task.version_id }}</span>
        <span v-if="task.artifact">{{ qualityLabels[task.artifact.quality_status] || task.artifact.quality_status }}</span>
        <span v-if="task.config_snapshot?.actual_parser">处理器 {{ task.config_snapshot.actual_parser }} · 配置 r{{ task.config_revision || 1 }}</span>
      </div>
      <p v-if="task.error_code" class="uploads-file-error">失败原因：{{ parseTaskErrorMessage(task.error_code) }}</p>
      <p v-if="task.status === 'queued' && task.pause_reason" role="status">{{ task.pause_reason === 'resource_pressure_paused' ? '资源压力较高，解析等待运维恢复；尚未开始本次处理。' : '容量状态暂不可用，解析保持排队，请联系运维。' }}</p>
      <ul v-if="task.artifact?.quality_flags?.length" class="parse-task-flags"><li v-for="(flag, index) in task.artifact.quality_flags" :key="index">{{ parseQualityFlagMessage(flag) }}</li></ul>
      <p v-if="task.artifact?.review_notes" class="parse-task-review">上次审核：{{ task.artifact.review_notes }}</p>
      <ElInput v-if="task.actions?.includes('review')" v-model="task.reviewNotes" type="textarea" :rows="2"
        aria-label="审核说明" placeholder="审核说明" :maxlength="500" :disabled="pending !== null" />
      <div class="parse-task-actions">
        <ElButton v-if="task.artifact?.id" @click="selectedTask = task">查看本次解析</ElButton>
        <ElTooltip content="查看原文"><ElButton :icon="View" :aria-label="`查看原文 ${task.document_name}`" @click="emit('preview', task.version_id)" /></ElTooltip>
        <ElButton v-if="task.actions?.includes('review')" :icon="Check" :disabled="pending !== null" @click="emit('action', task, 'approve')">审核通过</ElButton>
        <ElButton v-if="task.actions?.includes('review')" :icon="Close" :disabled="pending !== null" @click="emit('action', task, 'reject')">驳回</ElButton>
        <ElButton v-if="task.actions?.includes('publish')" type="primary" :disabled="pending !== null" @click="emit('action', task, 'publish')">发布至检索</ElButton>
        <ElTooltip v-if="task.actions?.includes('retry')" content="重新解析整个文件版本，保留已有解析记录"><ElButton :icon="Refresh" :disabled="pending !== null" aria-label="重试解析" @click="emit('action', task, 'retry')" /></ElTooltip>
        <ElTooltip v-if="task.actions?.includes('cancel')" content="取消解析"><ElButton :icon="Close" :disabled="pending !== null" aria-label="取消解析" @click="emit('action', task, 'cancel')" /></ElTooltip>
        <span v-if="pending === task.id" role="status">正在提交</span>
      </div>
      <p v-if="task.status === 'review' && task.actions?.includes('retry')" class="uploads-parser-note">本次解析覆盖不完整。重试会重新解析整个文件版本，保留已有记录；结果完整并经过审核后才能发布。</p>
    </article>
    <p v-if="!tasks.length && !loading" class="uploads-empty">当前知识库没有可见解析任务</p>
    <DocumentDetailsDrawer v-if="selectedTask?.artifact" :version-id="selectedTask.version_id"
      :artifact-id="selectedTask.artifact.id" :library-id="Number(libraryId)" :get-csrf="getCsrf"
      @close="selectedTask = null" @changed="emit('refresh')" @preview="(id, locator) => emit('preview', id, locator)" />
  </section>
</template>

<style scoped>
.uploads-workbench { min-width: 0; }
.uploads-toolbar, .uploads-heading { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.uploads-toolbar > span, .uploads-heading > span { color: var(--mra-muted); font-size: 12px; }
.uploads-toolbar > :last-child, .uploads-heading > :last-child { margin-left: auto; }
.uploads-parser-choice { display: grid; gap: 5px; font-size: 12px; max-width: 100%; }
.uploads-parser-choice select { min-height: 36px; max-width: 100%; padding: 6px 8px; font: inherit; border: 1px solid var(--mra-border); border-radius: 4px; }
.uploads-parser-choice select:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
.uploads-parser-note { color: var(--mra-muted); font-size: 12px; line-height: 1.6; overflow-wrap: anywhere; }
.uploads-input { display: none; }
.uploads-heading { padding: 22px 0 12px; border-bottom: 1px solid var(--mra-border); }
.uploads-heading h2 { font-size: 16px; }
.uploads-workbench :deep(.el-button) { margin: 0; min-width: 36px; height: 36px; padding: 8px 10px; }
.uploads-workbench :deep(.el-button--primary) { --el-button-bg-color: var(--mra-accent); --el-button-border-color: var(--mra-accent); --el-button-hover-bg-color: var(--mra-accent-hover); --el-button-hover-border-color: var(--mra-accent); }
.upload-file-row { border-bottom: 1px solid var(--mra-border); padding: 16px 0; }
.upload-file-name { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; margin-bottom: 10px; font-size: 13px; }
.upload-file-name strong, .parse-task-row strong { overflow-wrap: anywhere; }
.upload-file-name > span { flex-shrink: 0; color: var(--mra-muted); font-size: 12px; }
.upload-file-footer { display: flex; justify-content: space-between; align-items: center; gap: 12px; font-size: 12px; color: var(--mra-muted); margin-top: 10px; }
.upload-file-actions { display: flex; gap: 6px; }
.uploads-file-error, .uploads-error { color: var(--mra-danger); font-size: 13px; overflow-wrap: anywhere; }
.uploads-error { padding: 12px; background: var(--mra-danger-bg); }
.uploads-file-error { margin: 10px 0 0; }
.parse-task-row { padding: 20px 0; border-bottom: 1px solid var(--mra-border); }
.parse-task-row header { display: flex; align-items: center; gap: 12px; font-size: 14px; }
.parse-task-row header :deep(.el-tag) { flex-shrink: 0; }
.parse-task-metadata { display: flex; flex-wrap: wrap; gap: 12px; font-size: 12px; color: var(--mra-muted); margin: 8px 0; }
.parse-task-flags, .parse-task-review { color: var(--mra-warning); font-size: 12px; margin: 10px 0; }
.parse-task-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 12px; }
.parse-task-actions > span { font-size: 12px; color: var(--mra-muted); }
.uploads-empty { padding: 24px 0; color: var(--mra-muted); font-size: 13px; }
</style>
