<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import { useDocumentStructure } from './useDocumentStructure'
import type { DocumentStructureSource } from './useDocumentStructure'

const props = defineProps<{ versionId: number; libraryId: number; artifactId: number;
  generation: number; sourceSha256: string; disabled?: boolean }>()
const emit = defineEmits<{ chunk: [reference: string]; unavailable: [source: DocumentStructureSource] }>()
const { data, loading, error, visible, unavailable, unavailableSource, trail, open, close, cancel,
  enterSection, enterParent, back, changePage, refresh } = useDocumentStructure()
const heading = ref<HTMLElement | null>(null)
watch(() => [props.versionId, props.libraryId, props.artifactId, props.generation, props.sourceSha256], close)
watch(unavailableSource, value => { if (value) emit('unavailable', value) })
watch(data, async value => {
  if (!value) return
  await nextTick()
  if (data.value === value) heading.value?.focus()
})
onBeforeUnmount(close)
function show() { void open(props.versionId, props.libraryId, props.artifactId, props.generation, props.sourceSha256) }
</script>

<template>
  <section class="document-structure" aria-label="文档结构导航">
    <div class="structure-toolbar">
      <h3 ref="heading" tabindex="-1">文档结构</h3>
      <ElButton v-if="!visible" :disabled="disabled" @click="show">查看结构目录</ElButton>
      <template v-else>
        <ElButton :disabled="disabled || loading" @click="refresh">重新加载结构</ElButton>
        <ElButton v-if="loading" @click="cancel">取消结构加载</ElButton>
        <ElButton v-else @click="close">收起结构目录</ElButton>
      </template>
    </div>
    <template v-if="visible">
      <p class="structure-note">仅使用当前解析记录的章节路径和父子关系；逐层加载，每页最多 20 节及 20 块。选择证据会定位同一次解析结果。</p>
      <LoadingPulse v-if="loading" label="正在加载本层结构" />
      <p v-if="error" class="structure-error" :role="unavailable ? 'alert' : 'status'">{{ error }}</p>
      <template v-if="data">
        <nav aria-label="当前结构范围" class="structure-toolbar">
          <ElButton :disabled="disabled || loading || !trail.length" @click="back">返回上一级</ElButton>
          <span>{{ data.path.length ? data.path.join(' / ') : '未归入章节的结构' }}<template v-if="data.parent_chunk_id"> / {{ data.parent_chunk_id }} 的子块</template></span>
        </nav>
        <p v-if="data.depth_limit_reached || trail.length >= 32" role="status">已到本次导航层级上限，请返回上一级；更深范围请通过证据检索核对。</p>
        <h4 v-if="!data.parent_chunk_id">本层章节</h4>
        <ul v-if="data.sections.length" class="structure-list">
          <li v-for="section in data.sections" :key="section.anchor_chunk_id">
            <ElButton :disabled="disabled || loading || trail.length >= 32" :aria-label="`展开章节 ${section.title}`" @click="enterSection(section)">{{ section.title }}</ElButton>
          </li>
        </ul>
        <p v-else-if="!data.parent_chunk_id" class="structure-note">本层没有已记录的下级章节。</p>
        <nav v-if="data.sections_offset || data.sections_has_next" aria-label="章节分页" class="structure-toolbar">
          <ElButton :disabled="disabled || loading || !data.sections_offset" @click="changePage('sections', -1)">上一页章节</ElButton>
          <span>第 {{ data.sections_offset / 20 + 1 }} 页</span>
          <ElButton :disabled="disabled || loading || !data.sections_has_next || data.sections_offset >= 1000000" @click="changePage('sections', 1)">下一页章节</ElButton>
        </nav>
        <h4>{{ data.parent_chunk_id ? '直接子块' : '本层直接证据' }}</h4>
        <ul v-if="data.chunks.length" class="structure-list">
          <li v-for="chunk in data.chunks" :key="chunk.chunk_id">
            <ElButton :disabled="disabled || loading" :aria-label="`查看证据 ${chunk.label} ${chunk.chunk_id}`" @click="emit('chunk', chunk.chunk_id)">{{ chunk.label }}</ElButton>
            <span class="structure-reference">{{ chunk.chunk_id }}</span>
            <ElButton v-if="chunk.has_children" :disabled="disabled || loading || trail.length >= 32" :aria-label="`展开 ${chunk.chunk_id} 的子块`" @click="enterParent(chunk)">展开子块</ElButton>
          </li>
        </ul>
        <p v-else class="structure-note">本层没有直接证据块；可继续展开已记录的章节，或核对解析覆盖范围。</p>
        <nav v-if="data.chunks_offset || data.chunks_has_next" aria-label="结构证据分页" class="structure-toolbar">
          <ElButton :disabled="disabled || loading || !data.chunks_offset" @click="changePage('chunks', -1)">上一页结构证据</ElButton>
          <span>第 {{ data.chunks_offset / 20 + 1 }} 页</span>
          <ElButton :disabled="disabled || loading || !data.chunks_has_next || data.chunks_offset >= 1000000" @click="changePage('chunks', 1)">下一页结构证据</ElButton>
        </nav>
      </template>
    </template>
  </section>
</template>

<style scoped>
.document-structure { padding: 14px 0; border-block: 1px solid var(--mra-border); min-width: 0; }
.document-structure h3 { margin: 0; font-size: 14px; }
.document-structure h4 { margin: 16px 0 10px; font-size: 13px; }
.document-structure h3:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 3px; }
.structure-toolbar, .structure-list li { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.structure-toolbar span, .structure-note, .structure-error { font-size: 12px; line-height: 1.7; overflow-wrap: anywhere; }
.structure-note { color: var(--mra-muted); }
.structure-error { color: var(--mra-danger); }
.structure-list { padding: 0; margin: 0; list-style: none; }
.structure-list li { padding: 6px 0; }
.structure-reference { color: var(--mra-muted); font-size: 11px; overflow-wrap: anywhere; }
.document-structure :deep(.el-button) { margin: 0; max-width: 100%; min-height: 36px; height: auto; white-space: normal; padding-block: 8px; }
.document-structure :deep(.el-button > span) { min-width: 0; overflow-wrap: anywhere; line-height: 1.5; }
</style>
