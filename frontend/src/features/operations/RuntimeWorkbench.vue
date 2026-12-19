<script setup lang="ts">
import { watch } from 'vue'
import { ElButton, ElTooltip } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { useRuntimeStatus } from './useRuntimeStatus'

const props = defineProps<{ libraryId: string }>()
const work = useRuntimeStatus()
const { snapshot, error, loading } = work
  const groups: Record<string, string> = { outbox: '事件投递', parsing: '解析任务', uploads: '文件接收', conversation: '问答运行', agents: '证据工作流与只读规划', index: '索引代次', model_budget: '模型预算' }
const states: Record<string, string> = { pending: '待投递', processing: '处理中', failed: '失败', completed: '已完成',
  queued: '排队', review: '待审核', done: '解析完成', cancelled: '已取消', uploading: '上传中', finished: '已接收', rejected: '已拒绝',
  running: '运行中', paused: '已暂停', building: '构建中', active: '已发布', superseded: '已替代' }
  const alerts: Record<string, string> = { expired_claims: '认领已超时', dead_letter: '达到重试上限', cleanup_pending: '待清理残留', cleanup_failed: '清理失败', expired_sessions: '待回收上传', expired_runs: '运行已超时', near_limit: '接近预算上限' }
const probes: Record<string, string> = { model: '模型', replication: '异地复制', backup: '独立备份', object_storage: '对象存储', certificate: '证书' }
const quotaMetrics: Record<string, string> = {
  original_bytes: '原文存储（字节）', ocr_pages: 'OCR 页数', model_tokens: '模型 token',
  qa_concurrency: '问答并发', external_cost: '外部费用（微单位）',
}
const quotaLevels: Record<string, string> = {
  normal: '正常', warning: '接近上限', high: '高水位', critical: '临界水位',
}
watch(() => props.libraryId, () => { work.setScope(props.libraryId); void work.refresh() }, { immediate: true })
</script>

<template>
  <section class="runtime-workbench" aria-label="受权运行状态">
    <header><h2>任务状态</h2><ElTooltip content="刷新运行状态"><ElButton :icon="Refresh" aria-label="刷新运行状态" :disabled="loading || !libraryId" @click="work.refresh" /></ElTooltip></header>
    <p v-if="error" role="alert" class="runtime-error">{{ error }}</p><p v-if="loading" role="status" aria-live="polite">正在读取任务状态</p>
    <template v-if="snapshot">
      <p class="runtime-observed">观测时间 {{ new Date(snapshot.observed_at).toLocaleString() }}</p>
      <section v-for="(name, key) in groups" :key="key" class="runtime-group">
        <h3>{{ name }}</h3>
        <dl><template v-for="(count, state) in snapshot.groups[key]?.counts" :key="state"><dt>{{ states[state] || state }}</dt><dd>{{ count }}</dd></template></dl>
        <p v-if="!Object.keys(snapshot.groups[key]?.counts || {}).length" class="runtime-empty">无可见任务</p>
        <ul class="runtime-alerts"><template v-for="(count, alert) in snapshot.groups[key]?.alerts" :key="alert"><li v-if="count">{{ alerts[alert] || alert }}：{{ count }}</li></template></ul>
        <table v-if="snapshot.groups[key]?.samples?.length"><caption class="runtime-sr-only">{{ name }}示例任务</caption><thead><tr><th scope="col">任务</th><th scope="col">状态</th><th scope="col">尝试</th><th scope="col">原因</th></tr></thead><tbody><tr v-for="sample in snapshot.groups[key].samples" :key="sample.id"><td>#{{ sample.id }}</td><td>{{ states[sample.status] || sample.status }}</td><td>{{ sample.attempts ?? '-' }}</td><td>{{ sample.error_code || '-' }}</td></tr></tbody></table>
      </section>
      <section v-if="snapshot.groups.quota?.samples?.length || snapshot.groups.quota?.alerts?.config_missing" class="runtime-group" aria-label="授权范围内的资源配额">
        <h3>资源配额</h3>
        <p>已用包含预留和已结算；额度按各自窗口计算。这里显示应用账本，不代表实际磁盘或 GPU 剩余资源。</p>
        <p v-if="snapshot.groups.quota.alerts.config_missing" role="status">当前知识库尚无可见配额配置，请由管理员核对。</p>
        <div class="quota-table">
          <table v-if="snapshot.groups.quota.samples.length">
            <caption class="runtime-sr-only">各预算窗口的资源使用明细</caption>
            <thead><tr><th scope="col">资源</th><th scope="col">窗口</th><th scope="col">已用</th><th scope="col">预留</th><th scope="col">已结算</th><th scope="col">上限</th><th scope="col">水位</th></tr></thead>
            <tbody><tr v-for="budget in snapshot.groups.quota.samples" :key="`${budget.metric}:${budget.window_key}`">
              <th scope="row">{{ quotaMetrics[budget.metric] || '其他资源' }}</th>
              <td>{{ budget.window_key === 'lifetime' ? '累计' : budget.window_key }}</td>
              <td>{{ budget.used }}</td><td>{{ budget.reserved }}</td><td>{{ budget.consumed }}</td><td>{{ budget.limit }}</td>
              <td>{{ quotaLevels[budget.threshold] || '待核对' }}</td>
            </tr></tbody>
          </table>
        </div>
      </section>
      <section class="runtime-probes"><h3>服务探针</h3><dl><template v-for="(name, key) in probes" :key="key"><dt>{{ name }}</dt><dd>{{ snapshot.probes[key] === 'unknown' ? '未验证' : snapshot.probes[key] }}</dd></template></dl></section>
    </template>
  </section>
</template>

<style scoped>
.runtime-workbench { min-width: 0; }
.runtime-workbench header { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.runtime-workbench h2 { font-size: 16px; }
.runtime-workbench h3 { font-size: 14px; margin: 0 0 12px; }
.runtime-group, .runtime-probes { padding: 20px 0; border-bottom: 1px solid var(--mra-border); }
.runtime-workbench dl { display: grid; grid-template-columns: minmax(100px, 200px) minmax(0, 1fr); gap: 10px; font-size: 13px; margin: 0; }
.runtime-workbench dd { margin: 0; }
.runtime-alerts { padding-left: 20px; color: var(--mra-warning); font-size: 13px; }
.runtime-observed, .runtime-empty { color: var(--mra-muted); font-size: 12px; margin-top: 16px; }
.runtime-error { color: var(--mra-danger); overflow-wrap: anywhere; }
.runtime-workbench table { table-layout: fixed; }
.runtime-workbench td { overflow-wrap: anywhere; }
.quota-table { max-width: 100%; overflow-x: auto; }
.quota-table table { min-width: 620px; }
.runtime-sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
</style>
