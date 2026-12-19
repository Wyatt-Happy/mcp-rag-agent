<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElCheckbox, ElInput } from 'element-plus'
import { useDocumentGovernance } from './useDocumentGovernance'

const props = defineProps<{ versionId: number; libraryId: number; getCsrf: () => Promise<Record<string, string>> }>()
const { data, busy, error, saved, open, close, refresh, save } = useDocumentGovernance(props.getCsrf)
const retentionDate = ref('')
const legalHold = ref(false)
const reason = ref('')
const frozen = computed(() => busy.value || data.value?.governance_locked || data.value?.legal_hold && !data.value?.can_change_legal_hold)
watch(() => [props.versionId, props.libraryId], () => { void open(props.versionId, props.libraryId) }, { immediate: true })
watch(data, value => {
  legalHold.value = value?.legal_hold ?? false; reason.value = value?.legal_hold_reason ?? ''
  retentionDate.value = ''
  if (value?.retention_until) {
    const local = new Date(value.retention_until)
    local.setMinutes(local.getMinutes() - local.getTimezoneOffset())
    retentionDate.value = local.toISOString().slice(0, 19)
  }
})
onBeforeUnmount(close)
function submit() {
  let expiry = retentionDate.value ? new Date(retentionDate.value).toISOString() : null
  if (data.value?.retention_until && expiry) {
    const previous = new Date(data.value.retention_until)
    previous.setMilliseconds(0)
    if (previous.toISOString() === expiry) expiry = data.value.retention_until
  }
  void save(expiry, legalHold.value, reason.value)
}
</script>

<template>
  <section v-if="data || busy || error" class="document-governance" aria-label="文件保留管理">
    <h3>文件保留管理</h3>
    <LoadingPulse v-if="busy" label="正在处理治理记录" />
    <p v-if="error" class="governance-error" role="alert">{{ error }}</p>
    <p v-if="saved" class="governance-saved" role="status">治理记录已保存</p>
    <form v-if="data" @submit.prevent="submit">
      <p class="governance-note">保留期限和法律保留限制删除，不改变文件访问权限。</p>
      <p v-if="data.governance_locked" class="governance-note">原文与解析索引已清理，治理记录只读；其他派生与备份清理另行核验。</p>
      <label>保留至（本地时间）<input v-model="retentionDate" type="datetime-local" step="1" aria-label="保留至（本地时间）" :disabled="frozen" /></label>
      <ElCheckbox v-model="legalHold" :disabled="busy || data.governance_locked || !data.can_change_legal_hold">法律保留</ElCheckbox>
      <p v-if="!data.can_change_legal_hold" class="governance-note">法律保留由安全管理员设置或解除。</p>
      <label>治理说明<ElInput v-model="reason" type="textarea" :rows="2" :maxlength="500" aria-label="治理说明" :disabled="frozen" /></label>
      <p v-if="data.legal_hold_set_at" class="governance-note">法律保留设置于 {{ new Date(data.legal_hold_set_at).toLocaleString('zh-CN') }}</p>
      <div class="governance-actions"><ElButton native-type="submit" type="primary" :disabled="frozen">保存治理记录</ElButton>
        <ElButton :disabled="busy" @click="refresh">重新加载治理记录</ElButton></div>
    </form>
    <ElButton v-else-if="error" :disabled="busy" @click="refresh">重新加载治理记录</ElButton>
  </section>
</template>

<style scoped>
.document-governance { border-block: 1px solid var(--mra-border); padding-block: 16px; }
.document-governance h3 { margin: 0 0 12px; font-size: 14px; }
.document-governance form { display: grid; gap: 12px; }
.document-governance label { display: grid; gap: 6px; font-size: 12px; }
.document-governance input { width: 100%; min-width: 0; box-sizing: border-box; min-height: 36px; padding: 6px 10px; border: 1px solid var(--mra-border); border-radius: 4px; font: inherit; }
.document-governance input:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
.governance-note { font-size: 12px; color: var(--mra-muted); margin: 0; line-height: 1.6; }
.governance-error { color: var(--mra-danger); font-size: 12px; overflow-wrap: anywhere; }
.governance-saved { color: var(--mra-success); font-size: 12px; }
.governance-actions { display: flex; flex-wrap: wrap; gap: 8px; }
</style>
