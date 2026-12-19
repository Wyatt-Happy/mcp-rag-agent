<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import { isConversationProject, isConversationProjectPage, isProjectConversationPage } from './projectScopes'
import type { ConversationProject, ConversationScopeDefinition, ProjectConversationRow } from './projectScopes'

const props = defineProps<{ ownerId: number; contextKey: number; currentConversationId: number | null; busy: boolean; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ select: [id: number]; 'identity-expired': []; changed: [id: number, project: ConversationProject | null] }>()
type Children = { expanded: boolean; rows: ProjectConversationRow[]; cursor: string | null; loaded: boolean; pending: boolean; error: string; request: number }
const projects = ref<ConversationProject[]>([])
const children = reactive<Record<number, Children>>({})
const before = ref<number | null>(null)
const pending = ref(false)
const loaded = ref(false)
const error = ref('')
let generation = 0
let alive = true
const action = ref<'rename' | 'delete' | null>(null)
const actionId = ref<number | null>(null)
const actionProject = ref<ConversationProject | null>(null)
const actionName = ref('')
const actionPending = ref(false)
const actionError = ref('')
const actionDialog = ref<HTMLDialogElement | null>(null)
let actionGeneration = 0
const actionBackdrop = dialogBackdrop(closeAction)

function sameScope(left: ConversationScopeDefinition, right: ConversationScopeDefinition) {
  if (left.version !== right.version || left.mode !== right.mode) return false
  if (left.mode === 'all') return true
  if (left.mode === 'group') return right.mode === 'group' && left.group_id === right.group_id
  return right.mode === 'files' && left.document_ids.length === right.document_ids.length
    && left.document_ids.every(id => right.document_ids.includes(id))
}

function closeAction() {
  actionGeneration += 1
  actionDialog.value?.close()
  action.value = null; actionId.value = null; actionProject.value = null
  actionName.value = ''; actionPending.value = false; actionError.value = ''
}
function actionCurrent(epoch: number, owner: number, context: number) {
  return alive && action.value !== null && actionGeneration === epoch && props.ownerId === owner && props.contextKey === context
}
async function readAction(preserveName = true) {
  if (actionPending.value || actionId.value === null) return
  const epoch = ++actionGeneration, owner = props.ownerId, context = props.contextKey, id = actionId.value
  const current = () => actionCurrent(epoch, owner, context)
  actionPending.value = true; actionError.value = ''; actionProject.value = null
  try {
    const response = await fetch(`/api/conversation/projects/${id}/`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isConversationProject(data) || data.id !== id) throw new Error()
    actionProject.value = data
    if (!preserveName) actionName.value = data.name
  } catch { if (current()) actionError.value = '项目读取失败，请重新读取后操作' }
  finally { if (current()) actionPending.value = false }
}
async function openAction(project: ConversationProject, kind: 'rename' | 'delete') {
  if (!props.ownerId || !projects.value.some(row => row.id === project.id)) return
  closeAction(); action.value = kind; actionId.value = project.id; actionName.value = project.name
  const epoch = actionGeneration
  await nextTick()
  if (!alive || epoch !== actionGeneration || !action.value) return
  actionDialog.value?.showModal()
  void readAction(false)
}
async function submitAction() {
  const project = actionProject.value, kind = action.value, requestedName = actionName.value.trim()
  if (actionPending.value || !project || !kind) return
  if (kind === 'rename' && (!requestedName || requestedName.length > 160)) {
    actionError.value = '项目名称须为1至160个字符'; return
  }
  const epoch = actionGeneration, owner = props.ownerId, context = props.contextKey
  const current = () => actionCurrent(epoch, owner, context)
  actionPending.value = true; actionError.value = ''
  try {
    const headers = await props.getCsrf(current)
    if (!current()) return
    const response = await fetch(`/api/conversation/projects/${project.id}/`, {
      method: kind === 'rename' ? 'PATCH' : 'DELETE', credentials: 'same-origin', cache: 'no-store', headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify(kind === 'rename' ? { revision: project.revision, name: requestedName } : { revision: project.revision }),
    })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    let updated: ConversationProject | null = null
    if (kind === 'rename') {
      if (!isConversationProject(data) || data.id !== project.id || data.name !== requestedName
        || data.revision !== project.revision + 1
        || !sameScope(data.scope_definition, project.scope_definition)) throw new Error()
      updated = data
    } else {
      const result = data as Record<string, unknown> | null
      if (!result || typeof result !== 'object' || Array.isArray(result)
        || Object.keys(result).length !== 3 || result.id !== project.id
        || result.deleted !== true || result.conversations_retained !== true) throw new Error()
    }
    closeAction()
    emit('changed', project.id, updated)
  } catch {
    if (current()) { actionProject.value = null; actionError.value = '操作未确认，请重新读取项目后再提交' }
  } finally { if (current()) actionPending.value = false }
}

