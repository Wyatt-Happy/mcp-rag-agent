<script setup lang="ts">
import { ref, watch } from 'vue'
import { ElButton, ElIcon, ElInput, ElOption, ElSelect, ElTag, ElTooltip } from 'element-plus'
import { ArrowLeft, ArrowRight, Document, Download, Refresh, Search, View } from '@element-plus/icons-vue'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/icon/style/css'
import 'element-plus/es/components/input/style/css'
import 'element-plus/es/components/select/style/css'
import 'element-plus/es/components/tag/style/css'
import 'element-plus/es/components/tooltip/style/css'
import DocumentDetailsDrawer from './DocumentDetailsDrawer.vue'
import FileNameLabel from './FileNameLabel.vue'

type FileVersion = {
  id: number; version: number; status: string; size: number
  download_allowed: boolean; export_allowed: boolean
}
type FileRecord = {
  id: number; name: string; knowledge_base_id: number
  standard_number: string; equipment_tag: string; discipline: string; versions: FileVersion[]
}
const props = defineProps<{
  records: FileRecord[]; loading: boolean; exporting: boolean; error: string; query: string; status: string
  offset: number; hasNext: boolean; hasLibrary: boolean; libraryId: string
  getCsrf: () => Promise<Record<string, string>>
}>()
const emit = defineEmits<{
  'update:query': [value: string]; 'update:status': [value: string]
  filter: []; refresh: []; page: [direction: number]; preview: [versionId: number, locator?: Record<string, unknown>]
  export: [versionIds: number[]]
}>()
const selectedVersion = ref<number | null>(null)
watch(() => props.libraryId, () => { selectedVersion.value = null })
const fileStatuses: Record<string, { label: string; type: 'success' | 'warning' | 'danger' | 'info' }> = {
  received: { label: '已接收', type: 'info' }, processing: { label: '处理中', type: 'info' },
  review: { label: '待审核', type: 'warning' }, searchable: { label: '可检索', type: 'success' },
  failed: { label: '失败', type: 'danger' }, withdrawn: { label: '已撤下', type: 'info' },
}
function fileSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
}
</script>

<template>
  <section class="files-workbench" aria-label="文件工作台" :aria-busy="loading">
    <form class="files-toolbar" @submit.prevent="emit('filter')">
      <ElInput :model-value="query" aria-label="文件名称" placeholder="文件名称" :maxlength="200"
        clearable :prefix-icon="Search" @update:model-value="emit('update:query', $event)" />
      <ElSelect :model-value="status" aria-label="版本状态" placeholder="全部版本状态"
        clearable @update:model-value="emit('update:status', $event || '')">
        <ElOption v-for="(item, key) in fileStatuses" :key="key" :label="item.label" :value="key" />
      </ElSelect>
      <ElButton native-type="submit" type="primary" :icon="Search" :disabled="!hasLibrary">筛选</ElButton>
      <ElButton type="success" :icon="Download" :loading="exporting" :disabled="exporting || !hasLibrary || !records.some(file => file.versions.some(version => version.export_allowed))"
        aria-label="导出当前页" @click="emit('export', records.flatMap(file => file.versions.filter(version => version.export_allowed).map(version => version.id)))">导出当前页</ElButton>
      <ElTooltip content="刷新文件列表" placement="top">
        <ElButton :icon="Refresh" aria-label="刷新文件列表" :disabled="!hasLibrary || loading"
          @click="emit('refresh')" />
      </ElTooltip>
    </form>
    <p v-if="error" class="files-error" role="alert">{{ error }}</p>
    <div class="files-meta"><span role="status">{{ loading ? '正在加载文件' : `本页 ${records.length} 个文件` }}</span>
      <span v-if="status">{{ fileStatuses[status]?.label }}</span>
    </div>
    <div class="files-table-scroll">
      <table class="files-table">
        <caption class="files-sr-only">当前知识库的可见文件与版本</caption>
        <thead><tr><th scope="col">文件</th><th scope="col">版本</th><th scope="col">大小</th><th scope="col">操作</th></tr></thead>
        <tbody>
          <template v-for="file in records" :key="file.id">
            <tr v-for="(version, index) in file.versions" :key="version.id">
              <td v-if="index === 0" :rowspan="file.versions.length" class="files-name-cell">
                <div class="files-name"><ElIcon aria-hidden="true"><Document /></ElIcon>
                  <button class="files-name-link" type="button" :aria-label="`文件详情 ${file.name}`"
                    @click="selectedVersion = version.id"><FileNameLabel :name="file.name" /></button></div>
                <div class="files-details"><span v-if="file.standard_number">{{ file.standard_number }}</span>
                  <span v-if="file.equipment_tag">{{ file.equipment_tag }}</span><span v-if="file.discipline">{{ file.discipline }}</span>
                </div>
              </td>
              <td><div class="files-version"><button class="files-version-link" type="button"
                :aria-label="`查看 ${file.name} v${version.version} 详情`" @click="selectedVersion = version.id">v{{ version.version }}</button>
                <ElTag size="small" :type="fileStatuses[version.status]?.type || 'info'" effect="plain">
                  {{ fileStatuses[version.status]?.label || version.status }}
                </ElTag></div>
              </td>
              <td class="files-size">{{ fileSize(version.size) }}</td>
              <td><div class="files-actions">
                <ElTooltip :content="`预览 v${version.version}`" placement="top">
                  <ElButton :icon="View" :aria-label="`预览 ${file.name} v${version.version}`" @click="emit('preview', version.id)" />
                </ElTooltip>
                <ElTooltip v-if="version.download_allowed" :content="`下载原文 v${version.version}`" placement="top">
                  <a class="files-download" :href="`/api/documents/versions/${version.id}/download/`" download
                    :aria-label="`下载原文 ${file.name} v${version.version}`"><ElIcon aria-hidden="true"><Download /></ElIcon></a>
                </ElTooltip>
              </div></td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <p v-if="!records.length && !loading && !error" class="files-empty">
      {{ hasLibrary ? '当前筛选范围没有可见文件' : '尚未选择知识库' }}
    </p>
    <nav class="files-pagination" aria-label="文件列表分页">
      <ElTooltip content="上一页" placement="top"><ElButton :icon="ArrowLeft" aria-label="上一页"
        :disabled="loading || offset === 0 || !hasLibrary" @click="emit('page', -1)" /></ElTooltip>
      <span>第 {{ offset / 50 + 1 }} 页</span>
      <ElTooltip content="下一页" placement="top"><ElButton :icon="ArrowRight" aria-label="下一页"
        :disabled="loading || !hasNext || offset >= 1000000 || !hasLibrary" @click="emit('page', 1)" /></ElTooltip>
    </nav>
    <DocumentDetailsDrawer v-if="selectedVersion !== null" :version-id="selectedVersion"
      :library-id="Number(libraryId)" :get-csrf="getCsrf" @close="selectedVersion = null" @changed="emit('refresh')" @preview="(id, locator) => emit('preview', id, locator)" />
  </section>
