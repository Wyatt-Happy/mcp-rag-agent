<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { onBeforeUnmount, watch } from 'vue'
import { ElButton, ElTag } from 'element-plus'
import { useEntityMerges } from './useEntityMerges'
import FileNameLabel from '../documents/FileNameLabel.vue'

const props = defineProps<{ libraryId: string; getCsrf: () => Promise<Record<string, string>> }>()
const emit = defineEmits<{ preview: [versionId: number, locator: any]; changed: [] }>()
const work = useEntityMerges(props.getCsrf, () => emit('changed'))
const { rows, selected, error, status, loading, pending, offset, hasNext } = work
const labels: Record<string, string> = { unmerged: '未合并', confirmed: '已合并', revoked: '已撤销' }
watch(() => props.libraryId, value => { work.setScope(value); void work.refresh() }, { immediate: true })
onBeforeUnmount(() => work.setScope(''))
</script>

<template>
  <section class="merge-workbench" aria-label="实体合并与撤销">
    <header><h2>实体合并与撤销</h2><ElButton :disabled="loading || pending || !libraryId" @click="work.refresh">刷新合并证据</ElButton></header>
    <p>仅列出当前知识库内已确认的“同一实体”证据。请先核对原文，再决定是否将左侧实体指向右侧实体。</p>
    <p v-if="error" role="alert" class="merge-error">{{ error }}</p>
    <p v-if="status" role="status">{{ status }}</p><LoadingPulse v-if="loading" label="正在加载合并证据" />
    <article v-for="row in rows" :key="row.id" class="merge-row">
      <header><strong>{{ row.source.name }} · #{{ row.source.id }} → {{ row.target.name }} · #{{ row.target.id }}</strong><ElTag>{{ labels[row.merge_status] }}</ElTag></header>
      <p>{{ row.source.type }} → {{ row.target.type }}</p>
      <p><FileNameLabel :name="row.evidence.document_name" /> · 版本 {{ row.evidence.version }} · {{ row.evidence.locator }}</p>
      <div class="merge-actions">
        <ElButton :disabled="pending" :aria-label="`查看合并证据 ${row.id}`" @click="emit('preview', row.evidence.version_id, row.evidence.locator)">核对原文</ElButton>
        <ElButton v-if="row.can_merge" :disabled="pending" :aria-label="`合并实体证据 ${row.id}`" @click="work.prepare(row, 'merge')">合并实体</ElButton>
        <ElButton v-if="row.can_revoke" :disabled="pending" :aria-label="`撤销合并 ${row.merge_id}`" @click="work.prepare(row, 'revoke')">撤销合并</ElButton>
        <span v-if="!row.can_merge && !row.can_revoke">仅可查看；操作需要审核权限及有效的实体状态。</span>
      </div>
    </article>
    <section v-if="selected" class="merge-confirmation" aria-label="确认实体操作">
      <h3>{{ selected.action === 'merge' ? '确认合并实体' : '确认撤销合并' }}</h3>
      <p>{{ selected.row.source.name }} · #{{ selected.row.source.id }} → {{ selected.row.target.name }} · #{{ selected.row.target.id }}</p>
      <p><FileNameLabel :name="selected.row.evidence.document_name" /> · 版本 {{ selected.row.evidence.version }} · {{ selected.row.evidence.locator }}</p>
      <p>{{ selected.action === 'merge' ? '此操作建立实体重定向，保留历史 ID 和证据。相似名称本身不能证明是同一实体。' : '此操作解除本次实体重定向，保留证据及历史操作记录。' }}</p>
      <div class="merge-actions"><ElButton type="primary" :disabled="pending" @click="work.confirm">{{ pending ? '正在提交' : '确认执行' }}</ElButton><ElButton :disabled="pending" @click="selected = null">取消</ElButton></div>
    </section>
    <p v-if="!rows.length && !loading && !error">暂无可见的同一实体证据，请先提交并审核关系候选。</p>
    <nav class="merge-actions" aria-label="合并证据分页"><ElButton :disabled="loading || pending || offset === 0" @click="work.page(-1)">上一页合并证据</ElButton><span>第 {{ offset / 20 + 1 }} 页</span><ElButton :disabled="loading || pending || !hasNext" @click="work.page(1)">下一页合并证据</ElButton></nav>
  </section>
</template>

<style scoped>
.merge-workbench { margin-top: 24px; min-width: 0; }
.merge-workbench header, .merge-actions { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
.merge-workbench h2 { font-size: 16px; margin: 0; }
.merge-workbench p, .merge-workbench strong { overflow-wrap: anywhere; }
.merge-workbench p, .merge-actions span { font-size: 13px; }
.merge-row { padding: 16px 0; border-bottom: 1px solid var(--mra-border); }
.merge-confirmation { margin: 16px 0; padding: 16px; border: 1px solid var(--mra-accent); border-radius: 8px; }
.merge-error { color: var(--mra-danger); }
.merge-workbench nav { margin-top: 16px; }
.merge-workbench :deep(.el-button) { margin: 0; min-height: 36px; }
</style>
