<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Check, Close, Folder, Plus, Search } from '@element-plus/icons-vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import FileNameLabel from '../documents/FileNameLabel.vue'
import {
  isConversationProject, isConversationProjectPage, isQaFileCandidatePage, isWorkspaceGroupCandidatePage,
  type ConversationProject, type ConversationScopeDefinition, type QaFileCandidate, type WorkspaceGroupCandidate,
} from './projectScopes'

const props = defineProps<{
  ownerId: number
  contextKey: number | string
  selectedProject: ConversationProject | null
  disabled?: boolean
  getCsrf: () => Promise<Record<string, string>>
}>()
const emit = defineEmits<{ select: [project: ConversationProject | null]; identityExpired: [] }>()

const root = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const searchInput = ref<HTMLInputElement | null>(null)
const popupOpen = ref(false)
const search = ref('')
const projects = ref<ConversationProject[]>([])
const nextBefore = ref<number | null>(null)
const loading = ref(false)
const error = ref('')
const createVisible = ref(false)
const dialog = ref<HTMLDialogElement | null>(null)
const nameInput = ref<HTMLInputElement | null>(null)
const createName = ref('')
const createPending = ref(false)
const createError = ref('')
const sourceMode = ref<ConversationScopeDefinition['mode']>('all')
const sourceSearch = ref('')
const fileCandidates = ref<QaFileCandidate[]>([])
const groupCandidates = ref<WorkspaceGroupCandidate[]>([])
const selectedFiles = ref<QaFileCandidate[]>([])
const selectedGroup = ref<WorkspaceGroupCandidate | null>(null)
const sourceLoading = ref(false)
const sourceError = ref('')
const sourceNextOffset = ref<number | null>(null)
let directoryGeneration = 0
let createGeneration = 0
let sourceGeneration = 0
let directoryRequest: AbortController | null = null
let createRequest: AbortController | null = null
let sourceRequest: AbortController | null = null
let alive = true

function allowed() {
  return alive && !props.disabled && Number.isSafeInteger(props.ownerId) && props.ownerId > 0
}

function closePopup(restore = false) {
  popupOpen.value = false; directoryGeneration++; directoryRequest?.abort(); directoryRequest = null
  loading.value = false
  if (restore) trigger.value?.focus()
}

function closeCreate(restore = true) {
  createGeneration++; createRequest?.abort(); createRequest = null
  resetSources()
  sourceMode.value = 'all'; selectedFiles.value = []; selectedGroup.value = null
  createVisible.value = false; createName.value = ''; createError.value = ''; createPending.value = false
  if (dialog.value?.open) dialog.value.close()
  if (restore) void nextTick(() => { if (allowed()) trigger.value?.focus() })
}

function close() { closePopup(); closeCreate(false) }
const backdrop = dialogBackdrop(() => closeCreate())

function nativeClose(event: Event) {
  const element = dialog.value
  if (element && event.currentTarget === element && !element.open) closeCreate(false)
}

async function loadProjects(before: number | null = null) {
  if (!allowed() || !popupOpen.value || (before !== null && loading.value)) return
  directoryRequest?.abort()
  const request = new AbortController(), generation = ++directoryGeneration
  const owner = props.ownerId, context = props.contextKey
  const current = () => allowed() && popupOpen.value && generation === directoryGeneration
    && owner === props.ownerId && context === props.contextKey
  directoryRequest = request; loading.value = true; error.value = ''
  if (before === null) { projects.value = []; nextBefore.value = null }
  const query = new URLSearchParams({ name: search.value })
  if (before !== null) query.set('before', String(before))
  try {
    const response = await fetch(`/api/conversation/projects/?${query.toString()}`, {
      credentials: 'same-origin', cache: 'no-store', signal: request.signal,
    })
    if (!current()) return
    if (response.status === 401) { close(); emit('identityExpired'); return }
    if (response.status !== 200) throw new Error('Project directory unavailable')
    const payload: unknown = await response.json()
    if (!current()) return
    if (!isConversationProjectPage(payload) || (before !== null && payload.results.some(project => project.id >= before))) {
      throw new Error('Invalid project directory')
    }
    projects.value = before === null ? payload.results : [...projects.value, ...payload.results]
    nextBefore.value = payload.next_before
  } catch {
    if (current()) error.value = '项目列表暂不可用，请重新搜索或稍后重试'
  } finally {
    if (current()) { loading.value = false; directoryRequest = null }
  }
}