function invalidate() {
  generation += 1
  projects.value = []; before.value = null; pending.value = false; loaded.value = false; error.value = ''
  for (const id of Object.keys(children)) delete children[Number(id)]
}
async function loadProjects(more = false) {
  if (pending.value || !props.ownerId || more && before.value === null) return
  const epoch = generation, owner = props.ownerId, context = props.contextKey
  const current = () => alive && generation === epoch && props.ownerId === owner && props.contextKey === context
  const cursor = more ? before.value : null
  pending.value = true; error.value = ''
  const query = new URLSearchParams()
  if (cursor !== null) query.set('before', String(cursor))
  try {
    const response = await fetch(`/api/conversation/projects/${query.toString() ? `?${query}` : ''}`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isConversationProjectPage(data) || data.results.some((row, index, rows) =>
      cursor !== null && row.id >= cursor || index > 0 && row.id >= rows[index - 1]!.id)) throw new Error()
    const ids = new Set(projects.value.map(row => row.id))
    if (more && data.results.some(row => ids.has(row.id))) throw new Error()
    projects.value = more ? [...projects.value, ...data.results] : data.results
    before.value = data.next_before; loaded.value = true
  } catch { if (current()) error.value = '项目加载失败' }
  finally { if (current()) pending.value = false }
}
function refresh() { invalidate(); void loadProjects() }
async function loadChildren(id: number, more = false) {
  const state = children[id]
  if (!state?.expanded || state.pending || more && state.cursor === null) return
  const epoch = generation, request = ++state.request, owner = props.ownerId, context = props.contextKey
  const current = () => alive && generation === epoch && props.ownerId === owner && props.contextKey === context
    && children[id] === state && state.expanded && state.request === request
  const cursor = more ? state.cursor : null
  state.pending = true; state.error = ''
  try {
    const response = await fetch(`/api/conversation/projects/${id}/conversations/${cursor === null ? '' : `?cursor=${encodeURIComponent(cursor)}`}`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!isProjectConversationPage(data) || cursor !== null && data.next_cursor === cursor) throw new Error()
    const rows = more ? state.rows : [], ids = new Set(rows.map(row => row.id))
    state.rows = [...rows, ...data.results.filter(row => { if (ids.has(row.id)) return false; ids.add(row.id); return true })]
    state.cursor = data.next_cursor; state.loaded = true
  } catch { if (current()) state.error = '项目对话加载失败' }
  finally { if (current()) state.pending = false }
}
function toggleProject(id: number) {
  if (!projects.value.some(project => project.id === id)) return
  const state = children[id] ?? (children[id] = { expanded: false, rows: [], cursor: null, loaded: false, pending: false, error: '', request: 0 })
  state.expanded = !state.expanded
  if (!state.expanded) { state.request += 1; state.pending = false; return }
  if (!state.loaded) void loadChildren(id)
}
function openConversation(id: number) {
  if (!props.busy && Object.values(children).some(state => state.expanded && state.rows.some(row => row.id === id))) emit('select', id)
}
watch(() => [props.ownerId, props.contextKey], () => { closeAction(); refresh() }, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; closeAction(); invalidate() })
</script>

