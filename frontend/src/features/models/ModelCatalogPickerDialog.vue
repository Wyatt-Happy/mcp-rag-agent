<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import UiIcon from '../../ui/UiIcon.vue'
import type { BatchProgress, ModelProfile, ModelPurpose } from './useModelConfigurations'

const props = defineProps<{
  open: boolean
  purpose: ModelPurpose
  endpoint: string
  catalog: string[]
  profiles: ModelProfile[]
  isOpen: (id: number) => boolean
  isCurrent: (id: number) => boolean
  busy: boolean
  progress: BatchProgress | null
  modelLabel: (model: string) => string
}>()

const emit = defineEmits<{
  close: []
  confirm: [selectedModels: string[], defaultModel: string | null]
}>()

const dialogEl = ref<HTMLDialogElement | null>(null)
const searchInput = ref<HTMLInputElement | null>(null)
const search = ref('')
const vendor = ref('全部')
const onlyChecked = ref(false)
const checked = ref<string[]>([])
const defaultModel = ref<string | null>(null)

const isMulti = computed(() => props.purpose === 'chat')
const purposeTitle = computed(() => ({
  chat: '选择要开放的对话模型',
  embedding: '选择 Embedding 模型',
  classification: '选择归属分类模型',
  graph: '选择图谱抽取模型',
  rerank: '选择证据重排模型',
}[props.purpose]))

function detectVendor(model: string): string {
  const m = model.toLowerCase()
  if (m.includes('deepseek')) return 'DeepSeek'
  if (m.includes('qwen') || m.includes('qwq')) return 'Qwen'
  if (m.includes('gpt') || m.startsWith('o1') || m.startsWith('o3') || m.startsWith('o4')) return 'OpenAI'
  if (m.includes('claude')) return 'Claude'
  if (m.includes('gemini') || m.includes('gemma')) return 'Google'
  if (m.includes('glm') || m.includes('chatglm')) return 'GLM'
  if (m.includes('bge') || m.includes('embedding') || m.includes('text-embed')) return 'Embedding'
  if (m.includes('rerank')) return 'Rerank'
  if (m.includes('kimi') || m.includes('moonshot')) return 'Moonshot'
  if (m.includes('minimax') || m.includes('abab')) return 'MiniMax'
  if (m.includes('llama')) return 'Llama'
  return '其他'
}

function existingProfileFor(model: string) {
  return props.profiles.find(p => p.purpose === props.purpose && p.endpoint === props.endpoint.trim() && p.model === model) ?? null
}

function statusBadge(model: string): { label: string; tone: string } | null {
  const existing = existingProfileFor(model)
  if (!existing) return null
  if (props.isCurrent(existing.id)) return { label: props.purpose === 'chat' ? '当前默认' : '当前启用', tone: 'green' }
  if (props.purpose === 'chat' && props.isOpen(existing.id)) return { label: '已开放', tone: 'blue' }
  return { label: '已保存', tone: '' }
}

const vendors = computed(() => {
  const counts = new Map<string, number>()
  for (const model of props.catalog) {
    const v = detectVendor(model)
    counts.set(v, (counts.get(v) ?? 0) + 1)
  }
  const rows = [...counts.entries()].sort((a, b) => b[1] - a[1]).map(([name, count]) => ({ name, count }))
  return [{ name: '全部', count: props.catalog.length }, ...rows]
})

const filteredModels = computed(() => {
  const term = search.value.trim().toLowerCase()
  return props.catalog.filter(model => {
    if (vendor.value !== '全部' && detectVendor(model) !== vendor.value) return false
    if (onlyChecked.value && !checked.value.includes(model)) return false
    if (!term) return true
    return model.toLowerCase().includes(term) || props.modelLabel(model).toLowerCase().includes(term)
  })
})

