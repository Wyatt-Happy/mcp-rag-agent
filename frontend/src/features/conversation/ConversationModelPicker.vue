<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { makeClosingOverlayInert } from '../../dialogBackdrop'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

type Choice = { profile_id: number; revision: number }
type Model = { id: number; revision: number; label: string; model: string }
const props = defineProps<{ ownerId: number; contextKey: number; disabled?: boolean }>()
const emit = defineEmits<{ select: [choice: Choice | null]; ready: [value: boolean]; 'identity-expired': [] }>()
const models = ref<Model[]>([])
const defaultProfileId = ref<number | null>(null)
const selected = ref('')
const lastStableLabel = ref('')
const busy = ref(false)
const error = ref('')
const searchTerm = ref('')
const root = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const menu = ref<HTMLElement | null>(null)
const opened = ref(false)
const activeIndex = ref(-1)
const selectedModel = computed(() => models.value.find(model => String(model.id) === selected.value))
const visibleModels = computed(() => {
  const term = searchTerm.value.trim().toLowerCase()
  if (!term) return models.value
  return models.value.filter(model =>
    model.label.toLowerCase().includes(term) || model.model.toLowerCase().includes(term))
})
const triggerLabel = computed(() => {
  if (selectedModel.value) return selectedModel.value.label
  if (busy.value) return lastStableLabel.value || '正在获取模型…'
  return '选择模型'
})
const menuId = computed(() => `conversation-models-${props.ownerId}-${props.contextKey}`)
let epoch = 0
let controller: AbortController | null = null
let choice: Choice | null = null

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}
function positive(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}
function text(value: unknown, limit: number): value is string {
  return typeof value === 'string' && !!value.trim() && value.length <= limit && !/[\u0000-\u001f]/u.test(value)
}
function directory(value: unknown): value is { results: Model[]; default_profile_id: number | null } {
  if (!record(value) || Object.keys(value).sort().join(',') !== 'default_profile_id,results'
    || !Array.isArray(value.results) || value.results.length > 100) return false
  const ids = new Set<number>()
  for (const row of value.results) {
    if (!record(row) || Object.keys(row).sort().join(',') !== 'id,label,model,revision'
      || !positive(row.id) || !positive(row.revision) || !text(row.label, 100) || !text(row.model, 128)
      || ids.has(row.id)) return false
    ids.add(row.id)
  }
  return value.default_profile_id === null || positive(value.default_profile_id) && ids.has(value.default_profile_id)
}
function selectModel() {
  const model = models.value.find(item => String(item.id) === selected.value)
  choice = model ? { profile_id: model.id, revision: model.revision } : null
  if (model) lastStableLabel.value = model.label
  emit('select', choice ? { ...choice } : null)
  emit('ready', !!choice && !busy.value)
  if (choice) error.value = ''
}
function closeMenu(restoreFocus = false) {
  opened.value = false
  searchTerm.value = ''
  if (restoreFocus) trigger.value?.focus()
}
async function openMenu() {
  if (props.disabled || busy.value) return
  opened.value = true
  searchTerm.value = ''
  activeIndex.value = Math.max(0, models.value.findIndex(model => String(model.id) === selected.value))
  if (!models.value.length) void refresh(true, true)
  await nextTick()
  if (opened.value) menu.value?.focus()
}
function chooseModel(model: Model) {
  if (props.disabled || busy.value || !models.value.includes(model)) return
  selected.value = String(model.id)
  selectModel()
  closeMenu(true)
}
function menuKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeMenu(true); return }
  if (event.key === 'Tab') { closeMenu(); return }
  const count = visibleModels.value.length
  if (!count || busy.value) return
  if (event.key === 'ArrowDown') activeIndex.value = (activeIndex.value + 1) % count
  else if (event.key === 'ArrowUp') activeIndex.value = (activeIndex.value + count - 1) % count
  else if (event.key === 'Home') activeIndex.value = 0
  else if (event.key === 'End') activeIndex.value = count - 1
  else if (event.key === 'Enter' || event.key === ' ') {
    const model = visibleModels.value[activeIndex.value]
    if (model) chooseModel(model)
  } else return
  event.preventDefault()
  void nextTick(() => menu.value?.querySelector('[data-active="true"]')?.scrollIntoView({ block: 'nearest' }))
}
function outside(event: PointerEvent) {
  if (event.target instanceof Node && !root.value?.contains(event.target)) closeMenu()
}
async function refresh(preserve = true, requireSelection = false) {
  const previous = preserve ? choice : null
  const request = ++epoch
  controller?.abort()
  const pending = new AbortController()
  controller = pending
  models.value = []; defaultProfileId.value = null; selected.value = ''; choice = null; error.value = ''
  if (!preserve) lastStableLabel.value = ''
  emit('select', null); emit('ready', false)
  if (!positive(props.ownerId)) { busy.value = false; return }
  busy.value = true
  try {
    const response = await fetch('/api/model-configurations/available/', {
      credentials: 'same-origin', cache: 'no-store', signal: pending.signal,
    })
    if (request !== epoch) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (!response.ok) throw new Error('暂时无法获取可用模型，请重试。')
    const data: unknown = await response.json()
    if (request !== epoch) return
    if (!directory(data)) throw new Error('模型列表暂不可用，请重新打开菜单。')
    models.value = data.results
    defaultProfileId.value = data.default_profile_id
    if (previous) {
      const retained = data.results.find(item => item.id === previous.profile_id && item.revision === previous.revision)
      if (retained) selected.value = String(retained.id)
      else { lastStableLabel.value = ''; error.value = '所选模型已失效，请重新选择。' }
    } else if (!requireSelection && data.default_profile_id !== null) {
      selected.value = String(data.default_profile_id)
    }
    if (!data.results.length) { lastStableLabel.value = ''; error.value = '暂无可用对话模型，请联系管理员。' }
  } catch (failure) {
    if (request === epoch && !pending.signal.aborted) error.value = failure instanceof Error ? failure.message : '模型加载失败，请重试。'
  } finally {
    if (request === epoch) {
      busy.value = false; controller = null; selectModel()
      activeIndex.value = models.value.findIndex(model => String(model.id) === selected.value)
      if (activeIndex.value < 0 && models.value.length) activeIndex.value = 0
    }
  }
}
function focused() { if (!props.disabled && !busy.value) void refresh() }
watch(() => [props.ownerId, props.contextKey] as const, (next, old) => {
  closeMenu()
  void refresh(false, !!old && next[0] === old[0])
}, { immediate: true, flush: 'sync' })
watch(() => props.disabled, value => { if (value) closeMenu() }, { flush: 'sync' })
onMounted(() => { window.addEventListener('focus', focused); document.addEventListener('pointerdown', outside) })
onUnmounted(() => {
  epoch += 1; controller?.abort()
  window.removeEventListener('focus', focused); document.removeEventListener('pointerdown', outside)
})
</script>

