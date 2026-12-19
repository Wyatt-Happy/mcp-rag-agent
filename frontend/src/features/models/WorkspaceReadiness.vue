<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { onBeforeUnmount, ref, watch } from 'vue'

const props = defineProps<{ ownerId?: number }>()
const emit = defineEmits<{ 'identity-expired': [] }>()
type Check = { code: string; configured: boolean; message: string }
const checks = ref<Check[]>([]), error = ref(''), pending = ref(false)
let generation = 0, alive = true, transport: AbortController | null = null

async function refresh() {
  const epoch = ++generation
  transport?.abort(); transport = null; checks.value = []; error.value = ''
  if (!props.ownerId || !alive) { pending.value = false; return }
  const request = new AbortController(); transport = request; pending.value = true
  const timer = window.setTimeout(() => request.abort(), 10_000)
  try {
    const response = await fetch('/api/management/readiness/', { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
    if (!alive || epoch !== generation) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (!response.ok) throw new Error()
    const data: unknown = await response.json()
    if (!alive || epoch !== generation) return
    if (!data || typeof data !== 'object' || !('checks' in data) || !Array.isArray(data.checks) || data.checks.length > 16
      || !data.checks.every((row: unknown) => row && typeof row === 'object' && 'code' in row && typeof row.code === 'string'
        && 'configured' in row && typeof row.configured === 'boolean' && 'message' in row && typeof row.message === 'string')) throw new Error()
    checks.value = data.checks as Check[]
  } catch {
    if (alive && epoch === generation) error.value = '无法确认部署条件，请稍后刷新或联系部署者。'
  } finally {
    window.clearTimeout(timer)
    if (alive && epoch === generation) { pending.value = false; transport = null }
  }
}
watch(() => props.ownerId, refresh, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; generation++; transport?.abort(); transport = null; checks.value = [] })
</script>

<template>
  <section class="workspace-readiness" aria-label="部署检查">
    <div class="readiness-heading"><h3>部署检查</h3><button type="button" class="readiness-refresh" :disabled="pending" @click="refresh">刷新检查</button></div>
    <p class="muted">配置检查不代表实际文件问答已验收。</p>
    <LoadingPulse v-if="pending" compact label="正在检查部署条件…" /><p v-if="error" role="alert">{{ error }}</p>
    <ul><li v-for="check in checks" :key="check.code"><span :class="{ 'is-ready': check.configured }">{{ check.configured ? '已配置' : '待处理' }}</span> {{ check.message }}</li></ul>
  </section>
</template>

<style scoped>
.workspace-readiness { margin-top: 24px; border-top: 1px solid var(--mra-border); padding-top: 16px; }
.readiness-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.readiness-refresh { min-height: 30px; padding: 4px 10px; font-size: 12px; }
.workspace-readiness li { margin-block: 8px; line-height: 1.6; }
.workspace-readiness li span.is-ready { background: color-mix(in srgb, var(--green) 12%, var(--surface)); color: var(--green); }
</style>
