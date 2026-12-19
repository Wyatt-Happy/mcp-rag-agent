<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import UiIcon from '../../ui/UiIcon.vue'

type ManagementCategory = {
  id: string
  label: string
  icon: string
  description: string
  pages: Array<{ id: string; label: string }>
}

type ConversationItem = {
  id: number
  title: string
  group?: { id: number; name: string }
}

type CommandEntry = {
  id: string
  group: string
  label: string
  subtitle?: string
  icon: string
  keywords: string
  run: () => void
}

const props = defineProps<{
  open: boolean
  role: 'user' | 'admin' | null
  appearance: 'dark' | 'light'
  conversations: ConversationItem[]
  managementCategories: ManagementCategory[]
}>()

const emit = defineEmits<{
  close: []
  newChat: []
  selectSection: [section: 'search' | 'files' | 'graph' | 'groups' | 'notifications' | 'settings' | 'manage']
  selectManagement: [page: string]
  selectConversation: [id: number]
  toggleAppearance: []
  openUpload: []
}>()

const dialog = ref<HTMLDialogElement | null>(null)
const input = ref<HTMLInputElement | null>(null)
const query = ref('')
const activeIndex = ref(0)

const allEntries = computed<CommandEntry[]>(() => {
  const entries: CommandEntry[] = [
    { id: 'act-new', group: '快捷操作', label: '新建对话', subtitle: 'Alt+N', icon: 'chat', keywords: 'new chat 新聊天 新建 对话 提问', run: () => emit('newChat') },
    { id: 'act-upload', group: '快捷操作', label: '上传文件', subtitle: '自动解析与建索引', icon: 'upload', keywords: 'upload 上传 文件 pdf docx', run: () => emit('openUpload') },
    { id: 'act-theme', group: '快捷操作', label: props.appearance === 'dark' ? '切换为浅色外观' : '切换为深色外观', icon: props.appearance === 'dark' ? 'sun' : 'moon', keywords: 'theme dark light 深色 浅色 外观 主题', run: () => emit('toggleAppearance') },
    { id: 'nav-files', group: '工作区', label: '文件', subtitle: '浏览我的文件与处理进度', icon: 'file', keywords: 'files 文件 处理进度 上传', run: () => emit('selectSection', 'files') },
    { id: 'nav-graph', group: '工作区', label: '知识图谱', subtitle: '可视化实体与关联网络', icon: 'graph', keywords: 'graph 知识图谱 图谱 实体', run: () => emit('selectSection', 'graph') },
    { id: 'nav-groups', group: '工作区', label: '项目组', subtitle: '共享资料与成员协作', icon: 'groups', keywords: 'groups 项目组 组 共享', run: () => emit('selectSection', 'groups') },
    { id: 'nav-notif', group: '工作区', label: '通知与提醒', subtitle: '审批结果与系统提醒', icon: 'bell', keywords: 'notifications 通知 提醒 消息', run: () => emit('selectSection', 'notifications') },
    { id: 'nav-settings', group: '工作区', label: '个人设置', subtitle: '外观、改密与二次验证', icon: 'settings', keywords: 'settings 设置 安全 密码 mfa', run: () => emit('selectSection', 'settings') },
  ]

  if (props.role === 'admin') {
    entries.push({
      id: 'nav-manage',
      group: '管理直达',
      label: '管理总览',
      subtitle: '五个管理模块入口',
      icon: 'shield',
      keywords: 'manage admin 管理 总览',
      run: () => emit('selectSection', 'manage'),
    })
    for (const cat of props.managementCategories) {
      for (const page of cat.pages) {
        entries.push({
          id: `mg-${page.id}`,
          group: '管理直达',
          label: page.label,
          subtitle: cat.label,
          icon: cat.icon,
          keywords: `${cat.label} ${page.label} ${page.id} ${cat.description} 管理`,
          run: () => emit('selectManagement', page.id),
        })
      }
    }
  }

  for (const conv of props.conversations.slice(0, 12)) {
    entries.push({
      id: `conv-${conv.id}`,
      group: '最近对话',
      label: conv.title,
      subtitle: conv.group?.name || '个人对话',
      icon: 'chat',
      keywords: `${conv.title} ${conv.group?.name || ''} 对话 历史`,
      run: () => emit('selectConversation', conv.id),
    })
  }

  return entries
})