<template>
  <section v-if="error || projects.length" class="project-sidebar" aria-label="个人项目">
    <div class="project-sidebar-heading"><h2>项目</h2></div>
    <LoadingPulse v-if="pending" compact label="正在加载项目…" />
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="loaded && !pending && !error && !projects.length">暂无项目</p>
    <ul>
      <li v-for="project in projects" :key="project.id">
        <button type="button" class="project-toggle" :title="project.name" :aria-expanded="children[project.id]?.expanded || false" @click="toggleProject(project.id)"><span aria-hidden="true">{{ children[project.id]?.expanded ? '▾' : '▸' }}</span><span class="project-label">{{ project.name }}</span></button>
        <div class="project-actions"><button type="button" @click="openAction(project, 'rename')">重命名项目</button><button type="button" @click="openAction(project, 'delete')">删除项目</button></div>
        <div v-if="children[project.id]?.expanded" class="project-children">
          <LoadingPulse v-if="children[project.id]!.pending" compact label="正在加载项目对话…" />
          <p v-if="children[project.id]!.error" role="alert">{{ children[project.id]!.error }}</p>
          <p v-if="children[project.id]!.loaded && !children[project.id]!.rows.length && !children[project.id]!.error">暂无对话</p>
          <ul><li v-for="row in children[project.id]!.rows" :key="row.id"><button type="button" class="project-conversation" :title="row.title" :aria-current="currentConversationId === row.id ? 'page' : undefined" :disabled="busy" @click="openConversation(row.id)">{{ row.title }}</button></li></ul>
          <button v-if="children[project.id]!.cursor" type="button" :disabled="children[project.id]!.pending" @click="loadChildren(project.id, true)">更多项目对话</button>
        </div>
      </li>
    </ul>
    <button v-if="before !== null" type="button" :disabled="pending" @click="loadProjects(true)">更多项目</button>
  </section>
  <dialog v-if="action" ref="actionDialog" class="project-action-dialog" aria-labelledby="project-action-heading"
    @cancel.prevent="closeAction" @pointerdown="actionBackdrop.pointerdown" @pointercancel="actionBackdrop.pointercancel" @click="actionBackdrop.click">
    <h2 id="project-action-heading">{{ action === 'rename' ? '重命名项目' : '删除项目' }}</h2>
    <form @submit.prevent="submitAction">
      <label v-if="action === 'rename'">项目名称<input v-model="actionName" maxlength="160" :disabled="actionPending" /></label>
      <p v-else>确认删除“{{ actionName }}”项目？会话将保留并回到最近对话，原有资料范围保持不变。</p>
      <LoadingPulse v-if="actionPending" compact label="正在处理…" />
      <p v-if="actionError" role="alert">{{ actionError }}</p>
      <button v-if="!actionProject" type="button" :disabled="actionPending" @click="readAction()">重新读取项目</button>
      <button type="submit" :disabled="actionPending || !actionProject">{{ action === 'rename' ? '保存名称' : '确认删除项目' }}</button>
    </form>
  </dialog>
</template>

<style scoped>
.project-sidebar { flex: 0 1 auto; min-height: 0; max-height: 40vh; overflow: auto; padding: 0; }
.project-sidebar-heading { display: flex; align-items: center; justify-content: space-between; gap: .5rem; }
.project-sidebar h2 { margin: 0 0 10px; padding: 0 13px; color: var(--muted); font-size: 11px; font-weight: 400; letter-spacing: 1px; }
.project-sidebar ul { list-style: none; padding: 0; margin: .25rem 0; }
.project-toggle, .project-conversation { display: flex; width: 100%; min-width: 0; text-align: left; gap: .4rem; }
.project-label, .project-conversation { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.project-children { padding-left: .75rem; }
.project-conversation[aria-current="page"] { background: var(--el-color-primary-light-9, #f5f1e7); }
.project-sidebar p { margin: 0; padding: 0 13px; color: var(--muted); font-size: 12px; }
.project-actions { display: flex; gap: .35rem; flex-wrap: wrap; }
.project-actions button { font-size: .75rem; }
.project-action-dialog { width: min(28rem, calc(100vw - 3rem)); border: 1px solid #ddd; border-radius: 1rem; padding: 1.5rem; }
.project-action-dialog input { box-sizing: border-box; width: 100%; }
.project-action-dialog p { overflow-wrap: anywhere; }
</style>
