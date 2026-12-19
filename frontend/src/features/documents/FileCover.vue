<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { coverBlobLease, requestCover } from './coverRequests'

const props = defineProps<{ ownerId: number; versionId?: number; sourceSha256?: string; name: string }>()
const emit = defineEmits<{ identityExpired: [] }>()
const target = ref<HTMLElement | null>(null), url = ref('')
const format = computed(() => /\.([a-z0-9]{1,8})$/i.exec(props.name)?.[1].toUpperCase() || '文件')
let observer: IntersectionObserver | null = null, visible = false, alive = true, generation = 0
let transport: AbortController | null = null, lease: ReturnType<typeof coverBlobLease> | null = null
function clear() { generation++; transport?.abort(); transport = null; lease?.release(); lease = null; url.value = '' }
async function load() {
  clear()
  if (!alive || !visible || !/\.pdf$/i.test(props.name) || !props.versionId || !props.sourceSha256) return
  const epoch = generation, owner = props.ownerId, version = props.versionId, source = props.sourceSha256
  const controller = new AbortController(); transport = controller
  const current = () => alive && visible && generation === epoch && props.ownerId === owner && props.versionId === version && props.sourceSha256 === source
  const timer = window.setTimeout(() => controller.abort(), 20_000)
  try {
    const blob = await requestCover(async () => {
      const params = new URLSearchParams({ representation: 'cover', expected_source_sha256: source })
      const response = await fetch(`/api/documents/versions/${version}/preview/?${params}`, {
        credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
      })
      if (!current()) throw new Error()
      if (response.status === 401) { emit('identityExpired'); throw new Error() }
      if (!response.ok || response.headers.get('Content-Type')?.split(';')[0] !== 'image/png'
        || response.headers.get('X-MCP-Preview-Version') !== String(version)
        || response.headers.get('X-MCP-Preview-Source') !== source || response.headers.get('X-MCP-Preview-Page') !== '1'
        || !/^[a-f0-9]{64}$/.test(response.headers.get('X-MCP-Preview-Snapshot') || '')
        || Number(response.headers.get('Content-Length') || 0) > 1024 * 1024) throw new Error()
      const result = await response.blob()
      if (result.size > 1024 * 1024) throw new Error()
      return result
    }, controller.signal)
    if (!current()) return
    lease = coverBlobLease(blob); url.value = lease.url
  } catch { if (current()) { lease?.release(); lease = null; url.value = '' } }
  finally { window.clearTimeout(timer); if (current()) transport = null }
}
onMounted(() => {
  if (typeof IntersectionObserver !== 'function') { visible = true; void load(); return }
  observer = new IntersectionObserver(entries => {
    visible = entries.some(entry => entry.isIntersecting)
    if (visible) void load(); else clear()
  }, { rootMargin: '0px', threshold: 0.01 })
  if (target.value) observer.observe(target.value)
})
watch(() => [props.ownerId, props.versionId, props.sourceSha256, props.name], () => { clear(); if (visible) void load() })
onBeforeUnmount(() => { alive = false; visible = false; observer?.disconnect(); observer = null; clear() })
</script>

<template>
  <div ref="target" class="file-cover" :aria-label="url ? '固定版本物理第一页封面' : '文件格式占位，非原文封面'">
    <img v-if="url" :src="url" alt="固定版本物理第一页" @error="clear">
    <template v-else><span>{{ format }}</span><small>文件类型</small></template>
  </div>
</template>

<style scoped>
.file-cover { height: 160px; display: grid; place-content: center; gap: 8px; text-align: center; background: var(--mra-surface-raised); color: var(--mra-accent); overflow: hidden; }
.file-cover img { width: 100%; height: 160px; object-fit: contain; display: block; }
.file-cover span { font-size: 24px; font-weight: 600; }.file-cover small { color: var(--mra-muted); }
</style>