const filteredEntries = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return allEntries.value
  return allEntries.value.filter(entry =>
    entry.label.toLowerCase().includes(q)
    || (entry.subtitle || '').toLowerCase().includes(q)
    || entry.group.toLowerCase().includes(q)
    || entry.keywords.toLowerCase().includes(q),
  )
})

const groupedEntries = computed(() => {
  const groups = new Map<string, Array<{ entry: CommandEntry; flatIndex: number }>>()
  filteredEntries.value.forEach((entry, flatIndex) => {
    const bucket = groups.get(entry.group) ?? []
    bucket.push({ entry, flatIndex })
    groups.set(entry.group, bucket)
  })
  return [...groups.entries()].map(([title, items]) => ({ title, items }))
})

function close() {
  query.value = ''
  activeIndex.value = 0
  if (dialog.value?.open) dialog.value.close()
  emit('close')
}

const backdrop = dialogBackdrop(close)

function execute(entry: CommandEntry | undefined) {
  if (!entry) return
  close()
  entry.run()
}

function handleKeydown(event: KeyboardEvent) {
  const list = filteredEntries.value
  if (event.key === 'ArrowDown') {
    if (!list.length) return
    event.preventDefault()
    activeIndex.value = (activeIndex.value + 1) % list.length
  } else if (event.key === 'ArrowUp') {
    if (!list.length) return
    event.preventDefault()
    activeIndex.value = (activeIndex.value - 1 + list.length) % list.length
  } else if (event.key === 'Enter') {
    if (event.isComposing || event.keyCode === 229) return
    if (!list.length) return
    event.preventDefault()
    execute(list[activeIndex.value] || list[0])
  } else if (event.key === 'Escape') {
    event.preventDefault()
    close()
  }
}

watch(query, () => {
  activeIndex.value = 0
})

watch(() => props.open, async value => {
  if (value) {
    query.value = ''
    activeIndex.value = 0
    await nextTick()
    if (dialog.value && !dialog.value.open) dialog.value.showModal?.()
    input.value?.focus()
  } else if (dialog.value?.open) {
    dialog.value.close()
  }
})

onBeforeUnmount(() => {
  if (dialog.value?.open) dialog.value.close()
})
</script>

<template>
  <dialog
    v-if="open"
    ref="dialog"
    class="cmdk-dialog"
    aria-label="快速跳转命令面板"
    @cancel.prevent="close"
    @keydown="handleKeydown"
    @pointerdown="backdrop.pointerdown"
    @pointercancel="backdrop.pointercancel"
    @click="backdrop.click"
  >
    <div class="cmdk-search-row">
      <UiIcon name="search" class="cmdk-search-icon" />
      <input
        ref="input"
        v-model="query"
        type="text"
        maxlength="120"
        class="cmdk-input"
        aria-label="搜索页面、操作或对话"
        placeholder="搜索页面、管理功能、快捷操作或最近对话…"
      >
      <kbd class="cmdk-esc">Esc</kbd>
    </div>

    <div class="cmdk-body" role="listbox" aria-label="匹配结果">
      <p v-if="!filteredEntries.length" class="cmdk-empty">没有找到与「{{ query.trim() }}」匹配的项</p>
      <section v-for="section in groupedEntries" :key="section.title" class="cmdk-group">
        <h3 class="cmdk-group-title">{{ section.title }}</h3>
        <button
          v-for="item in section.items"
          :key="item.entry.id"
          type="button"
          class="cmdk-item"
          role="option"
          :aria-selected="activeIndex === item.flatIndex"
          :class="{ 'is-active': activeIndex === item.flatIndex }"
          @mouseenter="activeIndex = item.flatIndex"
          @click="execute(item.entry)"
        >
          <span class="cmdk-item-icon" aria-hidden="true"><UiIcon :name="item.entry.icon" /></span>
          <span class="cmdk-item-copy">
            <strong>{{ item.entry.label }}</strong>
            <small v-if="item.entry.subtitle">{{ item.entry.subtitle }}</small>
          </span>
          <UiIcon name="right" class="cmdk-item-arrow" />
        </button>
      </section>
    </div>

    <footer class="cmdk-footer">
      <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
      <span><kbd>Enter</kbd> 跳转</span>
      <span><kbd>Esc</kbd> 收起</span>
    </footer>
  </dialog>
</template>