<template>
  <div ref="root" class="conversation-model-picker">
    <button ref="trigger" type="button" class="model-trigger" aria-label="对话模型" aria-haspopup="listbox"
      :aria-expanded="opened" :aria-controls="opened ? menuId : undefined" :disabled="disabled || busy"
      :title="error || selectedModel?.label" @click="opened ? closeMenu() : openMenu()"
      @keydown.down.prevent="openMenu" @keydown.up.prevent="openMenu">
      <span>{{ triggerLabel }}</span>
      <svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="m4 6 4 4 4-4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
    </button>
    <Transition :key="menuId" name="workspace-popover" :css="!disabled" @before-leave="makeClosingOverlayInert">
      <div v-if="opened" :id="menuId" ref="menu" class="model-menu workspace-popover workspace-popover--right" role="listbox" tabindex="-1" aria-label="选择模型"
        :aria-busy="busy" :aria-activedescendant="activeIndex >= 0 && visibleModels[activeIndex] ? `${menuId}-${visibleModels[activeIndex]!.id}` : undefined" @keydown="menuKeydown">
        <p class="model-menu-heading">选择对话模型</p>
        <input v-if="models.length > 6" v-model="searchTerm" type="text" class="model-menu-search" placeholder="筛选可用模型…" aria-label="筛选可用模型" @keydown.stop>
        <LoadingPulse v-if="busy" compact label="正在获取模型…" />
        <p v-if="error" class="model-notice" role="status">{{ error }}</p>
        <p v-if="!busy && !error && !visibleModels.length && models.length" class="model-notice">无匹配模型</p>
        <button v-for="(model, index) in visibleModels" :id="`${menuId}-${model.id}`" :key="model.id" type="button"
          class="model-option" role="option" tabindex="-1" :aria-label="model.label" :aria-selected="selected === String(model.id)"
          :data-active="activeIndex === index" :disabled="disabled || busy" :title="model.label"
          @pointermove="activeIndex = index" @click="chooseModel(model)">
          <span class="model-option-copy">
            <strong>{{ model.label }}<small v-if="defaultProfileId === model.id" class="model-default-tag">默认</small></strong>
            <small v-if="model.model !== model.label" class="model-option-id">{{ model.model }}</small>
          </span>
          <svg v-if="selected === String(model.id)" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="m5 10 3 3 7-8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" /></svg>
        </button>
      </div>
    </Transition>
    <span v-if="error && !opened" class="conversation-visually-hidden" role="status">{{ error }}</span>
  </div>