function initializeSelection() {
  search.value = ''
  vendor.value = '全部'
  onlyChecked.value = false
  if (isMulti.value) {
    const preChecked: string[] = []
    let foundDefault: string | null = null
    for (const model of props.catalog) {
      const existing = existingProfileFor(model)
      if (existing && (props.isOpen(existing.id) || props.isCurrent(existing.id))) {
        preChecked.push(model)
        if (props.isCurrent(existing.id)) foundDefault = model
      }
    }
    checked.value = preChecked.length ? preChecked : props.catalog.slice(0, 1)
    defaultModel.value = foundDefault && checked.value.includes(foundDefault) ? foundDefault : (checked.value[0] ?? null)
  } else {
    const current = props.catalog.find(m => {
      const existing = existingProfileFor(m)
      return existing ? props.isCurrent(existing.id) : false
    })
    const initial = current ?? props.catalog[0] ?? null
    checked.value = initial ? [initial] : []
    defaultModel.value = initial
  }
}

watch(() => props.open, async open => {
  const el = dialogEl.value
  if (!el) return
  if (open) {
    initializeSelection()
    await nextTick()
    if (props.open && dialogEl.value && !dialogEl.value.open) {
      dialogEl.value.showModal()
      searchInput.value?.focus()
    }
  } else if (el.open) {
    el.close()
  }
}, { flush: 'post' })

const backdrop = dialogBackdrop(() => { if (!props.busy) emit('close') })

function toggleModel(model: string) {
  if (props.busy) return
  if (!isMulti.value) {
    checked.value = [model]
    defaultModel.value = model
    return
  }
  if (checked.value.includes(model)) {
    const next = checked.value.filter(item => item !== model)
    checked.value = next
    if (defaultModel.value === model) defaultModel.value = next[0] ?? null
  } else {
    checked.value = [...checked.value, model]
    if (!defaultModel.value) defaultModel.value = model
  }
}

function setDefault(model: string) {
  if (props.busy) return
  if (!checked.value.includes(model)) checked.value = [...checked.value, model]
  defaultModel.value = model
}

function selectVisibleAll() {
  if (!isMulti.value || props.busy) return
  const merged = new Set([...checked.value, ...filteredModels.value])
  checked.value = [...merged]
  if (!defaultModel.value) defaultModel.value = checked.value[0] ?? null
}

function clearChecked() {
  if (props.busy) return
  checked.value = []
  defaultModel.value = null
}

function hostLabel(url: string) {
  try { return new URL(url).host } catch { return url }
}

const progressPercent = computed(() => {
  if (!props.progress || !props.progress.total) return 0
  return Math.round((props.progress.done / props.progress.total) * 100)
})
</script>