async function open() {
  if (!allowed() || createVisible.value) return
  popupOpen.value = true
  void loadProjects()
  await nextTick()
  if (allowed() && popupOpen.value) searchInput.value?.focus()
}

function toggle() { if (popupOpen.value) closePopup(); else void open() }
function searchProjects() { void loadProjects() }

function selectProject(project: ConversationProject) {
  if (!allowed() || !popupOpen.value || project.scope_status !== 'available' || !projects.value.includes(project)) return
  closePopup(true); emit('select', project)
}

function clearSelection() {
  if (!allowed() || !popupOpen.value) return
  closePopup(true); emit('select', null)
}
// The chip's own cancel: leaves the project without opening the list.
function clearChosen() {
  if (!allowed() || props.disabled || !props.selectedProject) return
  if (popupOpen.value) closePopup(); emit('select', null)
}

async function openCreate() {
  if (!allowed()) return
  closePopup(); closeCreate(false); createVisible.value = true
  await nextTick()
  if (!allowed() || !createVisible.value || !dialog.value) return
  if (!dialog.value.open) dialog.value.showModal()
  nameInput.value?.focus()
}

function resetSources() {
  sourceGeneration++; sourceRequest?.abort(); sourceRequest = null
  sourceSearch.value = ''; fileCandidates.value = []; groupCandidates.value = []
  sourceLoading.value = false; sourceError.value = ''; sourceNextOffset.value = null
}

function changeSourceMode(mode: ConversationScopeDefinition['mode']) {
  if (!allowed() || !createVisible.value || createPending.value || sourceMode.value === mode) return
  resetSources(); selectedFiles.value = []; selectedGroup.value = null
  sourceMode.value = mode; createError.value = ''
  if (mode !== 'all') void loadSources()
}

async function loadSources(offset = 0) {
  if (!allowed() || !createVisible.value || createPending.value || sourceMode.value === 'all'
    || (offset !== 0 && sourceLoading.value)) return
  sourceRequest?.abort()
  const request = new AbortController(), generation = ++sourceGeneration
  const owner = props.ownerId, context = props.contextKey, mode = sourceMode.value
  const current = () => allowed() && createVisible.value && generation === sourceGeneration
    && owner === props.ownerId && context === props.contextKey && mode === sourceMode.value
  sourceRequest = request; sourceLoading.value = true; sourceError.value = ''
  if (offset === 0) { fileCandidates.value = []; groupCandidates.value = []; sourceNextOffset.value = null }
  const query = new URLSearchParams({ q: sourceSearch.value, limit: '30', offset: String(offset) })
  try {
    const response = await fetch(`${mode === 'files' ? '/api/documents/qa-candidates/' : '/api/groups/'}?${query.toString()}`, {
      credentials: 'same-origin', cache: 'no-store', signal: request.signal,
    })
    if (!current()) return
    if (response.status === 401) { close(); emit('identityExpired'); return }
    if (response.status !== 200) throw new Error('Source directory unavailable')
    const payload: unknown = await response.json()
    if (!current()) return
    if (mode === 'files') {
      if (!isQaFileCandidatePage(payload) || payload.limit !== 30 || payload.offset !== offset
        || (offset !== 0 && payload.results.some(row => row.document_id <= (fileCandidates.value[fileCandidates.value.length - 1]?.document_id ?? 0)))) {
        throw new Error('Invalid file directory')
      }
      fileCandidates.value = offset === 0 ? payload.results : [...fileCandidates.value, ...payload.results]
      sourceNextOffset.value = payload.has_next && offset + payload.limit <= 1000000 ? offset + payload.limit : null
    } else {
      if (!isWorkspaceGroupCandidatePage(payload) || payload.limit !== 30 || payload.offset !== offset
        || (offset !== 0 && payload.results.some(row => row.id <= (groupCandidates.value[groupCandidates.value.length - 1]?.id ?? 0)))) {
        throw new Error('Invalid group directory')
      }
      groupCandidates.value = offset === 0 ? payload.results : [...groupCandidates.value, ...payload.results]
      sourceNextOffset.value = payload.has_next && offset + payload.limit <= 1000000 ? offset + payload.limit : null
    }
  } catch {
    if (current()) sourceError.value = '资料列表暂不可用，请重新搜索或稍后重试'
  } finally {
    if (current()) { sourceLoading.value = false; sourceRequest = null }
  }
}

