<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import { isConversationProject, isConversationProjectPage, isConversationScopeMetadata } from './projectScopes'
import type { ConversationProject, ConversationScopeMetadata } from './projectScopes'

const props = defineProps<{ ownerId: number; contextKey: number; conversationId: number; busy: boolean; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ moved: [id: number]; 'identity-expired': [] }>()
const visible = ref(false)
const dialog = ref<HTMLDialogElement | null>(null)
const search = ref('')
const projects = ref<ConversationProject[]>([])
const before = ref<number | null>(null)
const directoryPending = ref(false)
const directoryError = ref('')
const targetId = ref<number | null | undefined>(undefined)
const targetName = ref('')
const scope = ref<ConversationScopeMetadata | null>(null)
const target = ref<ConversationProject | null>(null)
const pending = ref(false)
const error = ref('')
let generation = 0
let directoryRequest = 0
let alive = true
const backdrop = dialogBackdrop(close)

function currentGuard() {
  const epoch = generation, owner = props.ownerId, context = props.contextKey, id = props.conversationId
  return () => alive && visible.value && !props.busy && generation === epoch
    && props.ownerId === owner && props.contextKey === context && props.conversationId === id
}
function close() {
  generation++; directoryRequest++
  dialog.value?.close(); visible.value = false
  search.value = ''; projects.value = []; before.value = null
  directoryPending.value = false; directoryError.value = ''; pending.value = false; error.value = ''
  targetId.value = undefined; targetName.value = ''; scope.value = null; target.value = null
}
async function open() {
  if (props.busy || !props.ownerId || !props.conversationId) return
  close(); visible.value = true
  const current = currentGuard()
  await nextTick()
  if (!current()) return
  dialog.value?.showModal()
  void loadProjects()
}
async function loadProjects(more = false) {
  if (!visible.value || props.busy || directoryPending.value || more && before.value === null) return
  const valid = currentGuard(), request = ++directoryRequest
  const current = () => valid() && request === directoryRequest
  const cursor = more ? before.value : null
  const query = new URLSearchParams()
  if (search.value.trim()) query.set('name', search.value.trim())
  if (cursor !== null) query.set('before', String(cursor))
  directoryPending.value = true; directoryError.value = ''
  try {
    const response = await fetch(`/api/conversation/projects/${query.toString() ? `?${query}` : ''}`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isConversationProjectPage(data) || data.results.some((row, index, rows) =>
      cursor !== null && row.id >= cursor || index > 0 && row.id >= rows[index - 1]!.id)) throw new Error()
    if (more && data.results.some(row => projects.value.some(existing => existing.id === row.id))) throw new Error()
    projects.value = more ? [...projects.value, ...data.results] : data.results
    before.value = data.next_before
  } catch { if (current()) directoryError.value = '项目加载失败，请重试' }
  finally { if (current()) directoryPending.value = false }
}
function choose(project: ConversationProject | null) {
  if (pending.value || props.busy) return
  targetId.value = project?.id ?? null; targetName.value = project?.name ?? '最近对话'
  scope.value = null; target.value = null; error.value = ''
  void readRevisions()
}
async function readRevisions() {
  if (pending.value || targetId.value === undefined || !visible.value || props.busy) return
  const current = currentGuard(), id = props.conversationId, selected = targetId.value
  pending.value = true; error.value = ''; scope.value = null; target.value = null
  try {
    const response = await fetch(`/api/conversation/history/${id}/scope/`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isConversationScopeMetadata(data, id)) throw new Error()
    let destination: ConversationProject | null = null
    if (selected !== null) {
      const result = await fetch(`/api/conversation/projects/${selected}/`, { credentials: 'same-origin', cache: 'no-store' })
      if (!current()) return
      if (result.status === 401) { emit('identity-expired'); return }
      if (result.status !== 200) throw new Error()
      const value: unknown = await result.json()
      if (!current()) return
      if (!isConversationProject(value) || value.id !== selected) throw new Error()
      destination = value
    }
    scope.value = data; target.value = destination
  } catch { if (current()) error.value = '范围读取失败，请重新读取后再提交' }
  finally { if (current()) pending.value = false }
}
async function submit() {
  if (pending.value || props.busy || !visible.value || !scope.value || targetId.value === undefined) return
  const source = scope.value, selected = targetId.value, destination = target.value
  if (selected !== null && (!destination || destination.id !== selected)) return
  const current = currentGuard(), id = props.conversationId
  pending.value = true; error.value = ''
  try {
    const headers = await props.getCsrf(current)
    if (!current()) return
    const body: Record<string, number | null> = { conversation_revision: source.conversation_revision, project_id: selected }
    if (source.project_id !== null) body.source_project_revision = source.project_revision
    if (destination) body.project_revision = destination.revision
    const response = await fetch(`/api/conversation/history/${id}/project/`, { method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const result: unknown = await response.json()
    if (!current()) return
    const value = result as Record<string, unknown> | null
    if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length !== 3
      || value.id !== id || value.conversation_project_id !== selected || !Number.isSafeInteger(value.revision)
      || value.revision !== source.conversation_revision + 1) throw new Error()
    close(); emit('moved', id)
  } catch {
    if (current()) { scope.value = null; target.value = null; error.value = '移动未确认，请重新读取范围后再提交' }
  } finally { if (current()) pending.value = false }
}
watch(search, () => {
  directoryRequest++; directoryPending.value = false; projects.value = []; before.value = null
  if (visible.value) void loadProjects()
}, { flush: 'sync' })
watch(() => [props.ownerId, props.contextKey, props.conversationId, props.busy], close, { flush: 'sync' })
onBeforeUnmount(() => { alive = false; close() })
</script>

<template>
  <button type="button" :disabled="busy" @click="open">移动对话</button>
  <dialog v-if="visible" ref="dialog" class="conversation-move-dialog" aria-labelledby="conversation-move-heading"
    @cancel.prevent="close" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
    <h2 id="conversation-move-heading">移动对话</h2>
    <input v-model="search" type="search" maxlength="160" aria-label="搜索目标项目" placeholder="搜索项目" />
    <button type="button" :disabled="pending" :aria-pressed="targetId === null" @click="choose(null)">移回最近对话</button>
    <p>移回最近对话将保留当前资料范围，不删除会话或消息。</p>
    <LoadingPulse v-if="directoryPending" compact label="正在加载项目…" />
    <p v-if="directoryError" role="alert">{{ directoryError }}</p>
    <p v-if="!directoryPending && !directoryError && !projects.length">暂无匹配项目</p>
    <ul><li v-for="project in projects" :key="project.id"><button type="button" :disabled="pending" :aria-pressed="targetId === project.id" :title="project.name" @click="choose(project)">{{ project.name }}{{ project.scope_status === 'unavailable' ? '（问答资料暂不可用）' : '' }}</button></li></ul>
    <button v-if="before !== null" type="button" :disabled="directoryPending" @click="loadProjects(true)">更多项目</button>
    <p v-if="targetId !== undefined">目标：{{ targetName }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <LoadingPulse v-if="pending" compact label="正在处理…" />
    <button type="button" :disabled="pending || targetId === undefined" @click="readRevisions">重新读取范围</button>
    <button type="button" :disabled="pending || !scope" @click="submit">确认移动</button>
  </dialog>
</template>

<style scoped>
.conversation-move-dialog { width: min(30rem, calc(100vw - 3rem)); max-height: 80vh; overflow: auto; border: 1px solid #ddd; border-radius: 1rem; padding: 1.5rem; }
.conversation-move-dialog input { box-sizing: border-box; width: 100%; }
.conversation-move-dialog ul { list-style: none; padding: 0; }
.conversation-move-dialog li button { max-width: 100%; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.conversation-move-dialog p { overflow-wrap: anywhere; }
</style>
