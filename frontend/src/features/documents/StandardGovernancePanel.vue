<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElInput, ElTag } from 'element-plus'
import { useStandardGovernance } from './useStandardGovernance'
import type { StandardRecord } from './useStandardGovernance'

const props = defineProps<{ versionId: number; libraryId: number; sourceSha256: string; getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ changed: [] }>()
const { revisions, adoptions, busy, error, saved, open, close, refresh, propose, adopt, decide, adoptionOptions } = useStandardGovernance(props.getCsrf)
const number = ref(''), effectiveFrom = ref(''), effectiveTo = ref(''), regionCodes = ref(''), purposeCodes = ref(''), proposalReason = ref('')
const selectedRevision = ref(''), selectedProject = ref(''), region = ref(''), purpose = ref(''), validFrom = ref(''), validTo = ref(''), adoptionReason = ref('')
const decisionReasons = ref<Record<string, string>>({})
const options = computed(adoptionOptions)
const selectedStandard = computed(() => options.value.find(row => row.id === Number(selectedRevision.value)))
const sections = computed(() => [
  { domain: 'standard-governance' as const, title: '标准元数据审核', history: revisions.value },
  { domain: 'standard-adoptions' as const, title: '项目旧版采用', history: adoptions.value },
])
const statusLabels = { pending: '待审批', approved: '已批准', rejected: '已驳回', revoked: '已撤销' }
function resetForms() {
  number.value = ''; effectiveFrom.value = ''; effectiveTo.value = ''; regionCodes.value = ''; purposeCodes.value = ''; proposalReason.value = ''
  selectedRevision.value = ''; selectedProject.value = ''; region.value = ''; purpose.value = ''; validFrom.value = ''; validTo.value = ''; adoptionReason.value = ''; decisionReasons.value = {}
}
watch(() => [props.versionId, props.libraryId, props.sourceSha256], () => {
  resetForms(); void open(props.versionId, props.libraryId, props.sourceSha256)
}, { immediate: true })
watch(selectedRevision, () => { region.value = ''; purpose.value = '' })
watch(saved, value => { if (value) { resetForms(); emit('changed') } })
onBeforeUnmount(close)
function timestamp(value: string) {
  const result = new Date(value)
  return value && Number.isFinite(result.getTime()) ? result.toISOString() : ''
}
function displayTime(value?: string | null) { return value ? new Date(value).toLocaleString('zh-CN') : '未设置终止时间' }
function scopeCodes(value: string) { return value.trim().split(/[\s,，]+/).filter(Boolean) }
function submitStandard() {
  void propose({ standard_number: number.value, effective_from: timestamp(effectiveFrom.value),
    effective_to: effectiveTo.value ? timestamp(effectiveTo.value) : null,
    region_codes: scopeCodes(regionCodes.value), purpose_codes: scopeCodes(purposeCodes.value) }, proposalReason.value)
}
function submitAdoption() {
  void adopt({ standard_revision_id: Number(selectedRevision.value), project_id: Number(selectedProject.value),
    region_code: region.value, purpose_code: purpose.value, valid_from: timestamp(validFrom.value),
    valid_to: timestamp(validTo.value), reason: adoptionReason.value })
}
function decisionKey(domain: string, record: StandardRecord) { return `${domain}:${record.id}` }
</script>

