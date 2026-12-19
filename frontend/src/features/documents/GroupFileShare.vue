<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { useAutoSearch } from '../../autoSearch'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import FileNameLabel from './FileNameLabel.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { isWorkspaceGroupCandidate } from '../conversation/projectScopes'
import { isGroupPage } from './groupWorkspaceTypes'
type Candidate = { version_id: number; document_id: number; name: string }
const props = defineProps<{ ownerId: number; groupId: number; isSystem: boolean; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ shared: []; upload: [event: Event]; 'identity-expired': [] }>()
const expanded = ref(false), query = ref(''), candidates = ref<Candidate[]>([]), selected = ref<Candidate[]>([])
const offset = ref(0), hasNext = ref(false), loading = ref(false), error = ref(''), pending = ref(false), confirmedSystem = ref(false), done = ref(0)
let generation = 0, request = 0, alive = true, appliedQuery = ''
function exact(value: unknown, keys: string[]): value is Record<string, unknown> { return !!value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === keys.length && keys.every(key => Object.prototype.hasOwnProperty.call(value, key)) }
function positive(value: unknown): value is number { return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 }
function isCandidate(value: unknown): value is Candidate { return exact(value, ['version_id', 'document_id', 'name']) && positive(value.version_id) && positive(value.document_id) && typeof value.name === 'string' }
function guard() { const epoch = generation, owner = props.ownerId, group = props.groupId; return () => alive && expanded.value && epoch === generation && owner === props.ownerId && group === props.groupId }
function reset() { generation++; request++; expanded.value = false; selected.value = []; candidates.value = []; loading.value = false; pending.value = false; error.value = ''; confirmedSystem.value = false; query.value = ''; offset.value = 0; hasNext.value = false; done.value = 0 }
function open() { reset(); expanded.value = true; search() }
function search() { appliedQuery = query.value.trim(); request++; loading.value = false; candidates.value = []; offset.value = 0; hasNext.value = false; void loadCandidates() }
async function loadCandidates(more = false) {
  if (!expanded.value || loading.value || more && !hasNext.value) return
  const valid = guard(), serial = ++request, requestedOffset = more ? offset.value + 30 : 0
  const current = () => valid() && serial === request
  loading.value = true; error.value = ''
  try {
    const parameters = new URLSearchParams({ q: appliedQuery, limit: '30', offset: String(requestedOffset) })
    const response = await fetch(`/api/groups/${props.groupId}/share-candidates/?${parameters}`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const value: unknown = await response.json()
    if (!current()) return
    if (!isGroupPage(value, 30, requestedOffset, isCandidate)) throw new Error()
    const rows = more ? [...candidates.value, ...value.results] : value.results
    if (rows.some((row, index) => index > 0 && row.version_id <= rows[index - 1]!.version_id)) throw new Error()
    candidates.value = rows; offset.value = requestedOffset; hasNext.value = value.has_next
  } catch { if (current()) error.value = '可共享文件加载失败，请重试' }
  finally { if (current()) loading.value = false }
}
function isChosen(file: Candidate) { return selected.value.some(row => row.version_id === file.version_id) }
function choose(file: Candidate) {
  if (pending.value) return
  selected.value = isChosen(file) ? selected.value.filter(row => row.version_id !== file.version_id) : [...selected.value, file]
}
async function readRevision(current: () => boolean) {
  const response = await fetch(`/api/groups/${props.groupId}/`, { credentials: 'same-origin', cache: 'no-store' })
  if (!current()) return null
  if (response.status === 401) { emit('identity-expired'); return null }
  if (response.status !== 200) throw new Error()
  const value: unknown = await response.json()
  if (!current()) return null
  if (!isWorkspaceGroupCandidate(value) || value.id !== props.groupId || value.is_system !== props.isSystem) throw new Error()
  return value.revision
}
// Shares the chosen files one by one; each share advances the group revision by one.
async function share() {
  if (pending.value || !selected.value.length || props.isSystem && !confirmedSystem.value) return
  const current = guard(), files = [...selected.value]
  pending.value = true; error.value = ''; done.value = 0
  try {
    let expected = await readRevision(current)
    if (expected === null) return
    const headers = await props.getCsrf(current)
    if (!current()) return
    for (const file of files) {
      const response = await fetch(`/api/groups/${props.groupId}/files/`, { method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ version_id: file.version_id, expected_revision: expected, reason: '用户确认将本人原始上传共享至本组' }) })
      if (!current()) return
      if (response.status === 401) { emit('identity-expired'); return }
      if (response.status !== 201) throw new Error()
      const value: unknown = await response.json()
      if (!current()) return
      if (!exact(value, ['group_id', 'group_revision', 'file']) || value.group_id !== props.groupId || !positive(value.group_revision) || value.group_revision !== expected + 1
        || !exact(value.file, ['id', 'document_id', 'version_id', 'name', 'revision']) || !positive(value.file.id) || !positive(value.file.revision)
        || value.file.document_id !== file.document_id || value.file.version_id !== file.version_id || typeof value.file.name !== 'string') throw new Error()
      expected = value.group_revision; done.value += 1
      selected.value = selected.value.filter(row => row.version_id !== file.version_id)
    }
    reset(); emit('shared')
  } catch { if (current()) error.value = done.value ? `已共享 ${done.value} 份，其余未确认，请重新选择后再提交` : '共享未确认，请稍后重新提交；已共享或版本冲突不会自动重试' }
  finally { if (current()) pending.value = false }
}
watch(() => [props.ownerId, props.groupId], reset, { flush: 'sync' })
onMounted(open)
onBeforeUnmount(() => { alive = false; reset() })
useAutoSearch(query, search)
</script>
<template>
  <section class="group-file-share" aria-label="上传并共享">
    <h4>我的文件</h4>
    <form class="ws-search share-search" @submit.prevent="search"><UiIcon name="search" /><input v-model="query" type="search" maxlength="200" aria-label="搜索我的文件" placeholder="搜索文件名" /></form>
    <LoadingPulse v-if="loading" compact label="正在读取可共享文件" /><p v-if="error" class="alert" role="alert">{{ error }}</p>
    <p v-if="!loading && !error && !candidates.length" class="muted share-empty">没有可共享的本人文件</p>
    <ul class="share-candidates"><li v-for="file in candidates" :key="file.version_id"><label class="share-candidate" :title="file.name"><input type="checkbox" :checked="isChosen(file)" :disabled="pending" @change="choose(file)" /><span class="ws-file-icon" aria-hidden="true"><UiIcon name="file" /></span><span class="share-candidate-name"><FileNameLabel :name="file.name || '未命名文件'" /></span></label></li></ul>
    <button v-if="hasNext" type="button" class="quiet share-more" :disabled="loading" @click="loadCandidates(true)">更多文件</button>
    <label v-if="isSystem" class="share-check"><input v-model="confirmedSystem" type="checkbox" :disabled="pending" />我确认共享到默认组后所有有效用户可见</label>
    <div class="share-actions"><button type="button" class="primary" :disabled="pending || !selected.length || (isSystem && !confirmedSystem)" @click="share">共享所选{{ selected.length ? `（${selected.length}）` : '' }}</button></div>
    <h4>上传新文件</h4>
    <button type="button" class="share-upload" :disabled="pending" @click="emit('upload', $event)"><UiIcon name="plus" />选择本地文件上传并共享</button>
    <p class="muted share-note">共享后成为组资产，上传者不能自行撤回或删除原件。</p>
  </section>