function toggleFile(file: QaFileCandidate) {
  if (!allowed() || !createVisible.value || createPending.value || sourceMode.value !== 'files'
    || !fileCandidates.value.includes(file)) return
  const selected = selectedFiles.value.some(row => row.document_id === file.document_id)
  if (selected) selectedFiles.value = selectedFiles.value.filter(row => row.document_id !== file.document_id)
  else if (selectedFiles.value.length < 200) selectedFiles.value = [...selectedFiles.value, file]
  createError.value = ''
}

function removeSelectedFile(documentId: number) {
  if (!allowed() || !createVisible.value || createPending.value || sourceMode.value !== 'files') return
  selectedFiles.value = selectedFiles.value.filter(file => file.document_id !== documentId)
  createError.value = ''
}

function selectGroup(group: WorkspaceGroupCandidate) {
  if (!allowed() || !createVisible.value || createPending.value || sourceMode.value !== 'group'
    || !group.qa_available || !groupCandidates.value.includes(group)) return
  selectedGroup.value = group; createError.value = ''
}

function sameScope(left: ConversationScopeDefinition, right: ConversationScopeDefinition) {
  if (left.mode === 'all') return right.mode === 'all'
  if (left.mode === 'group') return right.mode === 'group' && left.group_id === right.group_id
  return right.mode === 'files' && left.document_ids.length === right.document_ids.length
    && left.document_ids.every((id, index) => id === right.document_ids[index])
}

async function createProject() {
  if (!allowed() || !createVisible.value || createPending.value) return
  const name = createName.value.trim()
  if (!name || name.length > 160) { createError.value = '请填写不超过160字的项目名称'; return }
  let scope: ConversationScopeDefinition
  if (sourceMode.value === 'files') {
    if (!selectedFiles.value.length || selectedFiles.value.length > 200) {
      createError.value = '请选择1至200份文件'; return
    }
    scope = { version: 1, mode: 'files', document_ids: selectedFiles.value.map(file => file.document_id).sort((a, b) => a - b) }
  } else if (sourceMode.value === 'group') {
    if (!selectedGroup.value?.qa_available) { createError.value = '请选择一个可用于问答的组'; return }
    scope = { version: 1, mode: 'group', group_id: selectedGroup.value.id }
  } else scope = { version: 1, mode: 'all' }
  const generation = createGeneration, owner = props.ownerId, context = props.contextKey
  const current = () => allowed() && createVisible.value && generation === createGeneration
    && owner === props.ownerId && context === props.contextKey
  createPending.value = true; createError.value = ''
  try {
    const headers = await props.getCsrf()
    if (!current()) return
    const request = new AbortController(); createRequest = request
    const response = await fetch('/api/conversation/projects/', {
      method: 'POST', credentials: 'same-origin', cache: 'no-store', signal: request.signal,
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, scope_definition: scope }),
    })
    if (!current()) return
    if (response.status === 401) { close(); emit('identityExpired'); return }
    if (response.status !== 201) {
      createError.value = response.status === 403 ? '请求校验失败，请刷新后重试'
        : response.status === 409 ? '项目状态已变化，请关闭后重新操作'
          : '项目创建未确认，请检查项目列表后再试'
      return
    }
    const payload: unknown = await response.json()
    if (!current()) return
    if (!isConversationProject(payload) || payload.name !== name
      || !sameScope(scope, payload.scope_definition)) {
      throw new Error('Invalid created project')
    }
    closeCreate(); emit('select', payload)
  } catch {
    if (current()) createError.value = '项目创建未确认，请检查项目列表后再试'
  } finally {
    if (current()) { createPending.value = false; createRequest = null }
  }
}

function outside(event: PointerEvent) {
  if (popupOpen.value && event.target instanceof Node && !root.value?.contains(event.target)) closePopup()
}

function keydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && popupOpen.value) { event.preventDefault(); closePopup(true) }
}

watch(() => [props.ownerId, props.contextKey, props.disabled], () => {
  close(); search.value = ''; projects.value = []; nextBefore.value = null; error.value = ''
})
onMounted(() => {
  document.addEventListener('pointerdown', outside)
  document.addEventListener('keydown', keydown)
})
onBeforeUnmount(() => {
  alive = false; close()
  document.removeEventListener('pointerdown', outside)
  document.removeEventListener('keydown', keydown)
})

defineExpose({ open, close })
</script>