<template>
  <dialog ref="dialogEl" class="mcp-dialog" aria-labelledby="mcp-title"
    @cancel.prevent="!busy && emit('close')"
    @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
    <header class="mcp-head">
      <div>
        <h2 id="mcp-title">{{ purposeTitle }}</h2>
        <p class="mcp-sub">
          <span class="mcp-endpoint">{{ hostLabel(endpoint) }}</span>
          <span>共获取 {{ catalog.length }} 个模型</span>
        </p>
      </div>
      <span v-if="isMulti" class="ws-badge blue">多选 · 勾即开放</span>
    </header>

    <div class="mcp-toolbar">
      <label class="ws-search mcp-search">
        <UiIcon name="search" />
        <input ref="searchInput" v-model="search" type="text" placeholder="搜索模型 ID 或名称…" :disabled="busy">
      </label>
      <div v-if="isMulti" class="mcp-bulk">
        <button type="button" class="quiet" :disabled="busy || !filteredModels.length" @click="selectVisibleAll">全选当前</button>
        <button type="button" class="quiet" :disabled="busy || !checked.length" @click="onlyChecked = !onlyChecked">{{ onlyChecked ? '显示全部' : `已选 (${checked.length})` }}</button>
        <button type="button" class="quiet" :disabled="busy || !checked.length" @click="clearChecked">清空</button>
      </div>
    </div>

    <div v-if="vendors.length > 2" class="mcp-vendors" role="group" aria-label="按厂商筛选">
      <button v-for="v in vendors" :key="v.name" type="button" class="mcp-vendor-chip"
        :aria-pressed="vendor === v.name" :disabled="busy" @click="vendor = v.name">
        {{ v.name }}<span>{{ v.count }}</span>
      </button>
    </div>

    <div class="mcp-list" role="listbox" :aria-multiselectable="isMulti || undefined">
      <div v-if="!filteredModels.length" class="mcp-empty">没有匹配的模型，请调整关键词或分类筛选。</div>
      <div v-for="model in filteredModels" :key="model" class="mcp-item"
        :class="{ 'is-checked': checked.includes(model), 'is-default': isMulti && defaultModel === model }"
        role="option" :aria-selected="checked.includes(model)" @click="toggleModel(model)">
        <span class="mcp-check" :class="{ 'is-radio': !isMulti, 'is-on': checked.includes(model) }" aria-hidden="true">
          <svg v-if="checked.includes(model)" viewBox="0 0 16 16" fill="none"><path d="m3.5 8.5 3 3 6-6.5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" /></svg>
        </span>
        <div class="mcp-item-main">
          <strong>{{ modelLabel(model) }}</strong>
          <small class="mcp-model-id">{{ model }}</small>
        </div>
        <div class="mcp-item-tags">
          <span v-if="statusBadge(model)" class="ws-badge" :class="statusBadge(model)!.tone">{{ statusBadge(model)!.label }}</span>
          <button v-if="isMulti && checked.includes(model)" type="button" class="mcp-default-btn"
            :class="{ 'is-active': defaultModel === model }" :disabled="busy"
            @click.stop="setDefault(model)">
            {{ defaultModel === model ? '默认' : '设为默认' }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="busy && progress" class="mcp-progress" role="status" aria-live="polite">
      <div class="mcp-progress-head">
        <span>正在验证并保存 {{ progress.done }} / {{ progress.total }}：{{ progress.current }}</span>
        <span>{{ progressPercent }}%</span>
      </div>
      <span class="up-track is-compact"><span class="up-fill is-active" :style="{ width: `${Math.max(4, progressPercent)}%` }"></span></span>
    </div>

    <footer class="mcp-foot">
      <p class="mcp-summary">
        <template v-if="checked.length">
          已选 <strong>{{ checked.length }}</strong> 个模型<template v-if="isMulti && defaultModel"> · 默认：<strong>{{ modelLabel(defaultModel) }}</strong></template>
        </template>
        <template v-else>请至少勾选 1 个模型</template>
      </p>
      <div class="mcp-foot-actions">
        <button type="button" class="secondary" :disabled="busy" @click="emit('close')">取消</button>
        <button type="button" class="primary" :disabled="busy || !checked.length"
          @click="emit('confirm', [...checked], defaultModel)">
          {{ busy ? '正在验证…' : isMulti ? `验证并开放所选（${checked.length}）` : '验证并启用' }}
        </button>
      </div>
    </footer>
  </dialog>
</template>

<style scoped>
.mcp-dialog {
  width: min(calc(100vw - 32px), 700px);
  max-height: min(calc(100dvh - 48px), 720px);
  padding: 22px 24px 18px;
  overflow: hidden;
}
.mcp-dialog[open] {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.mcp-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.mcp-head h2 { margin: 0; font-size: 17px; font-weight: 600; letter-spacing: -.01em; color: var(--text); }
.mcp-sub { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 4px 0 0; font-size: 12px; color: var(--muted); }
.mcp-endpoint { padding: 1px 8px; border-radius: 6px; background: var(--surface2); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; color: var(--text); }
.mcp-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }
.mcp-search { flex: 1 1 240px; min-width: 0; }
.mcp-search input,
.mcp-search input:focus,
.mcp-search input:focus-visible { flex: 1; min-width: 0; height: 34px; min-height: 0; padding: 0; border: 0; background: transparent; outline: none; box-shadow: none; font-size: 13px; color: var(--text); }
.mcp-bulk { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 4px; height: 38px; }
.mcp-bulk button { height: 32px; min-height: 32px; padding: 0 10px; font-size: 12px; border-radius: 8px; }
.mcp-vendors { display: flex; flex-wrap: wrap; gap: 6px; }
.conversation-shell .mcp-vendor-chip {
  min-height: 28px; padding: 3px 10px; border: 1px solid var(--border); border-radius: 999px;
  background: var(--surface2); color: var(--muted); font-size: 12px; gap: 5px;
}
.conversation-shell .mcp-vendor-chip span { font-size: 11px; opacity: .7; font-variant-numeric: tabular-nums; }
.conversation-shell .mcp-vendor-chip[aria-pressed="true"] {
  background: var(--primary); border-color: var(--primary); color: var(--primary-text); font-weight: 500;
}
.mcp-list {
  flex: 1 1 auto; min-height: 180px; max-height: 360px; overflow-y: auto; overscroll-behavior: contain;
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; align-content: start;
  padding: 2px;
}
.mcp-empty { grid-column: 1 / -1; padding: 36px 16px; text-align: center; color: var(--muted); font-size: 13px; }
.mcp-item {
  display: flex; align-items: center; gap: 10px; min-width: 0; padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--border) 82%, transparent); border-radius: 12px;
  background: var(--surface); cursor: pointer; transition: border-color .18s var(--ease), background-color .18s var(--ease), transform .12s var(--ease);
}
.mcp-item:hover { background: var(--surface2); border-color: color-mix(in srgb, var(--primary) 30%, var(--border)); }
.mcp-item:active { transform: scale(.985); }
.mcp-item.is-checked {
  border-color: color-mix(in srgb, var(--primary) 52%, transparent);
  background: color-mix(in srgb, var(--primary-soft) 72%, var(--surface));
}
.mcp-check {
  flex: none; display: inline-grid; place-items: center; width: 18px; height: 18px;
  border: 1.5px solid color-mix(in srgb, var(--muted) 55%, transparent); border-radius: 6px;
  color: var(--primary-text); background: var(--surface); transition: all .18s var(--ease);
}
.mcp-check.is-radio { border-radius: 50%; }
.mcp-check.is-on { background: var(--primary); border-color: var(--primary); }
.mcp-check svg { width: 12px; height: 12px; }
.mcp-item-main { display: grid; gap: 2px; flex: 1; min-width: 0; }
.mcp-item-main strong { font-size: 13px; font-weight: 550; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mcp-model-id { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mcp-item-tags { display: inline-flex; flex: none; align-items: center; gap: 6px; }
.conversation-shell .mcp-default-btn {
  min-height: 24px; padding: 2px 8px; border: 1px solid var(--border); border-radius: 999px;
  background: var(--surface); color: var(--muted); font-size: 11px; white-space: nowrap;
}
.conversation-shell .mcp-default-btn.is-active {
  background: color-mix(in srgb, var(--green) 14%, var(--surface)); border-color: color-mix(in srgb, var(--green) 42%, transparent); color: var(--green); font-weight: 600;
}
.mcp-progress { display: grid; gap: 6px; padding: 10px 12px; border-radius: 10px; background: var(--surface2); }
.mcp-progress-head { display: flex; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.mcp-foot {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
  padding-top: 12px; border-top: 1px solid var(--border);
}
.mcp-summary { margin: 0; font-size: 12.5px; color: var(--muted); }
.mcp-summary strong { color: var(--text); font-weight: 600; }
.mcp-foot-actions { display: flex; align-items: center; gap: 8px; }
@media (max-width: 640px) {
  .mcp-list { grid-template-columns: 1fr; }
  .mcp-dialog { padding: 18px 16px 14px; }
}
</style>
