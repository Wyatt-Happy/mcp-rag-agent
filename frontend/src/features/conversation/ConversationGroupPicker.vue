<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { makeClosingOverlayInert } from '../../dialogBackdrop'
import LoadingPulse from '../../ui/LoadingPulse.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { isWorkspaceGroupCandidatePage, type WorkspaceGroupCandidate } from './projectScopes'

// Project-group choice for a new chat includes the user's current groups and
// "不限定项目组". Choosing only sets the scope of the next question; nothing is created.
export type ChosenGroup = { id: number; name: string }
const props = defineProps<{ ownerId: number; contextKey: number | string; selectedGroup: ChosenGroup | null; disabled?: boolean }>()
const emit = defineEmits<{ select: [group: ChosenGroup | null]; identityExpired: [] }>()

const root = ref<HTMLElement | null>(null), trigger = ref<HTMLButtonElement | null>(null)
const popupOpen = ref(false), loading = ref(false), error = ref('')
const groups = ref<WorkspaceGroupCandidate[]>([]), nextOffset = ref<number | null>(null)
let generation = 0, alive = true

function allowed() { return alive && !props.disabled && Number.isSafeInteger(props.ownerId) && props.ownerId > 0 }
function closePopup(restore = false) { popupOpen.value = false; generation++; loading.value = false; if (restore) trigger.value?.focus() }