<template>
  <div ref="root" class="conversation-project-picker">
    <button v-if="selectedProject" type="button" class="project-clear" aria-label="不限定项目" data-tip="不限定项目" :disabled="disabled" @click="clearChosen"><Close aria-hidden="true" /></button>
    <button ref="trigger" type="button" class="conversation-range" :class="{ chosen: selectedProject }" aria-label="选择项目" aria-haspopup="dialog"
      :aria-expanded="popupOpen" :disabled="disabled" @click="toggle">
      <Folder v-if="!selectedProject" aria-hidden="true" /><span>{{ selectedProject?.name || '选择项目' }}</span>
    </button>
    <section v-if="popupOpen" class="project-popup" role="dialog" aria-label="选择项目">
      <form class="project-search" @submit.prevent="searchProjects">
        <Search aria-hidden="true" /><input ref="searchInput" v-model="search" type="search" maxlength="160"
          aria-label="搜索项目" placeholder="搜索项目" @input="searchProjects">
      </form>
      <button type="button" class="project-option" @click="clearSelection"><span class="project-option-name">不限定项目</span><Check v-if="!selectedProject" aria-hidden="true" /></button>
      <p v-if="error" class="project-notice alert" role="alert">{{ error }}</p>
      <LoadingPulse v-if="loading" compact label="正在读取项目…" />
      <p v-else-if="!error && !projects.length" class="project-notice muted">未找到项目</p>
      <ul class="project-results">
        <li v-for="project in projects" :key="project.id">
          <button type="button" class="project-option" :disabled="project.scope_status !== 'available'"
            :aria-pressed="selectedProject?.id === project.id" @click="selectProject(project)">
            <Folder class="project-option-icon" aria-hidden="true" /><span class="project-option-name">{{ project.name }}<small v-if="project.scope_status !== 'available'">资料范围暂不可用</small></span>
            <Check v-if="selectedProject?.id === project.id" aria-hidden="true" />
          </button>
        </li>
      </ul>
      <button v-if="nextBefore !== null" type="button" class="project-more" :disabled="loading" @click="loadProjects(nextBefore)">更多项目</button>
      <div class="project-create-row" aria-hidden="true"></div>
      <button type="button" class="project-create" @click="openCreate"><Plus aria-hidden="true" />新建项目</button>
    </section>
    <dialog v-if="createVisible" ref="dialog" class="project-create-dialog" aria-labelledby="conversation-project-create-heading"
      @close="nativeClose" @cancel.prevent="closeCreate()" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
      <h2 id="conversation-project-create-heading">新建项目</h2>
      <form @submit.prevent="createProject">
        <label for="conversation-project-name">项目名称</label>
        <input id="conversation-project-name" ref="nameInput" v-model="createName" type="text" maxlength="160" required autocomplete="off" :disabled="createPending">
        <fieldset class="project-source-modes" :disabled="createPending">
          <legend>资料范围</legend>
          <label><input type="radio" name="conversation-project-source" value="all" :checked="sourceMode === 'all'" @change="changeSourceMode('all')">不限定资料</label>
          <label><input type="radio" name="conversation-project-source" value="files" :checked="sourceMode === 'files'" @change="changeSourceMode('files')">选择文件</label>
          <label><input type="radio" name="conversation-project-source" value="group" :checked="sourceMode === 'group'" @change="changeSourceMode('group')">选择组</label>
        </fieldset>
        <p v-if="sourceMode === 'all'" class="muted project-source-help">使用当前有权问答的全部资料</p>
        <section v-else class="project-source-picker" :aria-label="sourceMode === 'files' ? '选择项目文件' : '选择项目组'">
          <label for="conversation-project-source-search">{{ sourceMode === 'files' ? '搜索文件' : '搜索组' }}</label>
          <input id="conversation-project-source-search" v-model="sourceSearch" type="search" maxlength="200"
            :placeholder="sourceMode === 'files' ? '按文件名搜索' : '按组名搜索'" :disabled="createPending" @input="loadSources()">
          <template v-if="sourceMode === 'files'">
            <p class="muted project-source-help">已选 {{ selectedFiles.length }}/200 份文件；与选择组互斥</p>
            <ul v-if="selectedFiles.length" class="project-selected-sources" aria-label="已选文件">
              <li v-for="file in selectedFiles" :key="file.document_id">
                <FileNameLabel :name="file.name" /><button type="button" :disabled="createPending" :aria-label="`取消选择 ${file.name}`" @click="removeSelectedFile(file.document_id)">取消选择</button>
              </li>
            </ul>
          </template>
          <p v-else class="muted project-source-help"><template v-if="selectedGroup">已选组：<span :title="selectedGroup.name">{{ selectedGroup.name }}</span></template><template v-else>请选择一个可用于问答的组</template>；与文件多选互斥</p>
          <p v-if="sourceError" class="alert project-source-help" role="alert">{{ sourceError }}</p>
          <LoadingPulse v-if="sourceLoading" compact label="正在读取资料…" />
          <p v-else-if="!sourceError && !(sourceMode === 'files' ? fileCandidates.length : groupCandidates.length)" class="muted project-source-help">{{ sourceMode === 'files' ? '未找到可用于问答的文件' : '未找到组' }}</p>
          <ul v-if="sourceMode === 'files'" class="project-source-results" aria-label="文件候选">
            <li v-for="file in fileCandidates" :key="file.document_id">
              <label class="project-source-option project-file-option"><input type="checkbox" :checked="selectedFiles.some(row => row.document_id === file.document_id)"
                :disabled="createPending || (selectedFiles.length >= 200 && !selectedFiles.some(row => row.document_id === file.document_id))"
                @change="toggleFile(file)"><FileNameLabel :name="file.name" /></label>
            </li>
          </ul>
          <ul v-else class="project-source-results" aria-label="组候选">
            <li v-for="group in groupCandidates" :key="group.id">
              <label class="project-source-option"><input type="radio" name="conversation-project-group" :value="group.id" :checked="selectedGroup?.id === group.id"
                :disabled="createPending || !group.qa_available" @change="selectGroup(group)">
                <span :title="group.name">{{ group.name }}<small v-if="!group.qa_available">该组暂无可用于问答的资料</small></span></label>
            </li>
          </ul>
          <button v-if="sourceNextOffset !== null" type="button" class="project-more" :disabled="sourceLoading || createPending" @click="loadSources(sourceNextOffset)">更多{{ sourceMode === 'files' ? '文件' : '组' }}</button>
        </section>
        <p v-if="createError" class="alert" role="alert">{{ createError }}</p>
        <LoadingPulse v-if="createPending" compact label="正在确认创建结果…" />
        <button class="primary" type="submit" :disabled="createPending">{{ createPending ? '正在创建…' : '创建项目' }}</button>
      </form>
    </dialog>
  </div>