</template>

<style scoped>
.files-workbench { --mra-files-border: var(--mra-border); min-width: 0; }
.files-toolbar { display: grid; grid-template-columns: minmax(170px, 1fr) 180px auto auto 36px; gap: 10px; align-items: center; }
.files-toolbar :deep(.el-input__inner) { box-shadow: none; border: 0; padding: 0; background: transparent; }
.files-toolbar :deep(.el-select__input) { box-shadow: none; border: 0; padding: 0; }
.files-toolbar :deep(.el-input__wrapper), .files-toolbar :deep(.el-select__wrapper) { min-height: 36px; }
.files-workbench :deep(.el-button) { margin: 0; height: 36px; min-width: 36px; padding: 8px 10px; }
.files-workbench :deep(.el-button--primary) { --el-button-bg-color: var(--mra-accent); --el-button-border-color: var(--mra-accent); --el-button-hover-bg-color: var(--mra-accent-hover); --el-button-hover-border-color: var(--mra-accent); }
.files-meta { display: flex; gap: 14px; color: var(--mra-muted); font-size: 12px; margin: 20px 0 10px; min-height: 18px; }
.files-table-scroll { overflow-x: auto; background: var(--mra-surface); border-block: 1px solid var(--mra-files-border); }
.files-table { table-layout: fixed; min-width: 480px; }
.files-table th:first-child { width: 43%; }
.files-table th:nth-child(2) { width: 23%; }
.files-table th:nth-child(3) { width: 14%; }
.files-table th:nth-child(4) { width: 20%; }
.files-table th { letter-spacing: 0; }
.files-table td { vertical-align: middle; }
.files-name { display: flex; align-items: flex-start; gap: 8px; }
.files-name :deep(.el-icon) { flex: 0 0 18px; color: var(--mra-muted); margin-top: 2px; }
.files-name-link, .files-version-link { background: transparent; padding: 0; border: 0; color: var(--mra-accent); text-align: left; line-height: 1.5; }
.files-name-link { font-weight: 600; overflow-wrap: anywhere; }
.files-version-link { font-weight: 500; }
.files-details { display: flex; flex-wrap: wrap; gap: 5px 12px; font-size: 11px; color: var(--mra-muted); margin: 6px 0 0 26px; }
.files-version { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.files-size { font-size: 12px; font-variant-numeric: tabular-nums; }
.files-actions { display: flex; gap: 6px; }
.files-download { display: grid; place-items: center; height: 36px; width: 36px; color: var(--mra-accent); border: 1px solid var(--mra-files-border); border-radius: 4px; }
.files-pagination { display: flex; align-items: center; justify-content: flex-end; gap: 12px; padding-top: 16px; font-size: 13px; }
.files-pagination > span { min-width: 66px; text-align: center; }
.files-empty { margin: 0; padding: 40px 12px; text-align: center; color: var(--mra-muted); font-size: 13px; }
.files-error { color: var(--mra-danger); background: var(--mra-danger-bg); border-left: 3px solid var(--mra-danger); padding: 10px 12px; margin: 14px 0 0; font-size: 13px; }
.files-sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
@media (max-width: 650px) {
  .files-toolbar { grid-template-columns: minmax(0, 1fr) auto 36px; }
  .files-toolbar > :first-child { grid-column: 1 / -1; }
  .files-toolbar > :nth-child(4) { grid-column: 1 / 3; grid-row: 3; }
  .files-toolbar > :last-child { grid-column: 3; grid-row: 3; }
  .files-pagination { justify-content: center; }
}
</style>