</template>
<style scoped>
.group-file-share { display: grid; gap: 12px; min-width: 0; margin: 12px 0; padding: 18px; border-radius: 12px; background: var(--surface2); }
.group-file-share h4 { margin: 4px 0 0; color: var(--muted); font-size: 12px; font-weight: 500; letter-spacing: 1px; }
.group-file-share p { margin: 0; line-height: 1.6; overflow-wrap: anywhere; }
.share-search { background: var(--surface); }
.share-empty { padding: 8px 0; text-align: center; }
.share-candidates { display: grid; gap: 2px; max-height: 300px; margin: 0; padding: 0; overflow-y: auto; list-style: none; }
.share-candidate { display: flex; align-items: center; gap: 10px; min-width: 0; padding: 7px 10px; border-radius: 8px; cursor: pointer; transition: background-color .2s var(--ease); }
.share-candidate:hover { background: var(--surface); }
.share-candidate:has(input:checked) { background: var(--primary-soft); color: var(--primary); }
.share-candidate .ws-file-icon { background: var(--surface); }
.share-candidate-name { flex: 1; min-width: 0; overflow-wrap: anywhere; font-size: 12.5px; }
.share-more { justify-self: start; }
.share-check { display: inline-flex; align-items: center; gap: 8px; color: var(--text); }
.share-actions { display: flex; justify-content: flex-end; }
.share-upload { display: flex; align-items: center; justify-content: center; gap: 8px; min-height: 64px; border: 1px dashed color-mix(in srgb, var(--primary) 30%, var(--border)); border-radius: 12px; background: var(--surface); color: var(--primary); }
.share-upload :deep(.ws-icon) { width: 15px; height: 15px; }
.share-note { color: var(--muted); font-size: 12px; }
</style>