</template>

<style scoped>
.conversation-project-picker { position: relative; display: flex; align-items: center; gap: 2px; width: fit-content; max-width: 100%; }
svg { width: 16px; height: 16px; flex: 0 0 16px; }
button:disabled { opacity: .55; cursor: default; }
/* Trigger in the grey tray: icon + muted label, a soft pill on hover and while open. */
.conversation-project-picker .conversation-range { display: flex; align-items: center; gap: 7px; max-width: 100%; min-height: 28px; padding: 4px 11px 4px 9px; border: 0; border-radius: 999px; background: transparent;
  color: var(--muted); font-size: 13.5px; line-height: 20px; cursor: pointer; transition: background-color .32s var(--ease), color .32s var(--ease); }
.conversation-project-picker .conversation-range:hover:not(:disabled), .conversation-project-picker .conversation-range[aria-expanded="true"] { background: rgb(23 32 42 / 6%); color: var(--text); }
.conversation-project-picker .conversation-range.chosen { padding-left: 6px; color: var(--text); }
.conversation-range span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.conversation-project-picker .project-clear { position: relative; display: grid; place-items: center; width: 18px; height: 18px; min-height: 0; margin-left: 6px; padding: 0; border: 0; border-radius: 50%; background: var(--text); color: var(--surface); cursor: pointer; }
.project-clear svg { width: 11px; height: 11px; flex-basis: 11px; }
.project-clear::after { content: attr(data-tip); position: absolute; bottom: calc(100% + 10px); left: -6px; padding: 6px 11px; border-radius: 9px; background: #1d2228; color: #fff; font-size: 12.5px; line-height: 18px; white-space: nowrap;
  box-shadow: 0 6px 18px rgb(0 0 0 / 18%); opacity: 0; transform: translateY(3px); pointer-events: none; transition: opacity .2s var(--ease), transform .2s var(--ease); }
.project-clear:hover::after, .project-clear:focus-visible::after { opacity: 1; transform: none; }
/* Popover: same proportions as the reference — 16px corners, inset dividers, 36px rows with a 10px pill. */
.project-popup { position: absolute; bottom: calc(100% + 8px); left: -4px; z-index: 20; width: min(280px, calc(100vw - 48px)); max-height: min(420px, 60vh); overflow: auto; padding: 4px;
  border: 1px solid color-mix(in srgb, var(--border) 85%, var(--muted)); border-radius: 16px; background: var(--surface); box-shadow: 0 14px 36px rgb(23 32 42 / 12%), 0 2px 6px rgb(23 32 42 / 5%);
  animation: project-popup-in .28s var(--ease) both; transform-origin: bottom left; }