<template>
  <section class="standard-panel" aria-label="标准治理与项目采用">
    <header><h3>标准治理与项目采用</h3><ElButton :disabled="busy" @click="refresh()">重新加载标准记录</ElButton></header>
    <p v-if="busy" role="status">正在处理标准记录</p>
    <p v-if="error" class="standard-error" role="alert">{{ error }}</p>
    <p v-if="saved" class="standard-saved" role="status">操作已提交，最新状态已重新加载</p>
    <p class="standard-note">标准有效期、批准范围和项目采用分别审核。项目采用只记录项目依据，强制性规则尚未核验，不代表自动豁免。</p>
    <details v-if="revisions?.can_request === true" class="standard-form-section">
      <summary>提议标准元数据</summary>
      <form @submit.prevent="submitStandard">
        <p class="standard-note">提交后由独立审核者批准；日期不能从上传时间推定。范围使用已管理的代码，多个代码以逗号或空格分隔。</p>
        <label>标准编号<ElInput v-model="number" aria-label="标准编号" :maxlength="128" :disabled="busy" /></label>
        <div class="standard-fields">
          <label>生效时间（本地时间）<input v-model="effectiveFrom" type="datetime-local" step="1" required :disabled="busy" /></label>
          <label>终止时间（可空，本地时间）<input v-model="effectiveTo" type="datetime-local" step="1" :disabled="busy" /></label>
          <label>地区代码<ElInput v-model="regionCodes" aria-label="地区代码" placeholder="例如 CN，按自定义分类代码填写" :disabled="busy" /></label>
          <label>用途代码<ElInput v-model="purposeCodes" aria-label="用途代码" placeholder="按业务用途代码填写" :disabled="busy" /></label>
        </div>
        <label>元数据依据说明<ElInput v-model="proposalReason" aria-label="元数据依据说明" type="textarea" :maxlength="500" :rows="2" :disabled="busy" /></label>
        <ElButton type="primary" native-type="submit" :disabled="busy">提交标准提议</ElButton>
      </form>
    </details>
    <details v-if="adoptions?.can_request === true && options.length && adoptions.request_projects?.length" class="standard-form-section">
      <summary>申请项目采用旧版标准</summary>
      <form @submit.prevent="submitAdoption">
        <label>已批准且可采用的标准<select v-model="selectedRevision" required :disabled="busy">
          <option value="" disabled>选择批准记录</option><option v-for="item in options" :key="item.id" :value="String(item.id)">{{ item.standard.standard_number }} · 批准记录 {{ item.id }}</option>
        </select></label>
        <p v-if="selectedStandard" class="standard-note">标准终止时间：{{ displayTime(selectedStandard.standard.effective_to) }}。采用期限和用途只适用于下列项目范围。</p>
        <label>采用项目<select v-model="selectedProject" required :disabled="busy"><option value="" disabled>选择有申请权限的项目</option>
          <option v-for="project in adoptions.request_projects" :key="project.id" :value="String(project.id)">{{ project.name }}（{{ project.id }}）</option>
        </select></label>
        <div class="standard-fields">
          <label>采用地区<select v-model="region" required :disabled="busy || !selectedStandard"><option value="" disabled>选择批准地区</option>
            <option v-for="item in selectedStandard?.standard.region_codes" :key="item" :value="item">{{ item }}</option></select></label>
          <label>采用用途<select v-model="purpose" required :disabled="busy || !selectedStandard"><option value="" disabled>选择批准用途</option>
            <option v-for="item in selectedStandard?.standard.purpose_codes" :key="item" :value="item">{{ item }}</option></select></label>
          <label>采用开始（本地时间）<input v-model="validFrom" type="datetime-local" step="1" required :disabled="busy" /></label>
          <label>采用截止（本地时间）<input v-model="validTo" type="datetime-local" step="1" required :disabled="busy" /></label>
        </div>
        <label>项目采用依据<ElInput v-model="adoptionReason" aria-label="项目采用依据" type="textarea" :maxlength="500" :rows="2" :disabled="busy" /></label>
        <ElButton type="primary" native-type="submit" :disabled="busy">提交采用申请</ElButton>
      </form>
    </details>
    <p v-if="adoptions?.can_request === true && !options.length" class="standard-note">当前没有具备有效批准来源的旧版标准可申请采用；请先核对标准元数据批准记录。</p>
    <section v-for="section in sections" :key="section.domain" class="standard-history" :aria-label="section.title">
      <template v-if="section.history">
        <h4>{{ section.title }}</h4>
        <p v-if="!section.history.results.length" class="standard-note">暂无记录</p>
        <article v-for="record in section.history.results" :key="record.id" class="standard-record">
          <header><strong>记录 {{ record.id }} · 修订 {{ record.record_revision }}</strong>
            <ElTag :type="record.status === 'rejected' || record.status === 'revoked' ? 'danger' : record.status === 'pending' ? 'warning' : 'success'" effect="plain">{{ statusLabels[record.status] }}</ElTag>
          </header>
          <p class="standard-note">来源状态：{{ record.current ? '当前证据绑定有效' : '尚未具备当前有效证据绑定' }}</p>
          <dl v-if="record.standard">
            <div><dt>标准编号</dt><dd>{{ record.standard.standard_number }}</dd></div>
            <div><dt>有效期</dt><dd>{{ displayTime(record.standard.effective_from) }} 至 {{ displayTime(record.standard.effective_to) }}</dd></div>
            <div><dt>地区 / 用途</dt><dd>{{ record.standard.region_codes.join('、') }} / {{ record.standard.purpose_codes.join('、') }}</dd></div>
          </dl>
          <dl v-else>
            <div><dt>项目 / 标准批准记录</dt><dd>{{ record.project_id }} / {{ record.standard_revision_id }}</dd></div>
            <div><dt>地区 / 用途</dt><dd>{{ record.region_code }} / {{ record.purpose_code }}</dd></div>
            <div><dt>采用期限</dt><dd>{{ displayTime(record.valid_from) }} 至 {{ displayTime(record.valid_to) }}</dd></div>
          </dl>
          <p class="standard-reason">申请依据：{{ record.reason }}</p>
          <p v-if="record.decision_reason" class="standard-reason">审核说明：{{ record.decision_reason }}</p>
          <p v-if="record.revocation_reason" class="standard-reason">撤销说明：{{ record.revocation_reason }}</p>
          <details><summary>来源与范围指纹</summary><dl>
            <div><dt>原文 SHA-256</dt><dd>{{ record.source_sha256 }}</dd></div>
            <div v-if="record.source_metadata_sha256"><dt>申请元数据</dt><dd>{{ record.source_metadata_sha256 }}</dd></div>
            <div v-if="record.approved_metadata_sha256"><dt>批准元数据</dt><dd>{{ record.approved_metadata_sha256 }}</dd></div>
            <div v-if="record.scope_sha256"><dt>采用范围</dt><dd>{{ record.scope_sha256 }}</dd></div>
          </dl></details>
          <div v-if="record.can_approve === true || record.can_reject === true || record.can_revoke === true" class="standard-decision">
            <label>审批或撤销说明<ElInput v-model="decisionReasons[decisionKey(section.domain, record)]" :aria-label="`记录 ${record.id} 审批或撤销说明`" type="textarea" :maxlength="500" :rows="2" :disabled="busy" /></label>
            <div class="standard-actions">
              <ElButton v-if="record.can_approve === true && record.status === 'pending'" type="primary" :disabled="busy" @click="decide(section.domain, record, 'approve', decisionReasons[decisionKey(section.domain, record)] || '')">批准</ElButton>
              <ElButton v-if="record.can_reject === true && record.status === 'pending'" :disabled="busy" @click="decide(section.domain, record, 'reject', decisionReasons[decisionKey(section.domain, record)] || '')">驳回</ElButton>
              <ElButton v-if="record.can_revoke === true && record.status === 'approved'" type="danger" plain :disabled="busy" @click="decide(section.domain, record, 'revoke', decisionReasons[decisionKey(section.domain, record)] || '')">撤销批准</ElButton>
            </div>
          </div>
        </article>
        <ElButton v-if="section.history.next_before" :disabled="busy" @click="refresh({ domain: section.domain, cursor: section.history.next_before })">更早的{{ section.title }}记录</ElButton>
      </template>
    </section>
  </section>