async function load(offset = 0) {
  if (!allowed() || !popupOpen.value) return
  const serial = ++generation, owner = props.ownerId, context = props.contextKey
  const current = () => allowed() && popupOpen.value && serial === generation && owner === props.ownerId && context === props.contextKey
  loading.value = true; error.value = ''
  if (!offset) { groups.value = []; nextOffset.value = null }
  try {
    const response = await fetch(`/api/groups/?${new URLSearchParams({ q: '', limit: '30', offset: String(offset) })}`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return
    if (response.status === 401) { closePopup(); emit('identityExpired'); return }
    if (response.status !== 200) throw new Error()
    const payload: unknown = await response.json()
    if (!current()) return
    if (!isWorkspaceGroupCandidatePage(payload) || payload.offset !== offset) throw new Error()
    groups.value = offset ? [...groups.value, ...payload.results] : payload.results
    nextOffset.value = payload.has_next ? offset + payload.limit : null
  } catch { if (current()) error.value = '项目组列表暂不可用，请稍后重试' }
  finally { if (current()) loading.value = false }
}
function toggle() { if (popupOpen.value) closePopup(); else if (allowed()) { popupOpen.value = true; void load() } }
function choose(group: WorkspaceGroupCandidate | null) {
  if (!allowed() || !popupOpen.value || group && !group.qa_available) return
  closePopup(true); emit('select', group ? { id: group.id, name: group.name } : null)
}
function clearChosen() { if (allowed() && props.selectedGroup) { if (popupOpen.value) closePopup(); emit('select', null) } }
function outside(event: Event) { if (popupOpen.value && !root.value?.contains(event.target as Node)) closePopup() }
function escape(event: KeyboardEvent) { if (event.key === 'Escape' && popupOpen.value) { event.preventDefault(); closePopup(true) } }

watch(() => [props.ownerId, props.contextKey, props.disabled], () => closePopup(), { flush: 'sync' })
onMounted(() => { document.addEventListener('pointerdown', outside); document.addEventListener('keydown', escape) })
onBeforeUnmount(() => { alive = false; closePopup(); document.removeEventListener('pointerdown', outside); document.removeEventListener('keydown', escape) })
</script>

<template>
  <div ref="root" class="conversation-project-picker">
    <button v-if="selectedGroup" type="button" class="project-clear" aria-label="不限定项目组" data-tip="不限定项目组" :disabled="disabled" @click="clearChosen"><UiIcon name="close" /></button>
    <button ref="trigger" type="button" class="conversation-range" :class="{ chosen: selectedGroup }" aria-label="选择项目组" aria-haspopup="dialog"
      :aria-expanded="popupOpen" :disabled="disabled" @click="toggle">
      <UiIcon v-if="!selectedGroup" name="folder" /><span>{{ selectedGroup?.name || '选择项目组' }}</span>
    </button>
    <Transition :key="`${ownerId}:${contextKey}`" name="workspace-popover" :css="!disabled" @before-leave="makeClosingOverlayInert">
      <section v-if="popupOpen" class="project-popup workspace-popover workspace-popover--left" role="dialog" aria-label="选择项目组">
        <button type="button" class="project-option" @click="choose(null)"><span class="project-option-name">不限定项目组</span><UiIcon v-if="!selectedGroup" name="check" /></button>
        <div class="project-create-row" aria-hidden="true"></div>
        <p v-if="error" class="project-notice alert" role="alert">{{ error }}</p>
        <LoadingPulse v-if="loading" compact label="正在读取项目组" />
        <p v-else-if="!error && !groups.length" class="project-notice muted">还没有加入任何项目组</p>
        <ul class="project-results">
          <li v-for="group in groups" :key="group.id">
            <button type="button" class="project-option" :disabled="!group.qa_available" :aria-pressed="selectedGroup?.id === group.id" @click="choose(group)">
              <UiIcon name="folder" class="project-option-icon" /><span class="project-option-name">{{ group.name }}<small v-if="!group.qa_available">暂无可问答资料</small></span>
              <UiIcon v-if="selectedGroup?.id === group.id" name="check" />
            </button>
          </li>
        </ul>
        <button v-if="nextOffset !== null" type="button" class="project-more" :disabled="loading" @click="load(nextOffset)">更多项目组</button>
      </section>
    </Transition>
  </div>
</template>

<style scoped>
.conversation-project-picker { position: relative; display: flex; align-items: center; gap: 2px; width: fit-content; max-width: 100%; }
svg { width: 16px; height: 16px; flex: 0 0 16px; }
button:disabled { opacity: .55; cursor: default; }
.conversation-project-picker .conversation-range { display: flex; align-items: center; gap: 7px; max-width: 100%; min-height: 28px; padding: 4px 11px 4px 9px; border: 0; border-radius: 999px; background: transparent;
  color: var(--muted); font-size: 13.5px; line-height: 20px; cursor: pointer; transition: var(--workspace-press), background-color .32s var(--ease), color .32s var(--ease); }
.conversation-project-picker .conversation-range:hover:not(:disabled), .conversation-project-picker .conversation-range[aria-expanded="true"] { background: var(--primary-soft); color: var(--text); }
.conversation-project-picker .conversation-range.chosen { padding-left: 6px; color: var(--text); }
.conversation-range span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.conversation-project-picker .project-clear { position: relative; display: grid; place-items: center; width: 18px; height: 18px; min-height: 0; margin-left: 6px; padding: 0; border: 0; border-radius: 50%; background: var(--text); color: var(--surface); cursor: pointer; }
.project-clear svg { width: 11px; height: 11px; flex-basis: 11px; }
.project-clear::after { content: attr(data-tip); position: absolute; bottom: calc(100% + 10px); left: -6px; padding: 6px 11px; border-radius: 9px; background: #1d2228; color: #fff; font-size: 12.5px; line-height: 18px; white-space: nowrap;
  box-shadow: 0 6px 18px rgb(0 0 0 / 18%); opacity: 0; transform: translateY(3px); pointer-events: none; transition: opacity .2s var(--ease), transform .2s var(--ease); }
.project-clear:hover::after, .project-clear:focus-visible::after { opacity: 1; transform: none; }
.project-popup { position: absolute; bottom: calc(100% + 8px); left: -4px; z-index: 20; width: min(280px, calc(100vw - 48px)); max-height: min(420px, 60dvh); overflow: auto; }
.project-results { list-style: none; margin: 0; padding: 0; }
.conversation-project-picker .project-option { display: flex; align-items: center; justify-content: flex-start; gap: 10px; width: 100%; min-height: 36px; padding: 6px 10px; border: 0; border-radius: 9px;
  background: transparent; color: var(--text); text-align: left; font-size: 14px; line-height: 20px; cursor: pointer; transition: var(--workspace-press), background-color .2s var(--ease); }
.project-option-name { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.project-option-icon { color: var(--muted); }
.project-option small { display: block; margin-top: 2px; color: var(--muted); font-size: 12px; }
.conversation-project-picker .project-option:hover:not(:disabled), .conversation-project-picker .project-option[aria-pressed="true"] { background: var(--surface2); }
.project-create-row { margin: 4px 8px; border-top: 1px solid var(--border); }
.project-more { display: block; margin: 2px auto 4px; padding: 6px 12px; border: 0; background: transparent; color: var(--primary); font-size: 13px; cursor: pointer; }
.project-notice { margin: 8px 10px; font-size: 13px; }
</style>