@keyframes project-popup-in { from { opacity: 0; transform: translateY(4px) scale(.985); } to { opacity: 1; transform: none; } }
.project-search { display: flex; align-items: center; gap: 9px; height: 40px; margin: 0 8px 4px; padding: 0 4px; border-bottom: 1px solid var(--border); color: var(--muted); }
.conversation-project-picker .project-search input, .conversation-project-picker .project-search input:focus, .conversation-project-picker .project-search input:focus-visible {
  flex: 1; min-width: 0; width: 100%; min-height: 0; height: 100%; padding: 0; border: 0; border-radius: 0; background: transparent; box-shadow: none; outline: none; color: var(--text); font-size: 14px; }
.project-search input::-webkit-search-cancel-button { display: none; }
.project-results { list-style: none; margin: 0; padding: 0; }
.conversation-project-picker .project-option, .conversation-project-picker .project-create { display: flex; align-items: center; justify-content: flex-start; gap: 10px; width: 100%; min-height: 36px; padding: 6px 10px; border: 0; border-radius: 10px;
  background: transparent; color: var(--text); text-align: left; font-size: 14px; line-height: 20px; cursor: pointer; transition: background-color .2s var(--ease); }
.project-option-name { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.project-option-icon { color: var(--muted); }
.project-option small { display: block; margin-top: 2px; color: var(--muted); font-size: 12px; }
.conversation-project-picker .project-option:hover:not(:disabled), .conversation-project-picker .project-option[aria-pressed="true"], .conversation-project-picker .project-create:hover { background: var(--surface2); }
.project-create-row { margin: 4px 8px 0; border-top: 1px solid var(--border); }
.conversation-project-picker .project-create { margin-top: 4px; }
.project-create svg { color: var(--muted); }
.project-more { display: block; margin: 2px auto 4px; padding: 6px 12px; border: 0; background: transparent; color: var(--primary); font-size: 13px; cursor: pointer; }
.project-notice { margin: 8px 10px; font-size: 13px; }
.project-create-dialog { width: min(90vw, 440px); max-height: 85vh; overflow: auto; padding: 24px; border: 1px solid var(--mra-border); border-radius: 8px; color: var(--mra-text); background: var(--mra-surface); box-shadow: 0 24px 80px rgb(0 0 0 / 25%); }
.project-create-dialog::backdrop { background: rgb(0 0 0 / 35%); }
.project-create-dialog form { display: grid; gap: 10px; }
.project-create-dialog input { width: 100%; box-sizing: border-box; padding: 10px 12px; border: 1px solid var(--mra-border); border-radius: 6px; color: var(--mra-text); background: var(--mra-surface-raised); font: inherit; }
.project-create-dialog button { justify-self: end; margin-top: 8px; }
.project-source-modes { display: flex; flex-wrap: wrap; gap: 12px; margin: 0; padding: 10px; border: 1px solid var(--mra-border); border-radius: 6px; }
.project-source-modes label, .project-source-option { display: flex; align-items: flex-start; gap: 8px; font-size: 14px; }
.project-create-dialog input[type="radio"], .project-create-dialog input[type="checkbox"] { flex: 0 0 auto; width: 16px; height: 16px; margin: 2px 0 0; padding: 0; accent-color: var(--mra-accent); }
.project-source-picker { display: grid; gap: 8px; min-width: 0; }
.project-source-help { margin: 0; font-size: 13px; overflow-wrap: anywhere; }
.project-source-results, .project-selected-sources { list-style: none; max-height: 180px; overflow: auto; margin: 0; padding: 0; }
.project-source-option { padding: 8px 4px; }
.project-source-option span, .project-selected-sources span { min-width: 0; overflow-wrap: anywhere; }
.project-file-option > :last-child, .project-selected-sources li > :first-child { flex: 1; min-width: 0; }
.project-source-option small { display: block; margin-top: 3px; color: var(--mra-text-muted); }
.project-selected-sources li { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; padding: 4px 0; font-size: 13px; }
.project-selected-sources button { flex: 0 0 auto; margin: 0; padding: 0 4px; border: 0; background: transparent; color: var(--mra-accent); font: inherit; cursor: pointer; }
button:focus-visible, input:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
</style>
