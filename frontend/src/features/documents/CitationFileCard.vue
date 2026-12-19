<script setup lang="ts">
import { computed } from 'vue'
import FileCover from './FileCover.vue'
import FileNameLabel from './FileNameLabel.vue'

const props = defineProps<{ ownerId: number; citation: {
  chunk_id?: number | string; version_id: number; document_name?: string; locator: Record<string, unknown>
} }>()
const name = computed(() => typeof props.citation.document_name === 'string' ? props.citation.document_name : '')
const binding = computed(() => {
  const value = props.citation.locator.preview_binding || props.citation.locator
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
})
const source = computed(() => typeof binding.value.source_sha256 === 'string' ? binding.value.source_sha256 : undefined)
const location = computed(() => {
  const locator = props.citation.locator
  if (Number.isSafeInteger(locator.page) && Number(locator.page) > 0) return `第 ${locator.page} 页`
  if (typeof locator.sheet === 'string') return locator.sheet.slice(0, 120)
  if (typeof locator.section === 'string') return locator.section.slice(0, 120)
  return '固定版本原文'
})
</script>

<template>
  <span class="citation-file-card">
    <FileCover :owner-id="ownerId" :version-id="citation.version_id" :source-sha256="source" :name="name" />
    <span class="citation-file-label"><FileNameLabel v-if="name" :name="name" /><span v-else>证据 {{ citation.chunk_id }}</span><small>{{ location }} · 查看依据</small></span>
  </span>
</template>

<style scoped>
.citation-file-card { display: flex; width: min(100%, 300px); align-items: center; gap: 10px; text-align: left; }
.citation-file-card :deep(.file-cover) { flex: 0 0 56px; height: 64px; width: 56px; border-radius: 5px; }
.citation-file-card :deep(.file-cover img) { height: 64px; }
.citation-file-card :deep(.file-cover small) { display: none; }
.citation-file-card :deep(.file-cover span) { font-size: 12px; }
.citation-file-label { display: grid; gap: 6px; min-width: 0; }.citation-file-label small { line-height: 1.4; }
</style>