<style scoped>
.cmdk-dialog {
  width: min(94vw, 560px);
  max-width: 94vw;
  max-height: min(78dvh, 560px);
  margin: min(12vh, 96px) auto auto;
  padding: 0;
  overflow: hidden;
  border: 1px solid color-mix(in srgb, var(--border) 92%, transparent);
  border-radius: 20px;
  background: var(--mra-glass-strong, var(--surface));
  color: var(--text);
  backdrop-filter: blur(28px) saturate(1.5);
  -webkit-backdrop-filter: blur(28px) saturate(1.5);
  box-shadow: var(--mra-shadow-dialog);
}
:root[data-mra-appearance="dark"] .cmdk-dialog {
  background: rgba(20, 24, 32, 0.92);
  border-color: rgba(255, 255, 255, 0.13);
}
.cmdk-dialog[open] {
  display: flex;
  flex-direction: column;
  animation: cmdk-in 190ms cubic-bezier(0.16, 1, 0.3, 1);
}
.cmdk-dialog::backdrop {
  background: rgba(12, 16, 24, 0.28);
  backdrop-filter: blur(6px);
  -webkit-backdrop-filter: blur(6px);
}

.cmdk-search-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--border);
}
.cmdk-search-icon {
  width: 18px;
  height: 18px;
  flex: none;
  color: var(--muted);
}
.cmdk-input,
.cmdk-input:focus {
  flex: 1;
  min-width: 0;
  height: 30px;
  min-height: 30px;
  padding: 0;
  border: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  outline: none !important;
  font-size: 15px;
  color: var(--text);
}
.cmdk-input::placeholder {
  color: var(--muted);
  opacity: 0.72;
}
.cmdk-esc {
  flex: none;
  padding: 2px 7px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface2);
  color: var(--muted);
  font: 600 10.5px/1.4 ui-monospace, SFMono-Regular, Menlo, monospace;
}

.cmdk-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 10px 12px;
  scrollbar-width: thin;
}
.cmdk-empty {
  margin: 0;
  padding: 36px 16px;
  text-align: center;
  font-size: 13px;
  color: var(--muted);
}
.cmdk-group + .cmdk-group {
  margin-top: 10px;
}
.cmdk-group-title {
  margin: 0 0 4px;
  padding: 4px 10px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--muted);
}
.cmdk-item {
  display: flex;
  align-items: center;
  justify-content: flex-start;
  gap: 11px;
  width: 100%;
  min-height: 44px;
  padding: 7px 10px;
  border: 0;
  border-radius: 11px;
  background: transparent;
  color: var(--text);
  text-align: left;
  cursor: pointer;
  transition: background-color 140ms ease, color 140ms ease;
}
.cmdk-item:hover,
.cmdk-item.is-active {
  background: var(--primary-soft);
  color: var(--primary);
}
.cmdk-item-icon {
  display: inline-grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex: none;
  border-radius: 9px;
  background: var(--surface2);
  color: var(--muted);
  transition: background-color 140ms ease, color 140ms ease;
}
.cmdk-item.is-active .cmdk-item-icon {
  background: color-mix(in srgb, var(--primary) 16%, transparent);
  color: var(--primary);
}
.cmdk-item-icon :deep(.ws-icon) {
  width: 15px;
  height: 15px;
}
.cmdk-item-copy {
  display: grid;
  flex: 1;
  min-width: 0;
  line-height: 1.35;
}
.cmdk-item-copy strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13.5px;
  font-weight: 550;
}
.cmdk-item-copy small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
  color: var(--muted);
}
.cmdk-item-arrow {
  width: 14px;
  height: 14px;
  flex: none;
  opacity: 0;
  transition: opacity 140ms ease, transform 140ms ease;
}
.cmdk-item.is-active .cmdk-item-arrow {
  opacity: 0.85;
  transform: translateX(2px);
}

.cmdk-footer {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 9px 16px;
  border-top: 1px solid var(--border);
  background: color-mix(in srgb, var(--surface2) 55%, transparent);
  font-size: 11.5px;
  color: var(--muted);
}
.cmdk-footer span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.cmdk-footer kbd {
  padding: 1px 5px;
  border: 1px solid var(--border);
  border-radius: 5px;
  background: var(--surface);
  font: 600 10px/1.35 ui-monospace, SFMono-Regular, Menlo, monospace;
  color: var(--text);
}

@keyframes cmdk-in {
  from { opacity: 0; transform: translateY(-10px) scale(0.975); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}

@media (prefers-reduced-motion: reduce) {
  .cmdk-dialog[open] { animation: none; }
}
</style>