</template>

<style scoped>
.standard-panel { border-block: 1px solid var(--mra-border); padding-block: 16px; font-size: 12px; }
.standard-panel header, .standard-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.standard-panel > header { justify-content: space-between; }
.standard-panel h3 { font-size: 14px; margin: 0; }
.standard-panel h4 { font-size: 13px; margin: 14px 0 8px; }
.standard-note { color: var(--mra-muted); line-height: 1.7; margin-block: 10px; }
.standard-error { color: var(--mra-danger); overflow-wrap: anywhere; }
.standard-saved { color: var(--mra-success); }
.standard-form-section { margin-block: 14px; }
.standard-panel summary { cursor: pointer; line-height: 1.8; }
.standard-panel form, .standard-decision { display: grid; gap: 12px; margin-top: 12px; }
.standard-panel label { display: grid; gap: 6px; }
.standard-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.standard-panel input, .standard-panel select { width: 100%; min-width: 0; box-sizing: border-box; min-height: 36px; padding: 6px 8px; border: 1px solid var(--mra-border); border-radius: 4px; font: inherit; background: var(--mra-surface); }
.standard-panel :is(input, select, summary):focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
.standard-panel form > :deep(.el-button) { justify-self: start; }
.standard-record { padding: 12px; margin-block: 10px; border: 1px solid var(--mra-border); border-radius: 6px; }
.standard-panel dl { margin-block: 10px; display: grid; gap: 7px; }
.standard-panel dt { color: var(--mra-muted); }
.standard-panel dd { margin: 3px 0 0; overflow-wrap: anywhere; line-height: 1.6; }
.standard-reason { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.7; }
@media (max-width: 420px) { .standard-fields { grid-template-columns: minmax(0, 1fr); } }
</style>