</template>

<style scoped>
.conversation-model-picker { position: relative; min-width: 0; max-width: calc(100% - 54px); margin-left: auto; }
.model-trigger { display: flex; align-items: center; justify-content: space-between; gap: 10px; max-width: min(280px, 100%); min-height: 36px; padding: 6px 13px; border: 1px solid color-mix(in srgb, var(--border) 68%, transparent); border-radius: 999px; background: color-mix(in srgb, var(--surface2) 85%, var(--surface)); color: var(--mra-text); font: inherit; font-size: 13px; font-weight: 500; cursor: pointer; transition: background-color .18s var(--ease), border-color .18s var(--ease), transform .12s var(--ease); }
.model-trigger:hover:not(:disabled) { background: var(--surface2); border-color: color-mix(in srgb, var(--primary) 26%, var(--border)); }
.model-trigger:active:not(:disabled) { transform: scale(.97); }
.model-trigger span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.model-trigger svg { width: 13px; height: 13px; flex: 0 0 13px; color: var(--mra-muted); }
.model-menu { position: absolute; z-index: 20; right: 0; bottom: calc(100% + 10px); width: min(320px, calc(100vw - 48px)); max-height: min(420px, 56dvh); padding: 8px; overflow-y: auto; overscroll-behavior: contain; background: color-mix(in srgb, var(--surface) 92%, transparent); backdrop-filter: blur(20px) saturate(1.35); -webkit-backdrop-filter: blur(20px) saturate(1.35); border-radius: 16px; }
.model-menu-heading { margin: 4px 10px 8px; color: var(--muted); font-size: 11.5px; font-weight: 500; letter-spacing: .02em; }
.model-menu-search { width: 100%; height: 34px; margin: 0 0 6px; padding: 0 10px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface2); color: var(--text); font-size: 12.5px; outline: none; box-sizing: border-box; }
.model-menu-search:focus { border-color: color-mix(in srgb, var(--primary) 45%, var(--border)); }
.model-option { display: flex; align-items: center; justify-content: space-between; gap: 12px; width: 100%; min-height: 44px; padding: 8px 10px; border: 0; border-radius: 10px; background: transparent; color: inherit; font: inherit; font-size: 13px; text-align: left; cursor: pointer; transition: background-color .14s var(--ease); }
.model-option[data-active="true"] { background: var(--surface2); }
.model-option[aria-selected="true"] { color: var(--primary); }
.model-option-copy { display: grid; gap: 2px; min-width: 0; flex: 1; }
.model-option-copy strong { display: inline-flex; align-items: center; gap: 6px; font-weight: 550; overflow-wrap: anywhere; }
.model-default-tag { padding: 1px 6px; border-radius: 999px; background: color-mix(in srgb, var(--green) 14%, transparent); color: var(--green); font-size: 10px; font-weight: 600; flex: none; }
.model-option-id { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 10.5px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.model-option svg { width: 17px; height: 17px; flex: 0 0 17px; color: var(--primary); }
.model-notice { margin: 8px 10px; font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }
button:disabled { opacity: .55; cursor: default; }
</style>
