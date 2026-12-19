<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElCheckbox, ElInput } from 'element-plus'
import { Check, Delete } from '@element-plus/icons-vue'
import { useDocumentDeletion } from './useDocumentDeletion'

const props = defineProps<{ versionId: number; libraryId: number; documentName?: string; getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ changed: [] }>()
const { governance, record, busy, error, open, close, refresh, request, reapprove } = useDocumentDeletion(props.getCsrf, () => emit('changed'))
const reason = ref('')
const confirmed = ref(false)
const labels = { pending: '已撤下，等待清理', blocked: '已撤下，清理受阻', core_purged: '本地核心清理完成' }
const groups: Record<string, string> = { external_processing: '外部解析或云处理副本', knowledge_graph: '图谱派生内容',
  standard_proofs: '标准修订、采用关系与证据记录', reviews_training: '审核、训练任务或模型工件',
  conversation: '历史对话与记忆', agents: 'Agent 结果或检查点' }
const reasons: Record<string, string> = { legal_hold: '上次清理因法律保留受阻；解除保留后需核对并重新提交。',
  retention_period: '上次清理因保留期限受阻；期限结束后需核对并重新提交。', derived_assets_pending: '仍有派生资产需要清理或核验。',
  parser_still_running: '解析进程尚未退出，等待资源回收。', approval_identity_or_scope_changed: '原批准人的身份或权限发生变化，需要重新核对并提交。',
  source_identity_changed: '原文版本身份发生变化，需要管理员核查。', source_integrity_changed: '原文字节校验不一致，需要管理员核查。',
  shared_source_reference: '原文仍有其他版本引用，需要管理员核查。', core_purge_failed: '清理未完成，请联系管理员核查后重试。' }
Object.assign(reasons, {
  standard_proof_legal_hold: '标准证据正在法律保留期间，当前不能继续清理。',
  standard_proof_retention_period: '标准证据保留期限尚未结束，当前不能继续清理。',
  standard_proof_retention_unknown: '标准证据的保管记录尚未确认，需要管理员核查。',
  standard_proof_scope_unknown: '标准证据的项目范围尚未确认，需要管理员核查。',
})
const held = computed(() => governance.value?.legal_hold || governance.value?.retention_until != null
  && Date.parse(governance.value.retention_until) > Date.now())
const canSubmit = computed(() => governance.value?.can_request_deletion && !held.value && !busy.value
  && (!record.value || record.value.can_reapprove && ['pending', 'blocked'].includes(record.value.status)))
watch(() => [props.versionId, props.libraryId], () => {
  reason.value = ''; confirmed.value = false; void open(props.versionId, props.libraryId)
}, { immediate: true })
watch(record, () => { reason.value = ''; confirmed.value = false })
onBeforeUnmount(close)
async function submit() {
  if (record.value) await reapprove(reason.value, confirmed.value)
  else await request(reason.value, confirmed.value)
  confirmed.value = false
}
</script>

<template>
  <section v-if="governance || record || busy || error" class="document-deletion" aria-label="版本删除与清理状态">
    <h3>版本删除与清理状态</h3>
    <p>{{ documentName || '当前文件' }} · 版本记录 #{{ versionId }}</p>
    <LoadingPulse v-if="busy" label="正在核对删除状态" />
    <p v-if="error" role="alert" class="deletion-error">{{ error }}</p>
    <template v-if="record">
      <p role="status"><strong>{{ labels[record.status] }}</strong></p>
      <p>删除批准代次 {{ record.requested_revision }}</p>
      <p v-if="record.status === 'pending'">文件已停止提供检索和原文访问；后台清理尚未完成。</p>
      <p v-if="record.status === 'blocked'">{{ reasons[record.blocked_reason] || '清理需要进一步核查，尚未完成。' }}</p>
      <ul v-if="record.remaining_asset_groups.length"><li v-for="group in record.remaining_asset_groups" :key="group">{{ groups[group] || '其他派生资产' }}</li></ul>
      <p v-if="record.status === 'core_purged'">原文、暂存、解析和本地索引的核心清理已完成；备份及外部副本仍按各自流程核验。</p>
    </template>
    <p v-if="held">法律保留或保留期限正在生效，当前不能提交删除。</p>
    <p v-if="governance && !governance.can_request_deletion">当前身份可查看治理状态，没有删除权限。</p>
    <form v-if="governance?.can_request_deletion && (!record || record.can_reapprove)" @submit.prevent="submit">
      <p v-if="record">重新批准后将由当前身份确认删除，文件仍保持撤下状态。</p>
      <p v-else>提交后立即撤下此版本并清理关联内容。此操作不能通过重新发布来撤销。</p>
      <label>{{ record ? '重批准说明' : '删除说明' }}<ElInput v-model="reason" type="textarea" :rows="2" :maxlength="500"
        :aria-label="record ? '重批准说明' : '删除说明'" :disabled="!canSubmit" /></label>
      <ElCheckbox v-model="confirmed" :disabled="!canSubmit">{{ record ? '确认重新批准上述版本及关联内容的删除' : '确认删除上述文件版本及其关联内容' }}</ElCheckbox>
      <ElButton type="danger" :icon="record ? Check : Delete" native-type="submit" :disabled="!canSubmit || !confirmed || !reason.trim()">
        {{ record ? '重新批准删除' : '提交版本删除' }}
      </ElButton>
    </form>
    <ElButton :disabled="busy" @click="refresh">刷新删除状态</ElButton>
  </section>
</template>

<style scoped>
.document-deletion { border-block: 1px solid var(--mra-border); padding-block: 16px; margin-block: 12px; font-size: 13px; line-height: 1.65; overflow-wrap: anywhere; }
.document-deletion h3 { font-size: 14px; margin: 0 0 10px; }
.document-deletion form, .document-deletion label { display: grid; gap: 10px; margin-block: 12px; }
.document-deletion :deep(.el-checkbox) { height: auto; white-space: normal; align-items: flex-start; }
.document-deletion :deep(.el-checkbox__label) { white-space: normal; line-height: 1.6; }
.deletion-error { color: var(--mra-danger); }
</style>
