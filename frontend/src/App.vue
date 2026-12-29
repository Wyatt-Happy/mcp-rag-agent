<script lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import {
  clearStoredDrafts, draftsStorageKey, readStoredDrafts, sessionKeyFor, writeStoredDrafts,
} from './features/conversation/useConversationSessions'
import type { BackgroundRunEntry, ConversationSessionSnapshot, SessionKey } from './features/conversation/useConversationSessions'
import { canAccessWorkspaceRoute, formatWorkspaceRoute, parseWorkspaceRoute } from './features/workspace/useWorkspaceRouter'
import type { WorkspaceRouteTarget } from './features/workspace/useWorkspaceRouter'
import type { ActiveUploadSummary } from './features/uploads/uploadProgress'
import FileWorkspace from './features/documents/FileWorkspace.vue'
import GroupWorkspace from './features/documents/GroupWorkspace.vue'
import AutomaticUploadDialog from './features/uploads/AutomaticUploadDialog.vue'
const DocumentWorkbench = defineAsyncComponent(() => import('./features/documents/DocumentWorkbench.vue'))
const UploadWorkbench = defineAsyncComponent(() => import('./features/uploads/UploadWorkbench.vue'))
const EvidenceFeedbackWorkbench = defineAsyncComponent(() => import('./features/reviews/EvidenceFeedbackWorkbench.vue'))
const GraphCandidateWorkbench = defineAsyncComponent(() => import('./features/knowledgeGraph/GraphCandidateWorkbench.vue'))
const KnowledgeGraphWorkspace = defineAsyncComponent(() => import('./features/knowledgeGraph/KnowledgeGraphWorkspace.vue'))
import { clearKnowledgeGraphCache, prefetchKnowledgeGraph } from './features/knowledgeGraph/useKnowledgeGraph'
const GraphSyncAdministration = defineAsyncComponent(() => import('./features/knowledgeGraph/GraphSyncAdministration.vue'))
const ResourcePressureAdministration = defineAsyncComponent(() => import('./features/operations/ResourcePressureAdministration.vue'))
const EntityMergeWorkbench = defineAsyncComponent(() => import('./features/knowledgeGraph/EntityMergeWorkbench.vue'))
const RuntimeWorkbench = defineAsyncComponent(() => import('./features/operations/RuntimeWorkbench.vue'))
import ModelConfigurationWorkbench from './features/models/ModelConfigurationWorkbench.vue'
const ProjectAccessWorkbench = defineAsyncComponent(() => import('./features/access/ProjectAccessWorkbench.vue'))
const EvidenceWorkflowWorkbench = defineAsyncComponent(() => import('./features/agents/EvidenceWorkflowWorkbench.vue'))
import ConversationMessageViewport from './features/conversation/ConversationMessageViewport.vue'
import ConversationPreviewLayout from './features/conversation/ConversationPreviewLayout.vue'
import StreamedAnswerText from './features/conversation/StreamedAnswerText.vue'
import LiveAnswerText from './features/conversation/LiveAnswerText.vue'
import InlineCitedAnswer from './features/conversation/InlineCitedAnswer.vue'
import TurnTaskChecklist from './features/conversation/TurnTaskChecklist.vue'
import { applyTurnTask, validTurnTask, validTurnTasks, validTaskId } from './features/conversation/turnTasks'
import type { TurnTask } from './features/conversation/turnTasks'
import LoadingPulse from './ui/LoadingPulse.vue'
import ConversationGroupPicker from './features/conversation/ConversationGroupPicker.vue'
import BrandSymbol from './ui/BrandSymbol.vue'
const LocalScreeningSummary = defineAsyncComponent(() => import('./features/documents/LocalScreeningSummary.vue'))
import DocumentPreviewPanel from './features/documents/DocumentPreviewPanel.vue'
import SelfPasswordChange from './features/identity/SelfPasswordChange.vue'
import InstallationStartup from './features/identity/InstallationStartup.vue'
import ForcedPasswordChange from './features/identity/ForcedPasswordChange.vue'
import SelfMfaSettings from './features/identity/SelfMfaSettings.vue'
import WorkspaceInbox from './features/identity/WorkspaceInbox.vue'
import ManagementWorkspace from './features/administration/ManagementWorkspace.vue'
import BackupAdministration from './features/administration/BackupAdministration.vue'
import ConversationProjectSidebar from './features/conversation/ConversationProjectSidebar.vue'
import ConversationModelPicker from './features/conversation/ConversationModelPicker.vue'
import BusinessSkillAdministration from './features/agents/BusinessSkillAdministration.vue'
import ConversationRunArtifacts from './features/conversation/ConversationRunArtifacts.vue'
import ConversationClarification from './features/conversation/ConversationClarification.vue'
import {
  isConversationStepEvent, isConversationComparison, isConversationClarification,
  isClarificationAnswerReceipt, isConversationReasoningEvent, isConversationRunArtifacts,
  isBusinessToolEvent, isBusinessRefreshEvent, isConversationActivityEvent,
  businessToolToActivity, businessRefreshToActivity, hasBusinessOnlyReceipt, ACTIVITY_GROUP_LIMIT,
  belongsToTurn, normalizeRunArtifacts, partitionTurnArtifacts,
  computeConversationCollapsePlan, resolveSummarySectionTaskId,
} from './features/conversation/conversationArtifacts'
import type {
  ConversationActivity, ConversationStep, ConversationStepEvent, ConversationComparison,
  ConversationClarification as ConversationClarificationRequest, ClarificationAnswerReceipt,
  ConversationReasoningEvent, ConversationArtifacts, TurnCollapsePlanEntry,
} from './features/conversation/conversationArtifacts'
import { isConversationProject, isConversationScopeMetadata } from './features/conversation/projectScopes'
import type { ConversationProject, ConversationScopeMetadata, ConversationSelection, WorkspaceGroupCandidate } from './features/conversation/projectScopes'
import { useDocumentPreview } from './features/documents/useDocumentPreview'
import { accessFailureMessage } from './features/access/accessErrors'
import LoginExperience from './features/identity/LoginExperience.vue'
const LoginMeteorTransition = defineAsyncComponent(() => import('./features/identity/LoginMeteorTransition.vue'))
import BrandMark from './features/identity/BrandMark.vue'
import { dialogBackdrop, makeClosingOverlayInert } from './dialogBackdrop'
import UiIcon from './ui/UiIcon.vue'
const WebSearchAdministration = defineAsyncComponent(() => import('./features/models/WebSearchAdministration.vue'))
import { navIndicator, tabSlider, cardTilt } from './ui/motionDirectives'
import ToastHost from './ui/ToastHost.vue'
import { clearToasts, pushToast } from './ui/useToast'
import WorkspaceCommandPalette from './features/workspace/WorkspaceCommandPalette.vue'

type ThemePaletteId = 'glacier' | 'nebula' | 'obsidian' | 'aurora' | 'sakura' | 'champagne'
const themePalettes: Array<{ id: ThemePaletteId; label: string; desc: string; swatch: string; dot: string }> = [
  { id: 'glacier', label: '冰川液态蓝', desc: '极净雪白 · 晴空冰蓝', swatch: 'linear-gradient(135deg, #e0f2fe 0%, #0071e3 100%)', dot: 'linear-gradient(135deg, #60a5fa, #0071e3)' },
  { id: 'nebula', label: '星云极夜紫', desc: '冷云微紫 · 电光靛紫', swatch: 'linear-gradient(135deg, #e0e7ff 0%, #5b5ce6 55%, #a855f7 100%)', dot: 'linear-gradient(135deg, #818cf8, #5b5ce6)' },
  { id: 'obsidian', label: '纯白曜石银', desc: '极简雾银 · 曜石墨黑', swatch: 'linear-gradient(135deg, #f4f4f5 0%, #71717a 52%, #18181b 100%)', dot: 'linear-gradient(135deg, #71717a, #18181b)' },
  { id: 'aurora', label: '极光翡翠青', desc: '冰雾水青 · 翡翠碧青', swatch: 'linear-gradient(135deg, #ccfbf1 0%, #0d9488 60%, #0284c7 100%)', dot: 'linear-gradient(135deg, #2dd4bf, #0d9488)' },
  { id: 'sakura', label: '晨雾樱绯粉', desc: '珍珠柔白 · 绯樱玫瑰', swatch: 'linear-gradient(135deg, #fce7f3 0%, #ec4899 58%, #db2777 100%)', dot: 'linear-gradient(135deg, #f472b6, #db2777)' },
  { id: 'champagne', label: '净白星夜金', desc: '纯净冷白 · 鎏光香槟金', swatch: 'linear-gradient(135deg, #fef3c7 0%, #d4a656 58%, #9a6e1f 100%)', dot: 'linear-gradient(135deg, #e2be76, #b8862d)' },
]

const managementSections = [
  { id: 'logs', label: '日志' },
  { id: 'assignments', label: '文件分配' }, { id: 'models', label: '模型配置' },
  { id: 'users', label: '用户与权限管理' }, { id: 'groups', label: '全部组管理' },
  { id: 'backups', label: '容灾与备份' },
  { id: 'business-skills', label: '业务模板' }, { id: 'graph', label: '图谱同步' },
  { id: 'pressure', label: '资源保护' }, { id: 'originals', label: '全部原件' }, { id: 'web-search', label: '联网搜索' },
]
// Prototype grouping: five admin categories, each with local tabs over the pages above.
const managementCategories = [
  { id: 'files', label: '全部文件管理', icon: 'folder', description: '管理原件与文件分配。',
    pages: [{ id: 'originals', label: '全部原件' }, { id: 'assignments', label: '文件分配' }] },
  { id: 'groups', label: '组管理', icon: 'groups', description: '管理成员与共享文件。',
    pages: [{ id: 'groups', label: '组目录' }] },
  { id: 'users', label: '用户管理', icon: 'user', description: '维护账号状态与创建组资格。', pages: [{ id: 'users', label: '用户' }] },
  { id: 'models', label: '模型管理', icon: 'server', description: '配置五类模型、业务模板与联网搜索。',
    pages: [{ id: 'models', label: '模型连接' }, { id: 'business-skills', label: '业务模板' }, { id: 'web-search', label: '联网搜索' }] },
  { id: 'operations', label: '系统运维', icon: 'activity', description: '查看日志、备份、图谱同步与资源保护。',
    pages: [{ id: 'logs', label: '日志' }, { id: 'backups', label: '容灾与备份' }, { id: 'graph', label: '图谱同步' }, { id: 'pressure', label: '资源保护' }] },
]
const appearanceChoices = [{ id: 'light', label: '浅色' }, { id: 'dark', label: '深色' }, { id: 'system', label: '跟随系统' }]
const chatPrompts = [
  { label: '梳理一份资料', icon: 'sparkles', tone: 'gold', desc: '提炼结构化核心要点', text: '请梳理这份资料的要点：' },
  { label: '寻找问题的依据', icon: 'search', tone: 'blue', desc: '定位条款与原文出处', text: '请找出以下问题的依据：' },
  { label: '对比不同文件', icon: 'layers', tone: 'indigo', desc: '交叉核对差异与冲突', text: '请对比以下文件的差异：' },
  { label: '核查指标与风险', icon: 'shield', tone: 'green', desc: '归纳关键约束与缺项', text: '请核查相关要求、关键指标与缺失依据：' },
]
const sectionTitles: Record<string, string> = {
  search: '新聊天', files: '文件', graph: '知识图谱', groups: '项目组', manage: '管理',
  settings: '个人设置', notifications: '通知与提醒',
}

const sections = [
  { id: 'workspace', label: '工作区' },
  { id: 'search', label: '检索问答' },
  { id: 'evidence-workflow', label: '证据对照' },
  { id: 'documents', label: '文件与版本' },
  { id: 'uploads', label: '上传任务' },
  { id: 'access', label: '知识库权限' },
  { id: 'entities', label: '实体与别名' },
  { id: 'reviews', label: '审核队列' },
  { id: 'operations', label: '运行状态' },
  { id: 'models', label: '模型配置' },
]
const runStatusLabels: Record<string, string> = {
  idle: '就绪', creating: '正在创建', queued: '排队中', retrieving: '正在检索证据',
  answering: '正在生成回答', completed: '已完成', cancelled: '已取消', failed: '失败',
  disconnected: '连接中断', unknown: '状态未知', running: '运行中', pending: '等待处理',
  awaiting_input: '等待您补充',
}
const conversationActivityHeaders = { 'X-MCP-Conversation-Activities': '1' }

export default { components: { DocumentWorkbench, FileWorkspace, GroupWorkspace, UploadWorkbench, AutomaticUploadDialog, SelfPasswordChange, InstallationStartup, ForcedPasswordChange, SelfMfaSettings, WorkspaceInbox, ManagementWorkspace, BackupAdministration, ConversationProjectSidebar, ConversationModelPicker, ConversationRunArtifacts, ConversationClarification, EvidenceFeedbackWorkbench, GraphCandidateWorkbench, KnowledgeGraphWorkspace, GraphSyncAdministration, ResourcePressureAdministration, EntityMergeWorkbench, RuntimeWorkbench, ModelConfigurationWorkbench, ProjectAccessWorkbench, EvidenceWorkflowWorkbench, BusinessSkillAdministration, ConversationMessageViewport, ConversationPreviewLayout, StreamedAnswerText, LiveAnswerText, InlineCitedAnswer, TurnTaskChecklist, LoadingPulse, ConversationGroupPicker, BrandSymbol, LocalScreeningSummary, DocumentPreviewPanel, LoginExperience, LoginMeteorTransition, BrandMark, UiIcon, WebSearchAdministration, ToastHost, WorkspaceCommandPalette }, directives: { navIndicator, tabSlider, cardTilt }, setup() {
  const activeSection = ref('workspace')
  const managementPage = ref('')
  let managementReturnSection = 'search'
  const query = ref('')
  const standardAsOf = ref('')
  const standardProjectBasis = ref(false)
  const standardRegion = ref('')
  const standardPurpose = ref('')
  const results = ref<any[]>([])
  const searchNotice = ref('')
  const searchPending = ref(false)
  const libraries = ref<any[]>([])
  const libraryId = ref('')
  const answer = ref('')
  const answerInitialVisibleChars = ref(0)
  const answerStream = { text: answer, initialVisibleChars: answerInitialVisibleChars }
  const hasAnswer = computed(() => answer.value.length > 0)
  const citations = ref<any[]>([])
  const runTasks = ref<TurnTask[]>([])
  const taskStreams = new Map<number, { text: ReturnType<typeof ref<string>>; initialVisibleChars: ReturnType<typeof ref<number>> }>()
  function taskStream(task: TurnTask) {
    let stream = taskStreams.get(task.task_id)
    if (!stream) {
      stream = { text: ref(task.answer || ''), initialVisibleChars: ref((task.answer || '').length) }
      taskStreams.set(task.task_id, stream)
    }
    return stream
  }
  function restoreTasks(tasks: TurnTask[] = [], preserveLive = false) {
    if (!preserveLive) taskStreams.clear()
    const previous = preserveLive ? runTasks.value : []
    runTasks.value = tasks.map(task => {
      const live = previous.find(item => item.task_id === task.task_id && item.status === 'running'
        && item.title === task.title && item.question === task.question)
      // A running status snapshot omits citations already received by SSE.
      // Retain that same task's binding; its preview still rechecks access.
      return { ...task, ...(task.status === 'running' && task.citations === undefined && live?.citations
        ? { citations: live.citations } : {}) }
    })
    for (const task of tasks) {
      const stream = taskStream(task)
      if (task.status === 'completed' || task.status === 'awaiting_input') stream.text.value = task.answer || ''
    }
  }
  function updateTaskAnswerText() {
    answer.value = runTasks.value.map(task => taskStream(task).text.value).filter(Boolean).join('\n\n')
  }
  function receiveTask(task: TurnTask) {
    const next = applyTurnTask(runTasks.value, task)
    if (!next) return false
    if (task.restart) {
      taskStreams.delete(task.task_id)
      runSteps.value = runSteps.value.filter(step => step.task_id !== task.task_id)
      runActivities.value = runActivities.value.filter(item => item.task_id !== task.task_id)
    }
    runTasks.value = next
    if (task.status === 'completed' || task.status === 'awaiting_input') taskStream(task).text.value = task.answer || ''
    if (task.status === 'awaiting_input' || task.restart || task.status === 'completed' && runTasks.value.length === 1) {
      updateTaskAnswerText()
      if (task.restart && runTasks.value.length === 1) answerInitialVisibleChars.value = 0
    }
    return true
  }
  const taskReplies = computed(() => runTasks.value.map(task => ({ ...task, stream: taskStream(task) })))
  const timelineHasAnswer = computed(() => {
    const active = taskReplies.value.length > 1 ? taskReplies.value.find(task => task.status === 'running') : undefined
    return Boolean((active ? active.stream.text.value : answer.value).trim())
  })
  const workspaceBroadcastChannel = ref<BroadcastChannel | null>(null)
  function initBroadcastChannel() {
    workspaceBroadcastChannel.value?.close()
    workspaceBroadcastChannel.value = null
    const BrowserBroadcastChannel = (window as unknown as { BroadcastChannel?: typeof BroadcastChannel }).BroadcastChannel
    if (conversationMode.value !== 'auto' || !positiveId(authenticatedUserId.value)
        || typeof BrowserBroadcastChannel !== 'function') return
    try {
      const channel = new BrowserBroadcastChannel(`mra-workspace-sessions-${authenticatedUserId.value}`)
      channel.onmessage = (event) => {
        if (event.data?.type === 'sidebar-sync' && conversationMode.value === 'auto' && isAuthenticated.value) {
          void loadSidebar()
        }
      }
      ;(channel as { unref?: () => void }).unref?.()
      workspaceBroadcastChannel.value = channel
    } catch { /* Unavailable BroadcastChannel never interrupts single-tab behavior. */ }
  }
  function notifyBroadcastSidebar() {
    try { workspaceBroadcastChannel.value?.postMessage({ type: 'sidebar-sync' }) } catch { /* ignore */ }
  }
  const routeSyncReady = ref(false)
  let suppressRoutePush = false
  function currentRouteTarget(): WorkspaceRouteTarget {
    if (activeSection.value === 'manage') return { kind: 'manage', page: managementPage.value }
    if (['files', 'graph', 'groups', 'notifications', 'settings'].includes(activeSection.value)) {
      return { kind: 'section', section: activeSection.value as 'files' | 'graph' | 'groups' | 'notifications' | 'settings' }
    }
    return { kind: 'chat', conversationId: conversationId.value }
  }
  function syncBrowserRoute(replace = false) {
    if (!routeSyncReady.value || suppressRoutePush || conversationMode.value !== 'auto' || !isAuthenticated.value
        || mustChangePassword.value !== false || installationStatus.value !== 'initialized') return
    const targetPath = formatWorkspaceRoute(currentRouteTarget())
    try {
      if (window.location.pathname === targetPath) return
      const method = replace ? 'replaceState' : 'pushState'
      const fn = (window.history as History | undefined)?.[method]
      if (typeof fn === 'function') fn.call(window.history, window.history.state, '', `${targetPath}${window.location.search || ''}`)
    } catch { /* History unavailable or blocked in restricted context. */ }
  }
  async function applyBrowserRoute(pathname: string) {
    if (conversationMode.value !== 'auto' || !isAuthenticated.value || mustChangePassword.value !== false) return
    const parsed = parseWorkspaceRoute(pathname)
    if (!parsed || !canAccessWorkspaceRoute(parsed, authenticatedRole.value)) {
      suppressRoutePush = true
      try {
        activeSection.value = 'search'
        if (conversationId.value !== null) newConversation()
      } finally { suppressRoutePush = false }
      syncBrowserRoute(true)
      return
    }
    suppressRoutePush = true
    try {
      if (parsed.kind === 'section') {
        selectWorkspaceSection(parsed.section)
      } else if (parsed.kind === 'manage') {
        selectWorkspaceSection('manage')
        if (parsed.page && managementSections.some(item => item.id === parsed.page)) managementPage.value = parsed.page
      } else if (parsed.conversationId === null) {
        newConversation()
      } else if (conversationId.value !== parsed.conversationId || activeSection.value !== 'search') {
        await loadAutomaticHistory(parsed.conversationId, null)
      }
    } finally { suppressRoutePush = false }
  }
  function handlePopState() {
    if (conversationMode.value !== 'auto' || !isAuthenticated.value) return
    void applyBrowserRoute(window.location.pathname || '/')
  }
  let visibilityBound = false
  function bindWorkspaceListeners() {
    if (visibilityBound || conversationMode.value !== 'auto' || !isAuthenticated.value) return
    visibilityBound = true
    document.addEventListener('visibilitychange', onWorkspaceVisibilityChange)
    window.addEventListener('popstate', handlePopState)
    window.addEventListener('keydown', handleGlobalShortcut)
  }
  function unbindWorkspaceListeners() {
    if (!visibilityBound) return
    visibilityBound = false
    document.removeEventListener('visibilitychange', onWorkspaceVisibilityChange)
    window.removeEventListener('popstate', handlePopState)
    window.removeEventListener('keydown', handleGlobalShortcut)
  }

  const unreadNotification = ref(false)
  let unreadPollTimer: ReturnType<typeof setTimeout> | null = null
  let lastUnreadCheckAt = 0
  let unreadCheckRequest = 0
  function isLiveHttpPage() {
    try { return typeof window.location?.protocol === 'string' && window.location.protocol.startsWith('http') && window.location.hostname !== 'localhost' }
    catch { return false }
  }
  async function checkUnreadNotifications(force = false) {
    if (!isAuthenticated.value || conversationMode.value !== 'auto' || !positiveId(authenticatedUserId.value)) return
    if (!force && !isLiveHttpPage()) return
    const now = Date.now()
    if (!force && now - lastUnreadCheckAt < 55_000) return
    lastUnreadCheckAt = now
    const reqId = ++unreadCheckRequest, session = sessionEpoch, owner = authenticatedUserId.value
    try {
      const response = await fetch('/api/identity/notifications/?limit=1&offset=0&unread=true',
        { credentials: 'same-origin', cache: 'no-store' })
      if (reqId !== unreadCheckRequest || session !== sessionEpoch || owner !== authenticatedUserId.value) return
      if (!response.ok) return
      const data = await response.json()
      if (reqId !== unreadCheckRequest || session !== sessionEpoch || owner !== authenticatedUserId.value) return
      unreadNotification.value = Array.isArray(data?.results) && data.results.length > 0
    } catch { /* Notification dot check never interrupts active work. */ }
  }
  function onNotificationsUnreadChanged(hasUnread: boolean) {
    unreadNotification.value = hasUnread
  }
  function onWorkspaceVisibilityChange() {
    if (!document.hidden && isAuthenticated.value && conversationMode.value === 'auto') {
      void checkUnreadNotifications(false)
      if (isLiveHttpPage()) {
        clearGraphPrefetchTimer()
        const prefetchOwner = authenticatedUserId.value
        graphPrefetchTimer = setTimeout(() => {
          graphPrefetchTimer = null
          if (session === sessionEpoch && isAuthenticated.value && authenticatedUserId.value === prefetchOwner && conversationMode.value === 'auto') {
            prefetchKnowledgeGraph(prefetchOwner)
          }
        }, 1200)
        ;(graphPrefetchTimer as { unref?: () => void } | null)?.unref?.()
      }
      if (hasBackgroundRuns()) scheduleBackgroundPoll(250)
    }
  }

  const sidebarFilter = ref('')
  const sidebarFilterInput = ref<HTMLInputElement | null>(null)
  const sessionPool = new Map<SessionKey, ConversationSessionSnapshot>()
  const backgroundRuns = ref<Record<number, BackgroundRunEntry>>({})
  const unreadCompletedIds = ref<Set<number>>(new Set())
  let backgroundPollTimer: ReturnType<typeof setTimeout> | null = null
  let backgroundPollInFlight = false
  const storedDrafts = new Map<string, string>()

  function persistDraftsToStorage() {
    if (conversationMode.value !== 'auto' || !positiveId(authenticatedUserId.value)) return
    const key = sessionKeyFor(conversationId.value)
    if (query.value) storedDrafts.set(key, query.value)
    else storedDrafts.delete(key)
    writeStoredDrafts(authenticatedUserId.value, Object.fromEntries(storedDrafts))
  }
  function loadDraftsFromStorage() {
    storedDrafts.clear()
    if (conversationMode.value !== 'auto' || !positiveId(authenticatedUserId.value)) return
    const loaded = readStoredDrafts(authenticatedUserId.value)
    for (const [k, v] of Object.entries(loaded)) storedDrafts.set(k, v)
  }
  function hasBackgroundRuns() {
    return Object.keys(backgroundRuns.value).length > 0
  }
  function clearBackgroundPollTimer() {
    if (backgroundPollTimer !== null) {
      clearTimeout(backgroundPollTimer)
      backgroundPollTimer = null
    }
  }
  function scheduleBackgroundPoll(delay = 3_500) {
    clearBackgroundPollTimer()
    if (!hasBackgroundRuns() || conversationMode.value !== 'auto' || !isAuthenticated.value) return
    const session = sessionEpoch, owner = authenticatedUserId.value
    backgroundPollTimer = setTimeout(() => {
      backgroundPollTimer = null
      if (session !== sessionEpoch || owner !== authenticatedUserId.value || conversationMode.value !== 'auto') return
      void pollBackgroundRuns(session, owner)
    }, delay)
    ;(backgroundPollTimer as { unref?: () => void } | null)?.unref?.()
  }
  function markConversationUnread(id: number | null) {
    if (!positiveId(id) || (activeSection.value === 'search' && conversationId.value === id)) return
    const next = new Set(unreadCompletedIds.value)
    next.add(id)
    unreadCompletedIds.value = next
  }
  function clearConversationUnread(id: number | null) {
    if (!positiveId(id) || !unreadCompletedIds.value.has(id)) return
    const next = new Set(unreadCompletedIds.value)
    next.delete(id)
    unreadCompletedIds.value = next
  }
  function conversationBadgeStatus(id: number, fallbackStatus?: string | null): '' | 'running' | 'awaiting' | 'unread' {
    const bg = backgroundRuns.value[id]
    const liveSame = conversationId.value === id && runId.value !== null && !terminalRunStatuses.includes(runStatus.value)
    const status = bg?.status || (liveSame ? runStatus.value : fallbackStatus || '')
    if (status === 'awaiting_input') return 'awaiting'
    if (['creating', 'queued', 'retrieving', 'answering', 'running', 'disconnected', 'unknown'].includes(status)) return 'running'
    if (unreadCompletedIds.value.has(id)) return 'unread'
    return ''
  }
  function snapshotCurrentSession(): ConversationSessionSnapshot {
    const key = sessionKeyFor(conversationId.value)
    const prior = sessionPool.get(key)
    if (historyLoading.value && !runId.value && prior?.runId && !terminalRunStatuses.includes(prior.runStatus)) {
      // Switching away again while history loads must not forget the pending run.
      prior.draftQuery = query.value
      return prior
    }
    // A parked tab retains navigation and user input only. Run data, including
    // tool metadata and unfinished reasoning, requires a fresh authorized read.
    const snap: ConversationSessionSnapshot = {
      key,
      conversationId: conversationId.value,
      hasHistory: historyTurns.value.length > 0 || Boolean(prior?.hasHistory && prior.runId === runId.value),
      currentQuestion: currentQuestion.value,
      runId: runId.value,
      runStatus: runStatus.value,
      selectedGroup: key === 'draft' && selectedGroup.value ? { ...selectedGroup.value } : null,
      selectedProject: key === 'draft' ? selectedProject.value : null,
      draftQuery: query.value,
    }
    sessionPool.set(key, snap)
    return snap
  }
  function parkActiveSessionToBackground() {
    if (conversationMode.value !== 'auto' || !isAuthenticated.value) return
    const snap = snapshotCurrentSession()
    persistDraftsToStorage()
    const activeCid = conversationId.value
    const activeRid = snap.runId
    const activeState = snap.runStatus
    const isLive = positiveId(activeCid) && positiveId(activeRid)
      && (running.value || ['creating', 'queued', 'retrieving', 'answering', 'running', 'disconnected', 'unknown', 'awaiting_input'].includes(activeState))
    closeStream()
    if (isLive) {
      backgroundRuns.value = {
        ...backgroundRuns.value,
        [activeCid!]: {
          conversationId: activeCid!,
          sessionKey: snap.key,
          runId: activeRid!,
          status: activeState,
          lastEvent: lastEvent.value,
        },
      }
      scheduleBackgroundPoll()
    }
  }
  function applySessionSnapshot(snap: ConversationSessionSnapshot) {
    conversationId.value = snap.conversationId
    historyTurns.value = []
    historyCursor.value = null
    historyLoading.value = false
    currentQuestion.value = snap.currentQuestion
    resetConversationScope()
    selectedGroup.value = snap.selectedGroup ? { ...snap.selectedGroup } : null
    selectedProject.value = snap.selectedProject
    query.value = snap.draftQuery
    runId.value = snap.runId
    runStatus.value = snap.runStatus
    running.value = snap.runId !== null && snap.runStatus !== 'awaiting_input'
    recovering.value = false; cancelling.value = false; error.value = ''
    resetRunArtifacts()
    answer.value = ''; citations.value = []
    pendingClarification.value = null; clarificationReply.value = ''; lastClarificationReceipt.value = null
    // The new prefix supplies its own cursor. Without a prefix, replay from zero.
    seenStreamEvents.clear(); lastEvent.value = 0; streamRunId = null; streamReconnectAttempts = 0
  }
  async function pollBackgroundRuns(session: number, owner: number) {
    if (backgroundPollInFlight || session !== sessionEpoch || owner !== authenticatedUserId.value
        || conversationMode.value !== 'auto') return
    backgroundPollInFlight = true
    let sidebarNeedsRefresh = false
    try {
      const entries = Object.values(backgroundRuns.value)
      for (const entry of entries) {
        if (session !== sessionEpoch || owner !== authenticatedUserId.value) return
        // A session can be reopened and parked again while this request is in flight.
        // Even the same run id no longer identifies that earlier cache entry.
        const stillParked = () => entry.conversationId !== null && backgroundRuns.value[entry.conversationId] === entry
        if (!stillParked() || activeSection.value === 'search' && conversationId.value === entry.conversationId) continue
        const forgetParkedRun = () => {
          const next = { ...backgroundRuns.value }
          if (entry.conversationId !== null) delete next[entry.conversationId]
          backgroundRuns.value = next
          sessionPool.delete(entry.sessionKey)
        }
        try {
          const response = await fetch(`/api/conversation/runs/${entry.runId}/`,
            { credentials: 'same-origin', cache: 'no-store', headers: conversationActivityHeaders })
          if (session !== sessionEpoch || owner !== authenticatedUserId.value) return
          if (response.status === 401) { forgetIdentity(); return }
          if (!stillParked()) continue
          if ([403, 404].includes(response.status)) {
            forgetParkedRun()
            continue
          }
          if (!response.ok) continue
          const data = await response.json()
          if (session !== sessionEpoch || owner !== authenticatedUserId.value) return
          if (!stillParked() || !data || data.id !== entry.runId || !serverRunStatuses.includes(data.status)) continue
          if (data.content_available === false || ['queued', 'running'].includes(data.status) && data.stream_prefix === null) {
            forgetParkedRun()
            continue
          }
          if (!validEventCursor(data.last_event_sequence) || data.last_event_sequence < entry.lastEvent
              || data.tasks !== undefined && !validTurnTasks(data.tasks)
              || data.artifacts !== undefined && !isConversationRunArtifacts(data.artifacts, data.tasks?.length)) continue
          const snap = sessionPool.get(entry.sessionKey)
          if (snap?.runId === entry.runId) snap.runStatus = data.status
          if (terminalRunStatuses.includes(data.status)) {
            forgetParkedRun()
            if (data.status === 'completed' && entry.conversationId !== null) markConversationUnread(entry.conversationId)
            sidebarNeedsRefresh = true
          } else {
            backgroundRuns.value = {
              ...backgroundRuns.value,
              ...(entry.conversationId !== null ? {
                [entry.conversationId]: {
                  ...entry,
                  status: data.status,
                  lastEvent: data.last_event_sequence,
                },
              } : {}),
            }
          }
        } catch { /* Transient background polling errors are retried on the next tick. */ }
      }
      if (sidebarNeedsRefresh) {
        notifyBroadcastSidebar()
        void loadSidebar()
      }
    } finally {
      backgroundPollInFlight = false
      if (hasBackgroundRuns() && session === sessionEpoch && owner === authenticatedUserId.value) scheduleBackgroundPoll()
    }
  }
  function clearAllSessions(clearDraftStorage = false) {
    clearBackgroundPollTimer()
    const owner = authenticatedUserId.value
    sessionPool.clear()
    backgroundRuns.value = {}
    unreadCompletedIds.value = new Set()
    storedDrafts.clear()
    if (clearDraftStorage && positiveId(owner)) clearStoredDrafts(owner)
    sidebarFilter.value = ''
    unreadNotification.value = false
    workspaceBroadcastChannel.value?.close()
    workspaceBroadcastChannel.value = null
  }
  const commandPaletteOpen = ref(false)
  function openCommandPalette() {
    if (!isAuthenticated.value || conversationMode.value !== 'auto' || mustChangePassword.value !== false) return
    closeAccountMenu()
    commandPaletteOpen.value = true
  }
  function closeCommandPalette() { commandPaletteOpen.value = false }
  function navigateFromCommandPalette(page: string) {
    if (authenticatedRole.value !== 'admin') return
    if (activeSection.value !== 'manage') selectWorkspaceSection('manage')
    selectManagementPage(page)
  }
  function handleGlobalShortcut(event: KeyboardEvent) {
    if (!isAuthenticated.value || conversationMode.value !== 'auto' || mustChangePassword.value !== false) return
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return
    if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k') {
      event.preventDefault()
      if (viewportWidth.value <= 720) sidebarDrawerOpen.value = true
      if (!workspaceArea.value) selectWorkspaceSection('search')
      recentsCollapsed.value = false
      void nextTick(() => sidebarFilterInput.value?.focus())
    } else if ((event.ctrlKey || event.metaKey) && !event.altKey && (event.key.toLowerCase() === 'p' && !event.shiftKey || event.key.toLowerCase() === 'k' && event.shiftKey)) {
      event.preventDefault()
      commandPaletteOpen.value = !commandPaletteOpen.value
      closeAccountMenu()
    } else if (event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey && event.key.toLowerCase() === 'n') {
      event.preventDefault()
      newConversation()
      void nextTick(() => composerInput.value?.focus())
    }
  }

  const showTaskList = computed(() => runTasks.value.length > 1
    && !(runStatus.value === 'completed' && runTasks.value.every(task => task.status === 'completed')))
  const composerOverlay = ref<HTMLElement | null>(null), composerTail = ref(0)
  let composerObserver: ResizeObserver | null = null
  function measureComposer() {
    composerTail.value = showTaskList.value && composerOverlay.value ? Math.max(0, Math.ceil(composerOverlay.value.getBoundingClientRect().height)) + 24 : 0
  }
  watch([composerOverlay, showTaskList], () => {
    composerObserver?.disconnect(); composerObserver = null
    if (showTaskList.value && composerOverlay.value && typeof ResizeObserver !== 'undefined') {
      composerObserver = new ResizeObserver(measureComposer); composerObserver.observe(composerOverlay.value)
    }
    void nextTick(measureComposer)
  }, { flush: 'post' })
  onBeforeUnmount(() => composerObserver?.disconnect())
  const error = ref('')
  const running = ref(false)
  const recovering = ref(false)
  const cancelling = ref(false)
  const runStatus = ref('idle')
  const businessSkillContext = ref(0)
  const runStatusLabel = computed(() => runStatusLabels[runStatus.value] || runStatus.value || '状态未知')
  // Only states that need the reader's attention get words; progress shows in the steps.
  const attentionStatuses = new Set(['cancelled', 'failed', 'disconnected', 'unknown', 'awaiting_input'])
  function attentionLabel(status: string) { return attentionStatuses.has(status) ? runStatusLabels[status] || status : '' }
  function runFailureLabel(code: unknown) {
    switch (code) {
      case 'model_changed': return '模型已变更，生成中断。请选择可用模型后重新发送。'
      case 'model_response_too_large': return '本次模型输出过长，生成已中断。可以缩小问题范围后重试。'
      case 'model_incomplete_response': return '模型响应提前结束，可以重试。'
      case 'model_upstream_unavailable': return '模型服务暂不可用，请稍后重试。'
      case 'model_invalid_response': return '模型响应格式异常，可以重试。'
      case 'embedding_rebuild_required': return '资料正在等待重新索引，请稍后重试。'
      case 'clarification_expired': return '本轮等待已到期，请重新提问。'
      case 'rerank_source_changed': return '资料或权限已变化，请重新提问。'
      case 'rerank_deadline': return '证据重排超时，请稍后重新提问。'
      case 'rerank_cancelled': return '证据重排已停止，可重新提问。'
      case 'rerank_configuration_changed': return '重排模型已变更，请重新提问。'
      case 'rerank_response_invalid': return '重排模型返回了无效结果，请联系管理员检查模型配置。'
      case 'rerank_upstream_unavailable': return '重排服务暂不可用，请稍后重试或联系管理员。'
      default: return ''
    }
  }
  const runId = ref<number | null>(null)
  const runAnchorId = ref<number | null>(null)
  const runSteps = ref<ConversationStep[]>([])
  const runActivities = ref<ConversationActivity[]>([])
  const liveTrace = computed(() => partitionTurnArtifacts(taskReplies.value, runSteps.value, runActivities.value))
  const traceConnection = ref(0)
  const runComparison = ref<ConversationComparison | null>(null)
  const pendingClarification = ref<ConversationClarificationRequest | null>(null)
  const clarificationTaskTitle = computed(() =>
    runTasks.value.find(task => task.task_id === pendingClarification.value?.task_id)?.title)
  const clarificationReply = ref('')
  const lastClarificationReceipt = ref<ClarificationAnswerReceipt | null>(null)
  function resetRunArtifacts() {
    runAnchorId.value = null
    runSteps.value = []; runActivities.value = []; runComparison.value = null
    answerInitialVisibleChars.value = 0; restoreTasks()
  }
  function restoreRunArtifacts({ steps, comparison, activities }: ConversationArtifacts) {
    runSteps.value = steps; runComparison.value = comparison
    runActivities.value = activities || []
  }
  function settleRunSteps(status: 'completed' | 'failed' | 'cancelled') {
    runSteps.value = runSteps.value.map(step => step.status === 'started'
      ? { ...step, status: status === 'cancelled' ? 'cancelled' : 'failed',
        ...(step.reasoningStatus === 'streaming' ? { reasoningStatus: 'done' as const } : {}) } : step)
    runActivities.value = runActivities.value.map(item => item.status === 'started'
      ? { ...item, status: status === 'cancelled' ? 'cancelled' : 'failed' } : item)
  }
  function applyRunActivity(activity: ConversationActivity) {
    if (!belongsToTurn(activity.task_id, runTasks.value.length)) return false
    const existingIndex = runActivities.value.findIndex(item => item.action_id === activity.action_id)
    const previous = runActivities.value[existingIndex]
    if (previous && (previous.kind !== activity.kind || previous.kind === 'narration'
        || activity.task_id !== undefined && previous.task_id !== activity.task_id)) return false
    const next = { ...previous, ...activity }
    if (existingIndex >= 0) {
      runActivities.value = runActivities.value.map((item, idx) => idx === existingIndex ? next : item)
      return true
    }
    const report = activity.kind === 'narration'
    const group = runActivities.value.filter(item =>
      item.task_id === activity.task_id && (item.kind === 'narration') === report)
    const retained = group.length < ACTIVITY_GROUP_LIMIT ? runActivities.value
      : runActivities.value.filter(item => item !== group[0])
    runActivities.value = [...retained, next]
    return true
  }
  function clearRestrictedTaskArtifacts(tasks: TurnTask[]) {
    const hiddenTasks = new Set(tasks.filter(task => task.status === 'completed' && task.answer === '' && task.citations?.length === 0)
      .map(task => task.task_id))
    if (!hiddenTasks.size) return
    const affectedActions = new Set([...hiddenTasks].map(id => `task:${id}`))
    for (const item of runActivities.value) {
      if (item.task_id === undefined ? item.kind === 'narration' : hiddenTasks.has(item.task_id)) affectedActions.add(item.action_id)
    }
    for (const actionId of affectedActions) {
      for (const item of runActivities.value) {
        if (item.parent_action_id === actionId) affectedActions.add(item.action_id)
      }
    }
    runActivities.value = runActivities.value.filter(item => !affectedActions.has(item.action_id))
    runSteps.value = runSteps.value.filter(step => step.task_id === undefined || !hiddenTasks.has(step.task_id))
    const replyTaskId = lastClarificationReceipt.value?.task_id
    if (replyTaskId === undefined || hiddenTasks.has(replyTaskId)) {
      clarificationReply.value = ''; lastClarificationReceipt.value = null
    }
  }
  function applyRunStep(payload: ConversationStepEvent) {
    if (!belongsToTurn(payload.task_id, runTasks.value.length)) return false
    const previous = runSteps.value.find(step => step.step_id === payload.step_id && step.task_id === payload.task_id)
    if (payload.status === 'started') {
      if (previous || runSteps.value.some(step => step.status === 'started')) return false
      const last = runSteps.value.filter(step => step.task_id === payload.task_id && step.step_id !== 'web_search').at(-1)
      if (payload.step_id === 'web_search') {
        // The planner can consult public sources before or after document evidence.
        if (last?.step_id === 'answer_generation') return false
      } else {
        const order = ['scope_resolution', 'intent', 'retrieval', 'evidence_validation', 'answer_generation']
        // New runs plan first. Historic replays may have confirmed scope first.
        const scopeAfterIntent = last?.step_id === 'intent' && payload.step_id === 'scope_resolution'
        if (last && !scopeAfterIntent && order.indexOf(payload.step_id) <= order.indexOf(last.step_id)) return false
      }
      runSteps.value = [...runSteps.value, { ...payload }]
    } else {
      if (!previous || previous.status !== 'started') return false
      if (previous.reasoningStatus === 'streaming') return false
      runSteps.value = runSteps.value.map(step => step === previous ? { ...previous, ...payload } : step)
    }
    return true
  }
  function applyRunReasoning(payload: ConversationReasoningEvent) {
    const index = runSteps.value.findIndex(step => step.step_id === payload.step_id && step.task_id === payload.task_id)
    const step = runSteps.value[index]
    if (!step || step.status !== 'started' || step.reasoningStatus === 'done'
        || (runTasks.value.length > 0 || payload.task_id !== undefined) && !runTasks.value.some(
          task => task.task_id === payload.task_id && task.status === 'running')) return false
    if (payload.status === 'delta') {
      runSteps.value[index] = { ...step, reasoning: (step.reasoning ?? '') + payload.text, reasoningStatus: 'streaming' }
    } else {
      runSteps.value[index] = { ...step, reasoningStatus: 'done', reasoningElapsedMs: payload.elapsed_ms }
    }
    return true
  }
  watch(runId, () => {
    resetRunArtifacts(); pendingClarification.value = null; clarificationReply.value = ''; lastClarificationReceipt.value = null
  }, { flush: 'sync' })
  watch(runStatus, status => { if (status !== 'awaiting_input') pendingClarification.value = null }, { flush: 'sync' })
  const runPending = computed(() => runId.value !== null
    && !['completed', 'cancelled', 'failed'].includes(runStatus.value))
  const conversationId = ref<number | null>(null)
  const selectedProject = ref<ConversationProject | null>(null)
  const conversationScope = ref<ConversationScopeMetadata | null>(null)
  const projectPickerContext = ref(0)
  const projectSidebarContext = ref(0)
  let scopeRequest = 0
  // Project group for the next new chat; the question then only uses that group's shared files.
  const selectedGroup = ref<{ id: number; name: string } | null>(null)
  const historyConversations = ref<any[]>([])
  const normalizedSidebarFilter = computed(() => sidebarFilter.value.trim().toLowerCase())
  const filteredHistoryConversations = computed(() => {
    const q = normalizedSidebarFilter.value
    if (!q) return historyConversations.value
    return historyConversations.value.filter(item =>
      String(item.title || '').toLowerCase().includes(q)
      || String(item.group?.name || '').toLowerCase().includes(q))
  })
  // Chats started in a project group are listed under that group's name; the rest stay in 最近对话.
  const groupConversationSections = computed(() => {
    const sections = new Map<number, { id: number; name: string; rows: any[] }>()
    for (const item of filteredHistoryConversations.value) {
      if (!item.group) continue
      const section = sections.get(item.group.id) ?? { id: item.group.id, name: item.group.name, rows: [] }
      section.rows.push(item); sections.set(item.group.id, section)
    }
    return [...sections.values()]
  })
  const plainConversations = computed(() => filteredHistoryConversations.value.filter(item => !item.group))
  const historyTurns = ref<any[]>([])
  const historyCursor = ref<number | null>(null)
  const historyLoading = ref(false)
  let historyRequest = 0
  const sidebarCursor = ref<string | null>(null)
  const sidebarLoading = ref(false)
  const recentsCollapsed = ref(false)
  const sidebarLoaded = ref(false)
  const sidebarError = ref('')
  let sidebarRequest = 0
  let createRequest = 0
  const currentQuestion = ref('')
  const deleteTarget = ref<{ id: number, title: string } | null>(null)
  const deletingConversationId = ref<number | null>(null)
  const fadingConversationIds = ref<number[]>([])
  const collapsingConversationIds = ref<number[]>([])
  const deleteError = ref('')
  const deleteDialog = ref<HTMLDialogElement | null>(null)
  const newConversationButton = ref<HTMLButtonElement | null>(null)
  let deleteReturnFocus: HTMLElement | null = null
  let deleteRequest = 0
  let graphPrefetchTimer: ReturnType<typeof setTimeout> | null = null
  const collapseTimers = new Map<number, ReturnType<typeof setTimeout>>()
  function clearCollapseTimers() {
    for (const timer of collapseTimers.values()) clearTimeout(timer)
    collapseTimers.clear()
  }
  function clearGraphPrefetchTimer() {
    if (graphPrefetchTimer !== null) {
      clearTimeout(graphPrefetchTimer)
      graphPrefetchTimer = null
    }
  }
  const lastEvent = ref(0)
  const uploadStatus = ref('')
  const documents = ref<any[]>([])
  const documentOffset = ref(0)
  const documentHasNext = ref(false)
  const documentQuery = ref('')
  const documentStatus = ref('')
  let appliedDocumentQuery = ''
  let appliedDocumentStatus = ''
  const uploadTasks = ref<any[]>([])
  const parsePending = ref<number | null>(null)
  const accessRequests = ref<any[]>([])
  const requestedAction = ref('download')
  const requestingAccess = ref(false)
  const accessStatus = ref('')
  const exportPending = ref(false)
  let exportController: AbortController | null = null
  const accessPage = ref(1)
  const accessHasNext = ref(false)
  const accessHasPrevious = ref(false)
  const entities = ref<any[]>([])
  const entityQuery = ref('')
  const relationType = ref('')
  const entityGraph = ref<any>(null)
  let entityRequest = 0
  const reviews = ref<any[]>([])
  const reviewOffset = ref(0)
  const reviewHasNext = ref(false)
  const health = ref<any>(null)
  const { data: preview, loading: previewLoading, imageLoading: previewImageLoading, error: previewError, open: openPreview, close: closePreview,
    changePage: changePreviewPage, goToPage: jumpPreviewPage, locateRegion: locatePreviewRegion, imageFailed: previewImageFailed } = useDocumentPreview()
  onBeforeUnmount(closePreview)
  const loginUsername = ref('')
  const authenticatedUsername = ref('')
  const authenticatedUserId = ref(0)
  const selectedChatModel = ref<{ profile_id: number; revision: number } | null>(null)
  const chatModelReady = ref(false)
  const chatModelContext = ref(0)
  function resetChatModel() {
    selectedChatModel.value = null; chatModelReady.value = false; chatModelContext.value += 1
  }
  function selectChatModel(choice: { profile_id: number; revision: number } | null) {
    selectedChatModel.value = choice ? { ...choice } : null
  }
  watch(authenticatedUserId, resetChatModel, { flush: 'sync' })
  const mustChangePassword = ref<boolean | null>(null)
  const installationStatus = ref<'uninitialized' | 'initialized' | 'recovery_required' | 'unavailable'>('unavailable')
  const installationCheck = ref(0)
  const mfaEnabled = ref<boolean | null>(null)
  watch(authenticatedUserId, () => { mfaEnabled.value = null }, { flush: 'sync' })
  const authenticatedRole = ref<'user' | 'admin' | null>(null)
  const conversationMode = ref<'auto' | 'single' | null>(null)
  const selfPasswordChange = ref<{ open: (trigger?: HTMLElement | null) => Promise<void> } | null>(null)
  const automaticUploadDialog = ref<{ open: (selected?: File[], trigger?: HTMLElement | null) => Promise<void>
    openForGroup: (group: { id: number; name: string; is_system: boolean }, trigger?: HTMLElement | null) => Promise<void>
    close: () => void } | null>(null)
  const fileWorkspace = ref<{ refresh: () => Promise<void> | void; showProcessing: () => boolean } | null>(null)
  const groupWorkspace = ref<{ restoreAfterPreview: () => void; openInvitation: (code: string) => Promise<void>
    refreshShared: (groupId: number) => void } | null>(null)
  const pendingGroupInvitation = ref('')
  function captureGroupInvitation() {
    if (!window.location.hash.startsWith('#group-invite=')) return
    const fragment = window.location.hash.slice('#group-invite='.length)
    window.history.replaceState(window.history.state, '', `${window.location.pathname}${window.location.search}`)
    pendingGroupInvitation.value = ''
    if (fragment.length > 512) return
    try {
      const code = decodeURIComponent(fragment)
      const match = /^MCP\.([1-9]\d*)\.[A-Za-z0-9_-]{1,256}$/.exec(code)
      if (match && Number.isSafeInteger(Number(match[1]))) pendingGroupInvitation.value = code
    } catch { /* Invalid invitation fragments never become requests. */ }
  }
  captureGroupInvitation()
  window.addEventListener('hashchange', captureGroupInvitation)
  async function reviewGroupInvitation() {
    if (!pendingGroupInvitation.value || !isAuthenticated.value || conversationMode.value !== 'auto') return
    const owner = authenticatedUserId.value, code = pendingGroupInvitation.value
    selectWorkspaceSection('groups')
    await nextTick()
    if (owner !== authenticatedUserId.value || activeSection.value !== 'groups' || pendingGroupInvitation.value !== code || !groupWorkspace.value) return
    await groupWorkspace.value.openInvitation(code)
    if (pendingGroupInvitation.value === code) pendingGroupInvitation.value = ''
  }
  const activeUploads = ref<ActiveUploadSummary[]>([])
  const activeUploadCount = computed(() => activeUploads.value.length)
  function openAutomaticUpload(trigger: HTMLElement | null) { return automaticUploadDialog.value?.open([], trigger) }
  function openUploadQueue(trigger: HTMLElement | null) { return automaticUploadDialog.value?.open([], trigger) }
  function openAskFromUpload() {
    if (conversationMode.value !== 'auto' || !isAuthenticated.value) return
    newConversation()
    void nextTick(() => composerInput.value?.focus())
  }
  function automaticUploadAssigned() { return fileWorkspace.value?.refresh() }
  async function showUploadProgress(owner: number) {
    const upload = automaticUploadDialog.value
    if (!upload || owner !== authenticatedUserId.value || !isAuthenticated.value || conversationMode.value !== 'auto') return
    selectWorkspaceSection('files')
    await nextTick()
    if (owner !== authenticatedUserId.value || upload !== automaticUploadDialog.value || activeSection.value !== 'files') return
    if (fileWorkspace.value?.showProcessing()) upload.close()
  }
  function openGroupUpload(group: WorkspaceGroupCandidate, trigger: HTMLElement | null) {
    if (conversationMode.value !== 'auto' || activeSection.value !== 'groups' || !positiveId(group.id)) return
    return automaticUploadDialog.value?.openForGroup(group, trigger)
  }
  function automaticGroupShared(groupId: number) {
    void fileWorkspace.value?.refresh()
    groupWorkspace.value?.refreshShared(groupId)
  }
  function openSelfPasswordChange(event?: Event) {
    if (conversationMode.value === 'auto' && mfaEnabled.value === null) return
    void selfPasswordChange.value?.open((event?.currentTarget || document.activeElement) as HTMLElement | null)
  }
  function passwordChanged() {
    password.value = ''; loginAfterLogout.value = true; forgetIdentity()
  }
  let identityRequest = 0
  const password = ref('')
  const loginFactor = ref('')
  const loginMfaChallenge = ref<{ expires_at: string } | null>(null)
  function resetLoginChallenge() { loginMfaChallenge.value = null; loginFactor.value = ''; password.value = '' }
  async function securityChanged() {
    const session = sessionEpoch
    try { await syncIdentity(session) }
    catch { if (session === sessionEpoch) { forgetIdentity(); error.value = '安全设置已提交，但当前会话未确认，请重新登录。' } }
  }
  const checkingSession = ref(true)
  const loginAfterLogout = ref(false)
  const signingIn = ref(false)
  const reduceMotion = ref(false)
  const appearance = ref<'dark' | 'light' | 'system'>('light')
  const themePalette = ref<ThemePaletteId>('glacier')
  const paletteMenuOpen = ref(false)
  const paletteMenuRoot = ref<HTMLElement | null>(null)
  const currentPalette = computed(() => themePalettes.find(p => p.id === themePalette.value) || themePalettes[0])
  const systemDark = ref(typeof window.matchMedia === 'function' && window.matchMedia('(prefers-color-scheme: dark)').matches)
  const effectiveAppearance = computed(() => appearance.value === 'system' ? (systemDark.value ? 'dark' : 'light') : appearance.value)
  const sidebarWidth = ref(280)
  const viewportWidth = ref(window.innerWidth)
  const sidebarMaximum = computed(() => Math.max(220, Math.min(420, viewportWidth.value - 326)))
  const sidebarDrawerOpen = ref(false)
  const sidebarToggle = ref<HTMLButtonElement | null>(null)
  const accountMenuOpen = ref(false)
  const accountMenuRoot = ref<HTMLElement | null>(null)
  const accountButton = ref<HTMLButtonElement | null>(null)
  const composerInput = ref<HTMLTextAreaElement | null>(null)
  let restoringWorkspacePreferences = false
  let appearanceExplicit = false
  let sidebarDrag: { pointerId: number, target: HTMLElement, startX: number, startWidth: number,
    userSelect: string, cursor: string } | null = null
  let composerComposing = false
  let composerEndedAt: number | null = null
  let composerEnterHeld = false
  const messageViewportContext = ref(0)
  const messageViewport = ref<InstanceType<typeof ConversationMessageViewport> | null>(null)
  const previewLayout = ref<InstanceType<typeof ConversationPreviewLayout> | null>(null)
  const messageContextKey = computed(() => `${authenticatedUserId.value}:${conversationId.value ?? 'new'}:${messageViewportContext.value}`)
  const copiedAnswerId = ref<string | null>(null)
  const answerCopyError = ref('')
  let answerCopyTimer: ReturnType<typeof setTimeout> | undefined
  let answerCopyGeneration = 0

  function resetAnswerCopy() {
    answerCopyGeneration += 1; clearTimeout(answerCopyTimer); answerCopyTimer = undefined
    copiedAnswerId.value = null; answerCopyError.value = ''
  }
  async function copyAnswer(text: string, id: string) {
    if (!isAuthenticated.value || !text) return
    const generation = ++answerCopyGeneration, owner = authenticatedUserId.value
    clearTimeout(answerCopyTimer); answerCopyTimer = undefined
    copiedAnswerId.value = null; answerCopyError.value = ''
    const current = () => generation === answerCopyGeneration && owner === authenticatedUserId.value && isAuthenticated.value
    try {
      await navigator.clipboard.writeText(text)
      if (!current()) return
      copiedAnswerId.value = id
      pushToast('已复制到剪贴板', 'success', 2000)
      answerCopyTimer = setTimeout(() => { if (current()) copiedAnswerId.value = null }, 2500)
    } catch { if (current()) answerCopyError.value = '复制失败，请选中回答手动复制。' }
  }

  function stopSidebarResize() {
    const drag = sidebarDrag
    if (!drag) return
    sidebarDrag = null
    document.body.style.userSelect = drag.userSelect
    document.body.style.cursor = drag.cursor
    if (drag.target.hasPointerCapture?.(drag.pointerId)) drag.target.releasePointerCapture(drag.pointerId)
  }

  function setSidebarWidth(width: number) {
    sidebarWidth.value = Math.max(220, Math.min(sidebarMaximum.value, Math.round(width)))
  }

  function startSidebarResize(event: PointerEvent) {
    if (event.button !== 0 || !event.isPrimary || viewportWidth.value <= 720 || !isAuthenticated.value) return
    stopSidebarResize()
    const target = event.currentTarget as HTMLElement
    try { target.setPointerCapture(event.pointerId) } catch { return }
    sidebarDrag = { pointerId: event.pointerId, target, startX: event.clientX, startWidth: sidebarWidth.value,
      userSelect: document.body.style.userSelect, cursor: document.body.style.cursor }
    document.body.style.userSelect = 'none'; document.body.style.cursor = 'col-resize'
    event.preventDefault()
  }

  function moveSidebarResize(event: PointerEvent) {
    if (sidebarDrag && event.pointerId === sidebarDrag.pointerId) {
      setSidebarWidth(sidebarDrag.startWidth + event.clientX - sidebarDrag.startX)
    }
  }

  function finishSidebarResize(event: PointerEvent) {
    if (sidebarDrag?.pointerId === event.pointerId) stopSidebarResize()
  }

  function resizeSidebarByKey(event: KeyboardEvent) {
    const width = event.key === 'Home' ? 220 : event.key === 'End' ? sidebarMaximum.value
      : event.key === 'ArrowLeft' ? sidebarWidth.value - 8 : event.key === 'ArrowRight' ? sidebarWidth.value + 8 : null
    if (width === null) return
    event.preventDefault(); setSidebarWidth(width)
  }

  function resizeComposer() {
    const input = composerInput.value
    if (!input) return
    input.style.height = '0px'
    input.style.height = `${input.scrollHeight}px`
  }

  function resizeWorkspace() {
    stopSidebarResize(); viewportWidth.value = window.innerWidth
    setSidebarWidth(sidebarWidth.value); resizeComposer()
    if (viewportWidth.value > 720) sidebarDrawerOpen.value = false
  }

  function resetComposerComposition() { composerComposing = false; composerEndedAt = null; composerEnterHeld = false }
  function blurComposer() { composerComposing = false; composerEnterHeld = false }
  function startComposerComposition() { composerComposing = true }
  function endComposerComposition() { composerComposing = false; composerEndedAt = performance.now() }
  function releaseComposerKey(event: KeyboardEvent) {
    if (event.key === 'Enter' || event.keyCode === 229) composerEnterHeld = false
  }
  function composerPointerDown() { composerEnterHeld = false }
  function composerProtectionActive() { return composerEndedAt !== null && performance.now() - composerEndedAt < 500 }
  function submitComposerForm() {
    if (composerComposing || composerEnterHeld || composerProtectionActive()) return
    void ask()
  }
  function sendComposerButton() { composerEnterHeld = false; void ask() }
  function submitComposerKey(event: KeyboardEvent) {
    if (event.key !== 'Enter') return
    const held = composerEnterHeld; composerEnterHeld = true
    if (composerComposing || event.isComposing || event.keyCode === 229) return
    if (event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return
    event.preventDefault()
    if (!event.repeat && !held && !composerProtectionActive()) void ask()
  }

  function closeAccountMenu(restoreFocus = false) {
    accountMenuOpen.value = false
    if (restoreFocus) void nextTick(() => accountButton.value?.focus())
  }
  function toggleAccountMenu() {
    if (!isAuthenticated.value) return
    accountMenuOpen.value = !accountMenuOpen.value
    if (accountMenuOpen.value) void nextTick(() => accountMenuRoot.value?.querySelector<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')?.focus())
  }
  function accountMenuKey(event: KeyboardEvent) {
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
    const items = Array.from(accountMenuRoot.value?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)') || [])
    if (!items.length) return
    const index = items.indexOf(document.activeElement as HTMLButtonElement)
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1
      : (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length
    event.preventDefault(); items[next].focus()
  }
  function leaveAccountMenu(event: FocusEvent) {
    if (event.relatedTarget && !accountMenuRoot.value?.contains(event.relatedTarget as Node)) closeAccountMenu()
  }
  function closeWorkspacePopovers(event: Event) {
    if (event.type === 'keydown') {
      if ((event as KeyboardEvent).key !== 'Escape' || event.defaultPrevented
          || document.querySelector('dialog[open], [aria-modal="true"]')) return
      if (paletteMenuOpen.value) { event.preventDefault(); paletteMenuOpen.value = false }
      else if (accountMenuOpen.value) { event.preventDefault(); closeAccountMenu(true) }
      else if (sidebarDrawerOpen.value) {
        sidebarDrawerOpen.value = false; void nextTick(() => sidebarToggle.value?.focus())
      }
    } else {
      if (accountMenuOpen.value && !accountMenuRoot.value?.contains(event.target as Node)) closeAccountMenu()
      if (paletteMenuOpen.value && !paletteMenuRoot.value?.contains(event.target as Node)) paletteMenuOpen.value = false
    }
  }

  function loadWorkspacePreferences() {
    stopSidebarResize(); closeAccountMenu(); paletteMenuOpen.value = false; sidebarDrawerOpen.value = false; resetComposerComposition()
    restoringWorkspacePreferences = true
    sidebarWidth.value = 280; appearance.value = 'light'; appearanceExplicit = false; reduceMotion.value = false
    themePalette.value = 'glacier'
    try {
      if (authenticatedUserId.value > 0 && conversationMode.value === 'auto') {
        const saved = JSON.parse(window.localStorage.getItem(`mra.workspace.ui.v1.${authenticatedUserId.value}`) || 'null')
        if (saved && Number.isInteger(saved.width) && saved.width >= 220 && saved.width <= 420) sidebarWidth.value = saved.width
        if (saved?.appearanceExplicit === true && (saved.appearance === 'dark' || saved.appearance === 'light' || saved.appearance === 'system')) {
          appearance.value = saved.appearance; appearanceExplicit = true
        }
        if (saved?.reduceMotion === true) reduceMotion.value = true
        if (typeof saved?.palette === 'string' && themePalettes.some(p => p.id === saved.palette)) {
          themePalette.value = saved.palette as ThemePaletteId
        }
        setSidebarWidth(sidebarWidth.value)
      }
    } catch { /* Unavailable or invalid local preferences use defaults. */ }
    finally { restoringWorkspacePreferences = false }
  }

  function chooseThemePalette(id: ThemePaletteId) {
    if (authenticatedUserId.value <= 0 || conversationMode.value !== 'auto') return
    if (!themePalettes.some(p => p.id === id)) return
    themePalette.value = id
    const label = themePalettes.find(p => p.id === id)?.label || id
    pushToast(`已切换为「${label}」配色`, 'info', 1800)
  }

  function chooseWorkspaceAppearance(value: string) {
    if (authenticatedUserId.value <= 0 || conversationMode.value !== 'auto'
        || (value !== 'dark' && value !== 'light' && value !== 'system')) return
    appearanceExplicit = true
    appearance.value = value
  }
  function toggleWorkspaceAppearance() {
    const next = effectiveAppearance.value === 'dark' ? 'light' : 'dark'
    chooseWorkspaceAppearance(next)
    pushToast(next === 'dark' ? '已切换为深色外观' : '已切换为浅色外观', 'info', 1800)
  }

  watch([authenticatedUserId, conversationMode, authenticatedRole], (current, previous) => {
    if (current[0] !== previous[0] || current[1] !== previous[1]) resetRunArtifacts()
    if (current[0] !== previous[0] || current[1] !== previous[1]) loadWorkspacePreferences()
    if (current.some((value, index) => value !== previous[index])) {
      resetConversationScope()
      closeAccountMenu()
      managementPage.value = ''; managementReturnSection = 'search'
      if (activeSection.value === 'manage') {
        closePreview()
        if (current[0] === previous[0] && current[1] === 'auto' && isAuthenticated.value) selectWorkspaceSection('search')
        else activeSection.value = 'search'
      }
    }
  }, { flush: 'sync' })
  watch([sidebarWidth, appearance, reduceMotion, themePalette], () => {
    if (restoringWorkspacePreferences || authenticatedUserId.value <= 0 || conversationMode.value !== 'auto') return
    try { window.localStorage.setItem(`mra.workspace.ui.v1.${authenticatedUserId.value}`,
      JSON.stringify({ width: sidebarWidth.value, appearance: appearance.value,
        appearanceExplicit, reduceMotion: reduceMotion.value,
        palette: themePalette.value })) }
    catch { /* Preferences remain usable for this page when storage is unavailable. */ }
  }, { flush: 'sync' })
  watch([effectiveAppearance, authenticatedUserId], ([value, owner]) => {
    document.documentElement.dataset.mraAppearance = owner > 0 ? value : 'light'
  }, { flush: 'sync', immediate: true })
  watch([themePalette, authenticatedUserId], ([palette, owner]) => {
    document.documentElement.dataset.mraTheme = owner > 0 ? palette : 'glacier'
  }, { flush: 'sync', immediate: true })
  const systemScheme = typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-color-scheme: dark)') : null
  function updateSystemAppearance(event: MediaQueryListEvent) { systemDark.value = event.matches }
  systemScheme?.addEventListener?.('change', updateSystemAppearance)
  watch(reduceMotion, value => { document.documentElement.dataset.mraReducedMotion = String(value) }, { flush: 'sync' })
  watch([query, activeSection], () => {
    void nextTick(resizeComposer)
    persistDraftsToStorage()
  })
  watch(activeSection, () => {
    projectPickerContext.value += 1; scopeRequest += 1
    syncBrowserRoute()
  }, { flush: 'sync' })
  watch(managementPage, () => {
    if (activeSection.value === 'manage') syncBrowserRoute()
  }, { flush: 'sync' })
  watch(conversationId, () => {
    if (activeSection.value === 'search') syncBrowserRoute()
  }, { flush: 'sync' })
  watch([authenticatedUserId, conversationId, activeSection, runId], resetAnswerCopy, { flush: 'sync' })
  window.addEventListener('blur', stopSidebarResize)
  window.addEventListener('resize', resizeWorkspace)
  document.addEventListener('pointerdown', closeWorkspacePopovers)
  document.addEventListener('keydown', closeWorkspacePopovers)
  onBeforeUnmount(() => {
    clearAllSessions(false)
    if (unreadPollTimer !== null) { clearTimeout(unreadPollTimer); unreadPollTimer = null }
    unbindWorkspaceListeners()
    stopSidebarResize(); resetComposerComposition(); resetAnswerCopy()
    window.removeEventListener('blur', stopSidebarResize)
    window.removeEventListener('resize', resizeWorkspace)
    systemScheme?.removeEventListener?.('change', updateSystemAppearance)
    window.removeEventListener('hashchange', captureGroupInvitation)
    document.removeEventListener('pointerdown', closeWorkspacePopovers)
    document.removeEventListener('keydown', closeWorkspacePopovers)
    delete document.documentElement.dataset.mraAppearance
    delete document.documentElement.dataset.mraTheme
    delete document.documentElement.dataset.mraReducedMotion
  })
  const loginTransitionActive = ref(false)
  const loginSurface = ref<HTMLElement | null>(null)
  const loginTransitionSurface = shallowRef<HTMLElement | null>(null)
  let loginTransitionTimer: ReturnType<typeof setTimeout> | undefined
  let loginTransitionGeneration = 0
  let stopLoginTransition: (() => void) | undefined
  const loadingSection = ref(false)
  let eventSource: EventSource | null = null
  let recoveryRequest = 0
  let recoveryController: AbortController | null = null
  let streamReconnectAttempts = 0
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  function clearReconnectTimer() {
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
  }
  function scheduleAutoReconnect() {
    clearReconnectTimer()
    if (!runId.value || cancelling.value || terminalRunStatuses.includes(runStatus.value)
      || runStatus.value === 'awaiting_input' || runStatus.value === 'unknown') return
    const requestedRunId = runId.value
    const epoch = workspaceEpoch
    const library = libraryId.value
    const session = sessionEpoch, owner = authenticatedUserId.value, mode = conversationMode.value
    const selectedConversationId = conversationId.value
    const delay = Math.min(5_000, 1_500 * 2 ** Math.min(3, Math.max(0, streamReconnectAttempts - 2)))
    streamReconnectAttempts += 1
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null
      if (epoch !== workspaceEpoch || library !== libraryId.value || runId.value !== requestedRunId
        || session !== sessionEpoch || owner !== authenticatedUserId.value || mode !== conversationMode.value
        || selectedConversationId !== conversationId.value || cancelling.value
        || terminalRunStatuses.includes(runStatus.value) || runStatus.value === 'awaiting_input' || runStatus.value === 'unknown') return
      void recoverRun(true)
    }, delay)
    ;(reconnectTimer as { unref?: () => void } | null)?.unref?.()
  }
  // Keep the cursor and the set of accepted event ids across reconnects.  A
  // browser may deliver an event twice when an SSE connection is retried; the
  // persisted sequence is the idempotency key for UI state updates.
  const seenStreamEvents = new Set<number>()
  let streamRunId: number | null = null
  let workspaceEpoch = 0
  let sessionEpoch = 0
  let searchRequest = 0
  let sectionRequest = 0

  const currentLibrary = computed(() => libraries.value.find(
    item => String(item.id) === String(libraryId.value)))
  const isAuthenticated = computed(() => Boolean(authenticatedUsername.value))
  const conversationBusy = computed(() => running.value || runPending.value || recovering.value || cancelling.value)
  const orderedHistoryTurns = computed(() => [...historyTurns.value].reverse().map(turn => ({
    ...turn, trace: partitionTurnArtifacts(turn.tasks, turn.artifacts?.steps, turn.artifacts?.activities),
  })))
  const expandedCompletedTurns = ref<Record<string, boolean>>({})
  watch([authenticatedUserId, conversationId, activeSection], () => { expandedCompletedTurns.value = {} })
  const currentTurnCollapseKey = computed(() => `current:${runId.value ?? 'pending'}`)
  function hasFinalAnswer(text: string, trace: ReturnType<typeof partitionTurnArtifacts>) {
    if (!text.trim()) return false
    if (trace.sections.length) return resolveSummarySectionTaskId(trace.sections) !== null
    return trace.global.steps.every(step => step.status === 'completed' && step.result !== 'failed' && step.result !== 'fallback')
      && trace.global.activities.every(item => item.status === 'completed')
  }
  const conversationCollapsePlan = computed(() => {
    const entries = orderedHistoryTurns.value.map(turn => ({
      key: `turn:${turn.id}`,
      status: turn.status,
      runId: turn.id,
      anchorRunId: turn.anchor_run_id,
      hasFinalAnswer: hasFinalAnswer(turn.answer, turn.trace),
      answerVisible: turn.answer_visible === true,
    }))
    if (currentQuestion.value) {
      entries.push({ key: currentTurnCollapseKey.value, status: runStatus.value, answerVisible: true,
        runId: runId.value, anchorRunId: runAnchorId.value,
        hasFinalAnswer: runStatus.value === 'completed' && hasFinalAnswer(answer.value, liveTrace.value) })
    }
    return computeConversationCollapsePlan(entries)
  })
  const defaultTurnPlan = (key: string): TurnCollapsePlanEntry => ({
    key, mode: 'live_steps', absorbedByKey: null, absorbedKeys: [],
  })
  function turnPlan(key: string): TurnCollapsePlanEntry {
    return conversationCollapsePlan.value[key] ?? defaultTurnPlan(key)
  }
  function isTurnProcessExpanded(key: string): boolean {
    const plan = turnPlan(key)
    if (plan.mode === 'live_steps' || plan.mode === 'interrupted_steps') return true
    if (plan.mode === 'completed_summary') return Boolean(expandedCompletedTurns.value[key])
    return Boolean(plan.absorbedByKey && expandedCompletedTurns.value[plan.absorbedByKey])
  }
  function historyTurnIdsForPlan(key: string, ownTurnId?: number): number[] {
    const ids: number[] = []
    if (ownTurnId !== undefined) ids.push(ownTurnId)
    for (const absorbedKey of turnPlan(key).absorbedKeys) {
      if (absorbedKey.startsWith('turn:')) {
        const parsed = Number(absorbedKey.slice('turn:'.length))
        if (positiveId(parsed) && !ids.includes(parsed)) ids.push(parsed)
      }
    }
    return ids
  }
  function toggleCompletedTurnProcess(key: string, turnIdsToLoad: number[] = []) {
    const next = !expandedCompletedTurns.value[key]
    expandedCompletedTurns.value = { ...expandedCompletedTurns.value, [key]: next }
    if (next) {
      for (const turnId of turnIdsToLoad) {
        const match = historyTurns.value.find(item => item.id === turnId)
        if (match?.artifacts?.reasoningDeferred) void loadDeferredArtifacts(turnId)
      }
    }
  }
  function summaryTaskIdForHistory(turn: { trace: ReturnType<typeof partitionTurnArtifacts> }): number | null {
    return resolveSummarySectionTaskId(turn.trace.sections)
  }
  function summaryTaskIdForLive(): number | null {
    return resolveSummarySectionTaskId(liveTrace.value.sections)
  }
  function turnHasCollapsibleProcess(
    plan: TurnCollapsePlanEntry,
    trace: { global: { steps: ConversationStep[]; activities: ConversationActivity[] }; sections: { steps: ConversationStep[]; activities: ConversationActivity[] }[] },
  ): boolean {
    return plan.absorbedKeys.length > 0
      || trace.sections.length > 1
      || trace.global.steps.length > 0
      || trace.global.activities.length > 0
      || trace.sections.some(section => section.steps.length > 0 || section.activities.length > 0)
  }
  const serverRunStatuses = ['queued', 'running', 'awaiting_input', 'completed', 'cancelled', 'failed']
  const terminalRunStatuses = ['completed', 'cancelled', 'failed']
  const positiveId = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) > 0
  const conversationWelcome = computed(() => selectedProject.value?.scope_status === 'available'
    ? `在 ${selectedProject.value.name} 中，让知识成为下一步的答案。` : '让知识，成为下一步的答案。')
  const timeGreeting = computed(() => {
    const hour = new Date().getHours()
    if (hour < 6) return '夜深了'
    if (hour < 12) return '早上好'
    if (hour < 14) return '中午好'
    if (hour < 18) return '下午好'
    return '晚上好'
  })
  const topBarBusy = computed(() => historyLoading.value || sidebarLoading.value || loadingSection.value || running.value)
  const managementCategory = computed(() => managementCategories.find(category =>
    category.pages.some(item => item.id === managementPage.value)) || null)
  const personalArea = computed(() => ['settings', 'notifications'].includes(activeSection.value))
  const workspaceArea = computed(() => activeSection.value !== 'manage' && !personalArea.value)
  const breadcrumbRoot = computed(() => activeSection.value === 'manage' ? '管理工作台' : personalArea.value ? '我的工作区' : '知识工作台')
  const breadcrumbSubTitle = computed(() => {
    if (activeSection.value !== 'manage' || !managementCategory.value || managementCategory.value.pages.length <= 1) return ''
    return managementCategory.value.pages.find(item => item.id === managementPage.value)?.label || ''
  })
  function clickBreadcrumbRoot() {
    if (activeSection.value === 'manage') managementPage.value = ''
    else if (personalArea.value) selectWorkspaceSection('settings')
    else newConversation()
  }
  function clickBreadcrumbCategory() {
    if (activeSection.value === 'manage' && managementCategory.value?.pages[0]) {
      selectManagementPage(managementCategory.value.pages[0].id)
    }
  }
  const breadcrumbTitle = computed(() => {
    if (activeSection.value === 'manage') return managementCategory.value?.label || '管理'
    if (activeSection.value === 'search' && conversationId.value !== null) {
      return historyConversations.value.find(item => item.id === conversationId.value)?.title || '当前对话'
    }
    return sectionTitles[activeSection.value] || '新聊天'
  })
  function useChatPrompt(text: string) {
    if (conversationBusy.value) return
    query.value = text
    void nextTick(() => { resizeComposer(); composerInput.value?.focus() })
  }
  const conversationRangeLabel = computed(() => selectedProject.value?.name
    || (conversationScope.value?.scope_definition.mode === 'files' ? '指定文件'
      : conversationScope.value?.scope_definition.mode === 'group' ? '指定组' : '选择项目'))

  function resetConversationScope() {
    scopeRequest += 1; projectPickerContext.value += 1
    businessSkillContext.value += 1
    selectedProject.value = null; conversationScope.value = null; selectedGroup.value = null
  }

  function selectConversationGroup(group: { id: number; name: string } | null) {
    if (conversationId.value !== null || conversationBusy.value || historyLoading.value
        || conversationMode.value !== 'auto' || !isAuthenticated.value) return
    selectedGroup.value = group; selectedProject.value = null; conversationScope.value = null; error.value = ''
  }

  function selectConversationProject(project: ConversationProject | null) {
    if (conversationId.value !== null || conversationBusy.value || historyLoading.value
        || conversationMode.value !== 'auto' || !isAuthenticated.value
        || project !== null && !isConversationProject(project)) return
    selectedProject.value = project; conversationScope.value = null; error.value = ''
    projectSidebarContext.value += 1
  }

  async function readSelectedProject(id: number, current: () => boolean) {
    const response = await fetch(`/api/conversation/projects/${id}/`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return null
    if (response.status === 401) { forgetIdentity(); return null }
    if (!response.ok) throw new Error('项目范围读取失败，请重新选择项目后再发送')
    const data: unknown = await response.json()
    if (!current()) return null
    if (!isConversationProject(data) || data.id !== id) throw new Error('项目范围响应无效，请重新选择项目后再发送')
    return data
  }

  async function readConversationScope(id: number, current: () => boolean) {
    const response = await fetch(`/api/conversation/history/${id}/scope/`, { credentials: 'same-origin', cache: 'no-store' })
    if (!current()) return null
    if (response.status === 401) { forgetIdentity(); return null }
    if (!response.ok) throw new Error('对话范围读取失败，请刷新当前对话后再发送')
    const data: unknown = await response.json()
    if (!current()) return null
    if (!isConversationScopeMetadata(data) || data.conversation_id !== id) throw new Error('对话范围响应无效，请刷新当前对话后再发送')
    const project = data.project_id === null ? null : await readSelectedProject(data.project_id, current)
    if (!current()) return null
    if (data.project_id !== null && (!project || project.revision !== data.project_revision)) {
      throw new Error('项目范围已变化，请刷新当前对话后再发送')
    }
    conversationScope.value = data; selectedProject.value = project
    if (project?.scope_status === 'unavailable') throw new Error('项目资料当前不可用于问答，请检查资料权限后重试')
    return data
  }

  async function loadConversationScope(id: number) {
    const request = ++scopeRequest, epoch = workspaceEpoch, session = sessionEpoch, owner = authenticatedUserId.value
    const current = () => request === scopeRequest && epoch === workspaceEpoch && session === sessionEpoch
      && owner === authenticatedUserId.value && conversationMode.value === 'auto' && conversationId.value === id
    try { await readConversationScope(id, current) }
    catch (failure) { if (current()) error.value = failure instanceof Error ? failure.message : '对话范围读取失败，请刷新后重试' }
  }

  function conversationProjectChanged(id: number, project: ConversationProject | null) {
    if (!isAuthenticated.value || conversationMode.value !== 'auto') return
    projectSidebarContext.value += 1
    void loadSidebar()
    if (selectedProject.value?.id === id || conversationScope.value?.project_id === id) {
      scopeRequest += 1; projectPickerContext.value += 1
      selectedProject.value = project
      if (conversationId.value !== null) {
        conversationScope.value = null
        void loadConversationScope(conversationId.value)
      }
    }
  }

  function conversationMoved(id: number) {
    if (!isAuthenticated.value || conversationMode.value !== 'auto' || conversationId.value !== id) return
    projectSidebarContext.value += 1; projectPickerContext.value += 1
    conversationScope.value = null; selectedProject.value = null
    void loadSidebar()
    void loadConversationScope(id)
  }

  function clearConversationNavigation() {
    resetConversationScope()
    sidebarRequest += 1; createRequest += 1; deleteRequest += 1
    sidebarCursor.value = null; sidebarLoading.value = false; sidebarLoaded.value = false
    sidebarError.value = ''; currentQuestion.value = ''
    deletingConversationId.value = null; fadingConversationIds.value = []; collapsingConversationIds.value = []; deleteError.value = ''
    clearCollapseTimers()
    cancelDeleteConversation()
  }

  function forgetIdentity() {
    clearGraphPrefetchTimer()
    clearKnowledgeGraphCache()
    clearToasts()
    commandPaletteOpen.value = false
    activeUploads.value = []
    clearAllSessions(true)
    unbindWorkspaceListeners()
    routeSyncReady.value = false
    sessionEpoch += 1; identityRequest += 1
    authenticatedUsername.value = ''; authenticatedUserId.value = 0
    authenticatedRole.value = null; conversationMode.value = null
    mustChangePassword.value = null
    resetLoginChallenge(); mfaEnabled.value = null
    libraries.value = []; libraryId.value = ''
    finishLoginTransition(); onLibraryChange()
    checkingSession.value = false
  }

  async function enterWorkspace(session: number) {
    if (session !== sessionEpoch || !isAuthenticated.value || mustChangePassword.value !== false) return
    if (conversationMode.value === 'auto') {
      activeSection.value = 'search'
      bindWorkspaceListeners()
      loadDraftsFromStorage()
      const draftText = storedDrafts.get('draft')
      if (draftText && !query.value) query.value = draftText
      initBroadcastChannel()
      await loadSidebar()
      if (session !== sessionEpoch || !isAuthenticated.value) return
      routeSyncReady.value = true
      const currentPath = window.location.pathname || '/'
      if (currentPath !== '/' && currentPath !== '/startup' && parseWorkspaceRoute(currentPath)) {
        await applyBrowserRoute(currentPath)
      }
      void checkUnreadNotifications(false)
      if (isLiveHttpPage()) {
        clearGraphPrefetchTimer()
        const prefetchOwner = authenticatedUserId.value
        graphPrefetchTimer = setTimeout(() => {
          graphPrefetchTimer = null
          if (session === sessionEpoch && isAuthenticated.value && authenticatedUserId.value === prefetchOwner && conversationMode.value === 'auto') {
            prefetchKnowledgeGraph(prefetchOwner)
          }
        }, 1200)
        ;(graphPrefetchTimer as { unref?: () => void } | null)?.unref?.()
      }
    } else if (conversationMode.value === 'single') await loadLibraries(session)
  }

  async function retryIdentity() {
    const session = sessionEpoch
    error.value = ''
    try { await syncIdentity(session); await enterWorkspace(session) }
    catch {
      if (session === sessionEpoch) { forgetIdentity(); error.value = '暂时无法确认登录状态，请重试' }
    }
  }

  onBeforeUnmount(() => {
    clearGraphPrefetchTimer()
    clearCollapseTimers()
    sessionEpoch += 1; identityRequest += 1; workspaceEpoch += 1; historyRequest += 1
    clearConversationNavigation(); closeStream(); cancelExport()
  })

  function finishLoginTransition() {
    loginTransitionActive.value = false
    loginTransitionSurface.value = null
    loginTransitionGeneration += 1
    if (loginTransitionTimer !== undefined) clearTimeout(loginTransitionTimer)
    loginTransitionTimer = undefined
    const cleanup = stopLoginTransition
    stopLoginTransition = undefined
    cleanup?.()
  }

  function captureLoginSurface() {
    try {
      const source = loginSurface.value?.firstElementChild
      if (!(source instanceof HTMLElement)) return null
      // Clear secret DOM properties and attributes BEFORE cloneNode can copy them.
      for (const input of source.querySelectorAll<HTMLInputElement>('input[type="password"],input[autocomplete="one-time-code"]')) {
        input.value = ''; input.defaultValue = ''; input.removeAttribute('value')
      }
      const bounds = source.getBoundingClientRect()
      const copy = source.cloneNode(true) as HTMLElement
      for (const element of copy.querySelectorAll('canvas,script,iframe,object')) element.remove()
      for (const input of copy.querySelectorAll<HTMLInputElement>('input')) {
        if (input.autocomplete !== 'username') { input.value = ''; input.defaultValue = ''; input.removeAttribute('value') }
        input.removeAttribute('name'); input.removeAttribute('autofocus'); input.tabIndex = -1
      }
      for (const element of copy.querySelectorAll('[id],[for],[aria-labelledby],[aria-describedby],[autofocus]')) {
        for (const name of ['id', 'for', 'aria-labelledby', 'aria-describedby', 'autofocus']) element.removeAttribute(name)
      }
      copy.inert = true; copy.setAttribute('aria-hidden', 'true')
      Object.assign(copy.style, { position: 'absolute', left: `${bounds.left}px`, top: `${bounds.top}px`,
        width: `${bounds.width}px`, height: `${bounds.height}px`, minHeight: '0', margin: '0' })
      return copy
    } catch { return null }
  }

  function startLoginTransition(session: number, surface: HTMLElement | null) {
    finishLoginTransition()
    if (session !== sessionEpoch) return
    // Each skip says why in the console, so a missing transition can be diagnosed in the browser.
    if (reduceMotion.value) { console.info('[登录转场] 未播放：本机设置了“减少动效”'); return }
    try {
      const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
      if (motion.matches) { console.info('[登录转场] 未播放：系统开启了“减少动画”'); return }
      if (document.hidden) { console.info('[登录转场] 未播放：页面在后台'); return }
      const generation = loginTransitionGeneration
      const finishCurrent = () => {
        if (session === sessionEpoch && generation === loginTransitionGeneration) finishLoginTransition()
      }
      const hidden = () => { if (document.hidden) finishCurrent() }
      const reduced = () => { if (motion.matches) finishCurrent() }
      stopLoginTransition = () => {
        document.removeEventListener('visibilitychange', hidden)
        motion.removeEventListener('change', reduced)
      }
      document.addEventListener('visibilitychange', hidden)
      motion.addEventListener('change', reduced)
      loginTransitionSurface.value = surface
      loginTransitionActive.value = true
      // Only a safety net: the scene ends itself, and frames lost to a busy page pause it.
      loginTransitionTimer = setTimeout(finishCurrent, 9000)
    } catch { finishLoginTransition() }
  }

  watch(reduceMotion, value => {
    if (!value) return
    if (loginTransitionActive.value) console.info('[登录转场] 中止：已保存的偏好为“减少动效”')
    finishLoginTransition()
  })
  onBeforeUnmount(finishLoginTransition)

  async function csrfHeaders(current: () => boolean = () => true) {
    const session = sessionEpoch, owner = authenticatedUserId.value
    const response = await fetch('/api/identity/csrf/', { credentials: 'same-origin' })
    if (response.status === 401) {
      if (current() && session === sessionEpoch && owner === authenticatedUserId.value) forgetIdentity()
      throw new Error('会话已失效，请重新登录')
    }
    if (!response.ok) throw new Error('CSRF 初始化失败')
    if (document.documentElement?.dataset?.demoMode) return { 'X-CSRFToken': 'demo' }
    const cookie = document.cookie.split('; ').find(item => item.startsWith('csrftoken='))
    if (!cookie) throw new Error('CSRF cookie 不可用')
    return { 'X-CSRFToken': decodeURIComponent(cookie.slice('csrftoken='.length)) }
  }

  async function loadLibraries(session: number) {
    if (session !== sessionEpoch || conversationMode.value !== 'single') return
    const response = await fetch('/api/knowledge-bases/', { credentials: 'same-origin' })
    if (session !== sessionEpoch || conversationMode.value !== 'single') return
    if (!response.ok) throw new Error('无法加载可用知识库，请先登录')
    const data = await response.json()
    if (session !== sessionEpoch || conversationMode.value !== 'single') return
    libraries.value = Array.isArray(data.results) ? data.results : []
    if (!libraryId.value && libraries.value[0]) libraryId.value = String(libraries.value[0].id)
  }

  async function syncIdentity(session: number) {
    if (session !== sessionEpoch) return ''
    const requestId = ++identityRequest
    const response = await fetch('/api/identity/me/', { credentials: 'same-origin' })
    if (session !== sessionEpoch || requestId !== identityRequest) return ''
    if (response.ok) {
      const data = await response.json()
      if (session !== sessionEpoch || requestId !== identityRequest) return ''
      const valid = data && typeof data.username === 'string' && data.username.trim()
        && positiveId(data.id) && ['user', 'admin'].includes(data.role) && typeof data.must_change_password === 'boolean'
      if (!valid) { forgetIdentity(); return '' }
      const mode = ['auto', 'single'].includes(data.conversation_mode) ? data.conversation_mode : null
      if (authenticatedUserId.value !== data.id || conversationMode.value !== mode) {
        libraries.value = []; libraryId.value = ''
        onLibraryChange()
      }
      mustChangePassword.value = data.must_change_password
      authenticatedUsername.value = data.username; authenticatedUserId.value = data.id
      authenticatedRole.value = data.role; conversationMode.value = mode
    } else { forgetIdentity(); return '' }
    if (!authenticatedUsername.value) finishLoginTransition()
    return authenticatedUsername.value
  }

  async function signIn() {
    if (signingIn.value) return
    let session = sessionEpoch
    signingIn.value = true; error.value = ''
    try {
      const headers = await csrfHeaders()
      if (session !== sessionEpoch) return
      const challenge = loginMfaChallenge.value
      const response = await fetch(challenge ? '/api/identity/mfa/challenge/' : '/api/identity/login/', {
        method: 'POST', credentials: 'same-origin',
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify(challenge ? { factor: loginFactor.value.trim() } : { username: loginUsername.value, password: password.value })
      })
      if (session !== sessionEpoch) return
      password.value = ''; loginFactor.value = ''
      if (!challenge && response.status === 202) {
        const data: unknown = await response.json()
        if (session !== sessionEpoch) return
        if (!data || typeof data !== 'object' || Array.isArray(data) || Object.keys(data).sort().join(',') !== 'expires_at,mfa_required'
          || !('mfa_required' in data) || data.mfa_required !== true || !('expires_at' in data) || typeof data.expires_at !== 'string' || !Number.isFinite(Date.parse(data.expires_at))) throw new Error('无法确认二次验证状态，请重新登录')
        loginMfaChallenge.value = { expires_at: data.expires_at }; checkingSession.value = false
        return
      }
      if (response.status !== 200) throw new Error(response.status === 429 ? '验证失败次数过多，请稍后再试' : challenge ? '二次验证未通过或已过期，请检查验证码，或重新输入账号密码' : '登录失败，请检查账号和密码，或稍后重试')
      await nextTick()
      if (session !== sessionEpoch) return
      const surface = captureLoginSurface()
      resetLoginChallenge()
      session = ++sessionEpoch
      checkingSession.value = false
      authenticatedRole.value = null; conversationMode.value = null
      libraryId.value = ''; libraries.value = []
      onLibraryChange()
      await syncIdentity(session)
      if (session !== sessionEpoch) return
      if (!authenticatedUsername.value || !authenticatedUserId.value) throw new Error('无法确认登录状态，请重试')
      if (response.status === 200 && mustChangePassword.value === false) startLoginTransition(session, surface)
      await enterWorkspace(session)
      if (session === sessionEpoch && mustChangePassword.value === false && conversationMode.value === 'single') activeSection.value = 'workspace'
    } catch (failure) {
      if (session !== sessionEpoch) return
      if (!loginMfaChallenge.value) forgetIdentity()
      error.value = failure instanceof Error ? failure.message : '登录失败'
    } finally { password.value = ''; loginFactor.value = ''; signingIn.value = false }
  }

  async function signOut() {
    if (signingIn.value) return
    stopSidebarResize(); closeAccountMenu(); sidebarDrawerOpen.value = false; resetComposerComposition()
    finishLoginTransition()
    signingIn.value = true; error.value = ''
    try {
      const headers = await csrfHeaders()
      const response = await fetch('/api/identity/logout/', {
        method: 'POST', credentials: 'same-origin', headers,
      })
      if (!response.ok) throw new Error('退出登录失败，请稍后重试')
      clearGraphPrefetchTimer()
      clearKnowledgeGraphCache()
      clearToasts()
      commandPaletteOpen.value = false
      activeUploads.value = []
      clearAllSessions(true)
      unbindWorkspaceListeners()
      routeSyncReady.value = false
      sessionEpoch += 1
      resetLoginChallenge(); mfaEnabled.value = null
      pendingGroupInvitation.value = ''
      workspaceEpoch += 1; sectionRequest += 1; entityRequest += 1
      historyRequest += 1; historyLoading.value = false; conversationId.value = null
      historyTurns.value = []; historyConversations.value = []; historyCursor.value = null
      closeStream(); closePreview(); cancelExport()
      authenticatedUsername.value = ''; authenticatedUserId.value = 0
      authenticatedRole.value = null; conversationMode.value = null; identityRequest += 1
      mustChangePassword.value = null
      clearConversationNavigation()
      loginAfterLogout.value = true
      libraries.value = []; libraryId.value = ''; activeSection.value = 'workspace'
      query.value = ''; results.value = []; answer.value = ''; citations.value = []
      clearStandardScope()
      searchNotice.value = ''; searchPending.value = false
      documents.value = []; uploadTasks.value = []; accessRequests.value = []
      entities.value = []; entityGraph.value = null; reviews.value = []
      health.value = null; preview.value = null; runId.value = null
      running.value = false; cancelling.value = false; runStatus.value = 'idle'; lastEvent.value = 0
      seenStreamEvents.clear(); streamRunId = null
      parsePending.value = null; requestingAccess.value = false; accessStatus.value = ''; uploadStatus.value = ''
      documentOffset.value = 0; documentHasNext.value = false
      accessPage.value = 1; accessHasNext.value = false; accessHasPrevious.value = false
      reviewOffset.value = 0; reviewHasNext.value = false
      error.value = ''
    } catch (failure) {
      error.value = failure instanceof Error ? failure.message : '退出登录失败'
    } finally { signingIn.value = false }
  }

  function clearStandardScope() {
    standardAsOf.value = ''; standardProjectBasis.value = false
    standardRegion.value = ''; standardPurpose.value = ''
  }

  function standardQueryOptions() {
    const project = currentLibrary.value?.project
    return {
      ...(standardAsOf.value ? { as_of: standardAsOf.value } : {}),
      ...(standardProjectBasis.value && Number.isSafeInteger(project) && project > 0
        ? { applicable_project_id: project } : {}),
      ...(standardRegion.value.trim() ? { region_code: standardRegion.value.trim() } : {}),
      ...(standardPurpose.value.trim() ? { purpose_code: standardPurpose.value.trim() } : {}),
    }
  }

  async function search() {
    if (conversationMode.value !== 'single') return
    const epoch = workspaceEpoch
    const requestId = ++searchRequest
    error.value = ''; results.value = []; searchNotice.value = ''
    if (!query.value.trim() || !libraryId.value) return
    searchPending.value = true
    const scope = new URLSearchParams(Object.entries(standardQueryOptions()).map(([key, value]) => [key, String(value)]))
    const url = `/api/search/?q=${encodeURIComponent(query.value)}&knowledge_base_id=${encodeURIComponent(libraryId.value)}&fusion=true${scope.size ? '&' + scope.toString() : ''}`
    try {
      const response = await fetch(url, { credentials: 'same-origin' })
      if (!response.ok) throw new Error(response.status === 503 ? '检索服务暂不可用，请稍后重试' : '检索失败，请检查知识库权限')
      const data = await response.json()
      if (epoch !== workspaceEpoch || requestId !== searchRequest) return
      if (!Array.isArray(data.results)) throw new Error('检索结果不可用，请重试')
      results.value = data.results
      searchNotice.value = data.complete === false
        ? (data.results.length ? '检索未全部完成，当前仅展示已取得的结果。请稍后重试。' : '本次检索未完成，请重试；不能据此判断资料是否存在。')
        : (data.results.length ? '' : '未找到符合当前范围和条件的资料。')
    } catch (failure) {
      if (epoch === workspaceEpoch && requestId === searchRequest) error.value = failure instanceof Error ? failure.message : '检索失败'
    } finally {
      if (epoch === workspaceEpoch && requestId === searchRequest) searchPending.value = false
    }
  }

  function stopRunRecovery() {
    clearReconnectTimer()
    recoveryRequest += 1; recoveryController?.abort(); recoveryController = null
    recovering.value = false
  }

  function closeStream() {
    stopRunRecovery()
    if (eventSource) eventSource.close()
    eventSource = null
  }

  async function loadSidebar(cursor: string | null = null, options: { silent?: boolean } = {}) {
    if (conversationMode.value !== 'auto' || !isAuthenticated.value) return
    const session = sessionEpoch, owner = authenticatedUserId.value
    const requestId = ++sidebarRequest
    const current = () => session === sessionEpoch && owner === authenticatedUserId.value
      && conversationMode.value === 'auto' && requestId === sidebarRequest
    const quiet = Boolean(options.silent) && sidebarLoaded.value && cursor === null
    if (!quiet) sidebarLoading.value = true
    sidebarError.value = ''
    try {
      if (cursor !== null && (typeof cursor !== 'string' || !cursor || cursor.length > 256)) throw new Error('对话分页无效')
      const response = await fetch(`/api/conversation/history/?view=sidebar${cursor === null ? '' : `&cursor=${encodeURIComponent(cursor)}`}`,
        { credentials: 'same-origin', cache: 'no-store' })
      if (!current()) return
      if (response.status === 401) { forgetIdentity(); return }
      if (!response.ok) throw new Error('最近对话加载失败')
      const data = await response.json()
      if (!current()) return
      const timestamp = (value: unknown) => typeof value === 'string'
        && /(?:Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value))
      if (!data || !Array.isArray(data.results) || data.results.length > 20
          || !(data.next_cursor === null || typeof data.next_cursor === 'string' && data.next_cursor.length > 0 && data.next_cursor.length <= 256)
          || data.results.some((item: any) => !item || !positiveId(item.id) || typeof item.title !== 'string' || !item.title.trim()
            || !timestamp(item.created_at) || !timestamp(item.last_activity_at)
            || !(item.latest_run === null || item.latest_run && positiveId(item.latest_run.id) && serverRunStatuses.includes(item.latest_run.status))
            || item.group !== undefined && !(item.group && positiveId(item.group.id) && typeof item.group.name === 'string'))) {
        throw new Error('最近对话响应无效')
      }
      const rows = cursor === null ? [] : historyConversations.value
      const ids = new Set(rows.map((item: any) => item.id))
      historyConversations.value = [...rows, ...data.results.filter((item: any) => {
        if (ids.has(item.id)) return false
        ids.add(item.id); return true
      })]
      sidebarCursor.value = data.next_cursor; sidebarLoaded.value = true
    } catch (failure) {
      if (current() && !quiet) sidebarError.value = failure instanceof Error ? failure.message : '最近对话加载失败'
    } finally { if (current() && !quiet) sidebarLoading.value = false }
  }

  function selectWorkspaceSection(section: 'search' | 'files' | 'graph' | 'groups' | 'settings' | 'notifications' | 'manage') {
    if (conversationMode.value !== 'auto' || !isAuthenticated.value
        || section === 'manage' && authenticatedRole.value !== 'admin') return
    closeAccountMenu(); sidebarDrawerOpen.value = false
    if (activeSection.value === section) return
    if (section === 'search' && conversationId.value !== null) {
      void loadAutomaticHistory(conversationId.value, null)
      return
    }
    if (activeSection.value === 'search') parkActiveSessionToBackground()
    if (section === 'manage') { managementReturnSection = activeSection.value; managementPage.value = '' }
    historyRequest += 1; historyLoading.value = false
    closePreview(); cancelDeleteConversation(); activeSection.value = section
  }

  function selectManagementPage(page: string) {
    if (conversationMode.value !== 'auto' || !isAuthenticated.value || authenticatedRole.value !== 'admin'
        || activeSection.value !== 'manage' || !managementSections.some(item => item.id === page)) return
    closeAccountMenu(); sidebarDrawerOpen.value = false; managementPage.value = page
  }

  function returnFromManagement() {
    if (activeSection.value !== 'manage' || authenticatedRole.value !== 'admin') return
    closeAccountMenu(); sidebarDrawerOpen.value = false; managementPage.value = ''
    if (managementReturnSection === 'search') selectWorkspaceSection('search')
    else activeSection.value = managementReturnSection
  }

  function newConversation() {
    if (!conversationMode.value) return
    if (conversationMode.value === 'single' && conversationBusy.value) return
    if (conversationMode.value === 'auto') {
      if (activeSection.value === 'search' && conversationId.value === null && !currentQuestion.value && !runId.value) {
        sidebarDrawerOpen.value = false
        return
      }
      if (activeSection.value === 'search') parkActiveSessionToBackground()
      activeSection.value = 'search'
      messageViewportContext.value += 1
      closeAccountMenu(); sidebarDrawerOpen.value = false; resetComposerComposition()
      workspaceEpoch += 1; createRequest += 1
      historyRequest += 1; historyLoading.value = false
      closePreview()
      const draftSnap = sessionPool.get('draft')
      if (draftSnap && !draftSnap.runId) {
        applySessionSnapshot(draftSnap)
      } else {
        resetConversationScope()
        conversationId.value = null; historyTurns.value = []; historyCursor.value = null
        currentQuestion.value = ''; seenStreamEvents.clear(); streamRunId = null; lastEvent.value = 0
        answer.value = ''; answerInitialVisibleChars.value = 0; citations.value = []
        resetRunArtifacts(); pendingClarification.value = null; clarificationReply.value = ''; lastClarificationReceipt.value = null
        query.value = storedDrafts.get('draft') || ''; runId.value = null
        runStatus.value = 'idle'; running.value = false; recovering.value = false; cancelling.value = false; error.value = ''
      }
      return
    }
    messageViewportContext.value += 1
    closeAccountMenu(); sidebarDrawerOpen.value = false; resetComposerComposition()
    workspaceEpoch += 1; createRequest += 1
    resetConversationScope()
    historyRequest += 1; historyLoading.value = false
    closeStream(); closePreview(); conversationId.value = null; historyTurns.value = []; historyCursor.value = null
    currentQuestion.value = ''; seenStreamEvents.clear(); streamRunId = null; lastEvent.value = 0
    answer.value = ''; citations.value = []; query.value = ''; runId.value = null
    runStatus.value = 'idle'; error.value = ''
  }

  async function loadAutomaticHistory(selectedId: number | null, before: number | null) {
    if (!isAuthenticated.value) return
    if (selectedId === null) { await loadSidebar(); return }
    if (!positiveId(selectedId) || before !== null && !positiveId(before)) return
    if (before === null && conversationId.value === selectedId && activeSection.value === 'search'
        && runId.value !== null && !terminalRunStatuses.includes(runStatus.value) && !historyLoading.value) {
      sidebarDrawerOpen.value = false
      clearConversationUnread(selectedId)
      return
    }
    if (before === null) {
      if (activeSection.value === 'search') parkActiveSessionToBackground()
      clearConversationUnread(selectedId)
      messageViewportContext.value += 1
    } else {
      closeStream()
    }
    activeSection.value = 'search'
    closePreview()
    const epoch = ++workspaceEpoch, session = sessionEpoch, owner = authenticatedUserId.value
    const requestId = ++historyRequest
    const cachedSnap = before === null ? sessionPool.get(sessionKeyFor(selectedId)) : undefined
    const pendingBg = before === null ? backgroundRuns.value[selectedId] : undefined
    if (pendingBg) {
      const nextBg = { ...backgroundRuns.value }
      delete nextBg[selectedId]
      backgroundRuns.value = nextBg
      if (!hasBackgroundRuns()) clearBackgroundPollTimer()
    }
    // GET /runs/{id}/ only rechecks this run. Earlier turns always need their
    // own permission-checked history projection, including ordinary questions.
    const parked = cachedSnap?.runId && !terminalRunStatuses.includes(cachedSnap.runStatus)
      && (!pendingBg || pendingBg.runId === cachedSnap.runId) ? cachedSnap : null
    if (parked && !parked.hasHistory) {
      applySessionSnapshot(parked)
      void recoverRun(true)
      void loadConversationScope(selectedId)
      return
    }
    if (cachedSnap && !parked) sessionPool.delete(cachedSnap.key)
    const previous = before !== null && conversationId.value === selectedId ? historyTurns.value : []
    const current = () => epoch === workspaceEpoch && session === sessionEpoch && owner === authenticatedUserId.value
      && conversationMode.value === 'auto' && requestId === historyRequest && conversationId.value === selectedId
    createRequest += 1; conversationId.value = selectedId
    resetConversationScope()
    historyLoading.value = true; error.value = ''
    historyTurns.value = previous; historyCursor.value = null; currentQuestion.value = ''
    resetRunArtifacts()
    answer.value = ''; citations.value = []; runId.value = null; runStatus.value = 'idle'; running.value = false
    seenStreamEvents.clear(); streamRunId = null; lastEvent.value = 0
    if (before === null) query.value = storedDrafts.get(sessionKeyFor(selectedId)) || ''
    let allowRunRecovery = true
    try {
      const response = await fetch(`/api/conversation/history/${selectedId}/${before === null ? '' : `?before=${before}`}`,
        { credentials: 'same-origin', cache: 'no-store', headers: conversationActivityHeaders })
      if (!current()) return
      allowRunRecovery = response.status >= 500
      if (response.status === 401) { forgetIdentity(); return }
      if (!response.ok) {
        if (response.status === 403 || response.status === 404) historyTurns.value = []
        throw new Error('历史会话不可用或访问已撤销')
      }
      const data = await response.json()
      if (!current()) return
      if (!data || data.id !== selectedId || !Array.isArray(data.results) || data.results.length > 20
          || !(data.next_before === null || positiveId(data.next_before))
          || data.results.some((item: any) => !item || !positiveId(item.id) || !serverRunStatuses.includes(item.status)
            || typeof item.answer_visible !== 'boolean' || typeof item.question !== 'string'
            || typeof item.answer !== 'string' || !Array.isArray(item.citations)
            || item.tasks !== undefined && !validTurnTasks(item.tasks)
            || item.artifacts !== undefined && !isConversationRunArtifacts(item.artifacts, item.tasks?.length)
            || item.last_event_sequence !== undefined && !validEventCursor(item.last_event_sequence)
            || !validStreamPrefix(item.stream_prefix, item.tasks)
            || (item.pending_clarification != null || item.status === 'awaiting_input' && item.answer_visible === true)
              && !validPendingClarification(item.pending_clarification, item.tasks)
            || item.clarification_reply != null && (typeof item.clarification_reply !== 'string'
              || Array.from(item.clarification_reply).length > 5000))) {
        throw new Error('历史会话响应不匹配')
      }
      if (parked) sessionPool.delete(parked.key)
      const ids = new Set(previous.map((item: any) => item.id))
      historyTurns.value = [...previous, ...data.results.filter((item: any) => {
        if (ids.has(item.id)) return false
        ids.add(item.id); return true
      }).map((item: any) => ({ ...item, artifacts: normalizeRunArtifacts(item.answer_visible ? item.artifacts : undefined) }))]
      historyCursor.value = data.next_before
      const latest = historyTurns.value[0]
      if (latest) {
        runId.value = latest.id; runStatus.value = latest.status
        if (latest.answer_visible === true && ['queued', 'running', 'awaiting_input'].includes(latest.status)) {
          runAnchorId.value = positiveId(latest.anchor_run_id) ? latest.anchor_run_id : null
          currentQuestion.value = latest.question
          restoreRunArtifacts(latest.artifacts)
          restoreStreamPrefix(latest)
          clarificationReply.value = latest.clarification_reply || ''
          historyTurns.value = historyTurns.value.filter(turn => turn.id !== latest.id)
          if (latest.status === 'awaiting_input') {
            pendingClarification.value = latest.pending_clarification
            if (validEventCursor(latest.last_event_sequence)) lastEvent.value = latest.last_event_sequence
            else openRunStream() // Compatibility for an active run on an older backend.
          } else if (latest.stream_prefix && validEventCursor(latest.last_event_sequence)) openRunStream()
        }
      }
      void loadConversationScope(selectedId)
    } catch (failure) {
      if (!current()) return
      if (parked && allowRunRecovery) {
        // A history outage must not drop a live run or overwrite new draft edits.
        applySessionSnapshot({ ...parked, draftQuery: query.value })
        void recoverRun(true)
        void loadConversationScope(selectedId)
      } else {
        if (parked) sessionPool.delete(parked.key)
        error.value = failure instanceof Error ? failure.message : '历史会话加载失败'
      }
    } finally { if (current()) historyLoading.value = false }
  }

  function validEventCursor(value: unknown): value is number {
    return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
  }
  function validPendingClarification(value: unknown, tasks: TurnTask[] = []): value is ConversationClarificationRequest {
    return isConversationClarification(value) && (value.task_id === undefined
      || tasks.some(task => task.task_id === value.task_id && task.status === 'awaiting_input'))
  }
  function validStreamPrefix(value: unknown, tasks: TurnTask[] = []) {
    if (value === undefined || value === null) return true
    if (typeof value !== 'object' || Array.isArray(value)) return false
    const prefix = value as { answer?: unknown; citations?: unknown; task_id?: unknown }
    const task = tasks.find(item => item.status === 'running')
    return Object.keys(prefix).length === (task ? 3 : 2)
      && typeof prefix.answer === 'string' && Array.isArray(prefix.citations)
      && (task ? prefix.task_id === task.task_id : !('task_id' in prefix))
      && (!tasks.length || !!task || prefix.answer === '' && prefix.citations.length === 0)
  }
  function restoreStreamPrefix(data: {
    answer: string; citations: any[]; tasks?: TurnTask[]; last_event_sequence?: number
    stream_prefix?: { answer: string; citations: any[]; task_id?: number } | null
  }) {
    restoreTasks(data.tasks || [])
    const prefix = data.stream_prefix
    answer.value = data.answer + (prefix?.answer ?? '')
    citations.value = prefix?.citations.length ? prefix.citations : data.citations
    if (prefix?.task_id !== undefined) {
      const task = runTasks.value.find(item => item.task_id === prefix.task_id)
      if (task) {
        task.citations = prefix.citations
        const stream = taskStream(task)
        stream.text.value = prefix.answer; stream.initialVisibleChars.value = prefix.answer.length
      }
    }
    if (runTasks.value.some(task => task.status === 'awaiting_input' && task.answer)) updateTaskAnswerText()
    answerInitialVisibleChars.value = answer.value.length
    if (prefix && validEventCursor(data.last_event_sequence)) lastEvent.value = data.last_event_sequence
  }
  function hideHistoryTurn(run: number) {
    historyTurns.value = historyTurns.value.map(turn => turn.id === run
      ? { ...turn, answer_visible: false, answer: '', citations: [], tasks: [],
        clarification_reply: null, pending_clarification: null, stream_prefix: null, artifacts: normalizeRunArtifacts() } : turn)
  }
  const deferredArtifactReads = new Set<number>()
  async function loadDeferredArtifacts(run: number) {
    const turn = historyTurns.value.find(item => item.id === run)
    const epoch = workspaceEpoch, session = sessionEpoch, owner = authenticatedUserId.value
    if (!turn?.artifacts?.reasoningDeferred || turn.answer_visible !== true || deferredArtifactReads.has(run)) return
    const current = () => epoch === workspaceEpoch && session === sessionEpoch && owner === authenticatedUserId.value
      && historyTurns.value.find(item => item.id === run) === turn
    deferredArtifactReads.add(run)
    try {
      const response = await fetch(`/api/conversation/runs/${run}/artifacts/`,
        { credentials: 'same-origin', cache: 'no-store', headers: conversationActivityHeaders })
      if (!current()) return
      if (response.status === 401) { forgetIdentity(); return }
      if (response.status === 403 || response.status === 404) {
        hideHistoryTurn(run)
        return
      }
      if (!response.ok) return
      const payload = await response.json()
      if (current() && isConversationRunArtifacts(payload, turn.tasks?.length) && !payload.reasoning_deferred) {
        turn.artifacts = normalizeRunArtifacts(payload)
      }
    } catch {
      // The authorized summary stays available; the next open can retry.
    } finally {
      deferredArtifactReads.delete(run)
    }
  }

  async function loadEarlierHistory() {
    if (conversationBusy.value || historyLoading.value || !conversationId.value || !historyCursor.value) return
    const area = messageViewport.value, ticket = area?.beginPrepend()
    try { await loadHistory(conversationId.value, historyCursor.value) }
    finally { if (ticket !== undefined) await area?.finishPrepend(ticket) }
  }

  async function loadHistory(selectedId: number | null = null, before: number | null = null) {
    if (conversationMode.value === 'auto') return loadAutomaticHistory(selectedId, before)
    if (conversationMode.value !== 'single') return
    if (running.value || runPending.value || recovering.value || !libraryId.value) return
    closeStream()
    const requestId = ++historyRequest
    const epoch = workspaceEpoch
    const library = libraryId.value
    historyLoading.value = true; error.value = ''
    historyTurns.value = []; historyConversations.value = []; historyCursor.value = null
    conversationId.value = null; answer.value = ''; citations.value = []; runId.value = null
    try {
      const path = selectedId === null ? '' : `${selectedId}/`
      const response = await fetch(`/api/conversation/history/${path}?knowledge_base_id=${encodeURIComponent(library)}${before ? `&before=${before}` : ''}`,
        { credentials: 'same-origin', cache: 'no-store', headers: conversationActivityHeaders })
      if (!response.ok) throw new Error('历史会话不可用或访问已撤销')
      const data = await response.json()
      if (requestId !== historyRequest || epoch !== workspaceEpoch) return
      if (!Array.isArray(data.results) || (selectedId !== null && (data.id !== selectedId || String(data.knowledge_base_id) !== library))) throw new Error('历史会话范围不匹配')
      historyCursor.value = Number.isSafeInteger(data.next_before) && data.next_before > 0 ? data.next_before : null
      if (selectedId === null) historyConversations.value = data.results
      else { conversationId.value = selectedId; historyTurns.value = data.results }
    } catch (failure) {
      if (requestId === historyRequest && epoch === workspaceEpoch) error.value = failure instanceof Error ? failure.message : '历史会话加载失败'
    } finally {
      if (requestId === historyRequest && epoch === workspaceEpoch) historyLoading.value = false
    }
  }

  function acceptStreamEvent(event: Event, commit = true) {
    const sequence = Number((event as MessageEvent).lastEventId || 0)
    if (!Number.isSafeInteger(sequence) || sequence <= 0) return true
    if (sequence <= lastEvent.value || seenStreamEvents.has(sequence)) return false
    if (commit) {
      seenStreamEvents.add(sequence)
      lastEvent.value = sequence
      streamReconnectAttempts = 0
    }
    return true
  }

  function onLibraryChange() {
    clearConversationNavigation()
    cancelExport()
    clearStandardScope()
    workspaceEpoch += 1; sectionRequest += 1; loadingSection.value = false
    historyRequest += 1; historyLoading.value = false; conversationId.value = null
    historyTurns.value = []; historyConversations.value = []; historyCursor.value = null
    accessRequests.value = []; accessStatus.value = ''; reviews.value = []; health.value = null; uploadStatus.value = ''
    accessPage.value = 1; accessHasNext.value = false; accessHasPrevious.value = false
    reviewOffset.value = 0; reviewHasNext.value = false
    entityRequest += 1; entities.value = []; entityGraph.value = null; entityQuery.value = ''
    closeStream()
    seenStreamEvents.clear(); streamRunId = null
    closePreview()
    query.value = ''; results.value = []; answer.value = ''; citations.value = []
    searchNotice.value = ''; searchPending.value = false
    documents.value = []; uploadTasks.value = []; preview.value = null
    documentOffset.value = 0; documentHasNext.value = false
    documentQuery.value = ''; documentStatus.value = ''
    appliedDocumentQuery = ''; appliedDocumentStatus = ''
    runId.value = null; lastEvent.value = 0; running.value = false; cancelling.value = false; runStatus.value = 'idle'
    error.value = ''; refreshSection(activeSection.value)
  }

  async function requestDeleteConversation(item: any, event?: Event) {
    if (conversationMode.value !== 'auto' || !positiveId(item?.id) || deletingConversationId.value !== null
        || !historyConversations.value.some(row => row.id === item.id)) return
    deleteReturnFocus = (event?.currentTarget || document.activeElement) as HTMLElement | null
    const session = sessionEpoch
    deleteTarget.value = { id: item.id, title: item.title }; deleteError.value = ''
    await nextTick()
    if (session === sessionEpoch && deleteTarget.value?.id === item.id && deleteDialog.value && !deleteDialog.value.open) deleteDialog.value.showModal()
  }

  function cancelDeleteConversation() {
    if (!deleteTarget.value && !deleteDialog.value?.open) return
    const dialog = deleteDialog.value, session = sessionEpoch
    if (dialog?.open) dialog.close()
    deleteTarget.value = null
    const focus = deleteReturnFocus; deleteReturnFocus = null
    void nextTick(() => {
      if (session !== sessionEpoch) return
      const active = document.activeElement
      if (active && active !== document.body && active !== focus && active !== dialog && !dialog?.contains(active)) return
      if (focus && focus.isConnected !== false) focus.focus?.()
      else newConversationButton.value?.focus()
    })
  }
  const deleteBackdrop = dialogBackdrop(cancelDeleteConversation)

  function isConversationDeleting(id: number) {
    return deletingConversationId.value === id || fadingConversationIds.value.includes(id)
  }

  function isConversationCollapsing(id: number) {
    return collapsingConversationIds.value.includes(id)
  }

  function removeDeletedConversation(id: number) {
    historyConversations.value = historyConversations.value.filter(item => item.id !== id)
    fadingConversationIds.value = fadingConversationIds.value.filter(item => item !== id)
    collapsingConversationIds.value = collapsingConversationIds.value.filter(item => item !== id)
  }

  async function confirmDeleteConversation() {
    const target = deleteTarget.value
    if (!target || conversationMode.value !== 'auto' || deletingConversationId.value !== null) return
    const requestId = ++deleteRequest, session = sessionEpoch, owner = authenticatedUserId.value
    const current = () => requestId === deleteRequest && session === sessionEpoch
      && owner === authenticatedUserId.value && conversationMode.value === 'auto'
    deletingConversationId.value = target.id
    if (!fadingConversationIds.value.includes(target.id)) {
      fadingConversationIds.value = [...fadingConversationIds.value, target.id]
    }
    deleteError.value = ''
    cancelDeleteConversation()
    try {
      const headers = await csrfHeaders()
      if (!current()) return
      const response = await fetch(`/api/conversation/history/${target.id}/`,
        { method: 'DELETE', credentials: 'same-origin', headers })
      if (!current()) return
      if (response.status === 401) { forgetIdentity(); return }
      if (response.status !== 204) throw new Error(response.status === 409
        ? '请先停止生成，再删除' : '删除对话失败，请重试')
      sidebarRequest += 1; sidebarLoading.value = false
      const nextBg = { ...backgroundRuns.value }
      delete nextBg[target.id]
      backgroundRuns.value = nextBg
      sessionPool.delete(sessionKeyFor(target.id))
      clearConversationUnread(target.id)
      storedDrafts.delete(sessionKeyFor(target.id))
      if (positiveId(authenticatedUserId.value)) writeStoredDrafts(authenticatedUserId.value, Object.fromEntries(storedDrafts))
      if (conversationId.value === target.id) {
        // The server confirmed deletion; invalidate this target even if a detail
        // request is pending. Closing a stream here does not claim cancellation.
        workspaceEpoch += 1; historyRequest += 1; createRequest += 1
        resetConversationScope()
        closeStream(); closePreview(); conversationId.value = null; runId.value = null
        historyTurns.value = []; historyCursor.value = null; historyLoading.value = false
        answer.value = ''; citations.value = []; query.value = ''; currentQuestion.value = ''
        running.value = false; cancelling.value = false; runStatus.value = 'idle'; lastEvent.value = 0
        seenStreamEvents.clear(); streamRunId = null; error.value = ''
      }
      const animateCollapse = typeof window.requestAnimationFrame === 'function'
        && !reduceMotion.value
        && !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
      if (animateCollapse) {
        if (!collapsingConversationIds.value.includes(target.id)) {
          collapsingConversationIds.value = [...collapsingConversationIds.value, target.id]
        }
        const prevTimer = collapseTimers.get(target.id)
        if (prevTimer !== undefined) clearTimeout(prevTimer)
        const timer = setTimeout(() => {
          collapseTimers.delete(target.id)
          if (session !== sessionEpoch || owner !== authenticatedUserId.value) return
          removeDeletedConversation(target.id)
          projectSidebarContext.value += 1
          void loadSidebar(null, { silent: true })
        }, 190)
        ;(timer as { unref?: () => void } | null)?.unref?.()
        collapseTimers.set(target.id, timer)
      } else {
        removeDeletedConversation(target.id)
        projectSidebarContext.value += 1
        void loadSidebar(null, { silent: true })
      }
      pushToast('对话已删除', 'success', 2000)
    } catch (failure) {
      if (current()) {
        fadingConversationIds.value = fadingConversationIds.value.filter(id => id !== target.id)
        collapsingConversationIds.value = collapsingConversationIds.value.filter(id => id !== target.id)
        deleteError.value = failure instanceof TypeError ? '删除对话失败，请检查网络后重试'
          : failure instanceof Error ? failure.message : '删除对话失败，请重试'
      }
    } finally { if (current()) deletingConversationId.value = null }
  }

  // Only HTTP(S) web citations may open in a new tab.
  function isWebCitation(citation: any) {
    return !!citation && citation.kind === 'web' && typeof citation.title === 'string'
      && typeof citation.url === 'string' && /^https?:\/\//i.test(citation.url)
  }
  function webHost(url: string) { try { return new URL(url).hostname } catch { return url } }
  // Word/Excel citations carry their chunk so the preview can mark the cited passage.
  function citationLocator(citation: any) {
    const locator = citation?.locator || {}
    return typeof citation?.source_chunk_id === 'string' ? { ...locator, source_chunk_id: citation.source_chunk_id } : locator
  }
  // The service's final citation array is numbered within each answer, including web evidence.
  function numberedCitations(items: any[]) { return items.map((item, index) => ({ ...item, number: index + 1 })) }
  function canPreviewCitation(citation: any, historical = true) {
    if (!citation || historical && citation.source_available !== true || !positiveId(citation.version_id)
        || !citation.locator || typeof citation.locator !== 'object' || Array.isArray(citation.locator)) return false
    // Word/Excel evidence carries no PDF page binding: it opens the file's parsed-text preview.
    if (!('preview_binding' in citation.locator) && citation.locator.page === undefined
        && citation.locator.artifact_id === undefined) return true
    const binding = citation.locator.preview_binding || citation.locator
    return positiveId(binding.artifact_id) && positiveId(binding.generation) && positiveId(binding.knowledge_base_id)
      && typeof binding.source_sha256 === 'string' && /^[a-f0-9]{64}$/.test(binding.source_sha256)
  }

  async function recoverRun(reconnect = true, confirmPending?: (request: ConversationClarificationRequest) => void) {
    if (!runId.value) return
    const requestedRunId = runId.value
    const epoch = workspaceEpoch
    const library = libraryId.value
    const session = sessionEpoch, owner = authenticatedUserId.value, mode = conversationMode.value
    const selectedConversationId = conversationId.value
    if (reconnect) closeStream()
    else stopRunRecovery()
    const requestId = ++recoveryRequest
    const controller = new AbortController()
    recoveryController = controller; recovering.value = true
    const current = () => requestId === recoveryRequest && epoch === workspaceEpoch
      && library === libraryId.value && runId.value === requestedRunId
      && session === sessionEpoch && owner === authenticatedUserId.value && mode === conversationMode.value
      && selectedConversationId === conversationId.value
    let unavailable = false
    try {
      const response = await fetch(`/api/conversation/runs/${requestedRunId}/`,
        { credentials: 'same-origin', cache: 'no-store', headers: conversationActivityHeaders, signal: controller.signal })
      if (!current()) return
      if (response.status === 401 && mode === 'auto') { forgetIdentity(); return }
      if (!response.ok) {
        unavailable = [401, 403, 404].includes(response.status)
        throw new Error(unavailable ? '运行已不可见或已撤权' : '运行状态暂时不可用')
      }
      const data = await response.json()
      if (!current()) return
      if (!data || data.id !== requestedRunId || !serverRunStatuses.includes(data.status)
          || typeof data.answer !== 'string' || !Array.isArray(data.citations)
          || data.tasks !== undefined && !validTurnTasks(data.tasks)
          || data.artifacts !== undefined && !isConversationRunArtifacts(data.artifacts, data.tasks?.length)
          || !validStreamPrefix(data.stream_prefix, data.tasks)
          || !validEventCursor(data.last_event_sequence)
          || data.status === 'awaiting_input' && data.content_available !== false
            && !validPendingClarification(data.pending_clarification, data.tasks)
          || data.status !== 'awaiting_input' && data.pending_clarification != null
          || data.clarification_reply != null && (typeof data.clarification_reply !== 'string'
            || Array.from(data.clarification_reply).length > 5000)) {
        unavailable = true; throw new Error('运行状态与当前问答不一致，请重新核对')
      }
      if (!terminalRunStatuses.includes(data.status) && (data.content_available === false
          || ['queued', 'running'].includes(data.status) && data.stream_prefix === null)) {
        unavailable = true; throw new Error('运行已不可见或已撤权')
      }
      // A GET triggered by a replayed question may finish after the resumed
      // stream has advanced. Its old waiting state must not close that stream.
      if (eventSource !== null && data.last_event_sequence < lastEvent.value) return
      const replyAvailable = data.content_available !== false && typeof data.clarification_reply === 'string'
      if ('clarification_reply' in data || data.content_available === false) {
        clarificationReply.value = replyAvailable ? data.clarification_reply : ''
        if (!replyAvailable) lastClarificationReceipt.value = null
      }
      if (['completed', 'cancelled', 'failed'].includes(data.status)) {
        resetRunArtifacts()
        runAnchorId.value = data.content_available !== false && positiveId(data.anchor_run_id) ? data.anchor_run_id : null
        restoreRunArtifacts(normalizeRunArtifacts(data.content_available === false ? undefined : data.artifacts))
        restoreTasks(data.content_available === false ? [] : data.tasks || [])
        answer.value = data.content_available === false ? '' : data.answer
        answerInitialVisibleChars.value = answer.value.length
        citations.value = data.content_available === false ? [] : data.citations
        if (data.content_available === false) hideHistoryTurn(requestedRunId)
        historyTurns.value = historyTurns.value.map(turn => {
          if (turn.id !== requestedRunId) return turn
          const visible = turn.answer_visible === true && data.content_available !== false
          return { ...turn, status: data.status, answer: visible ? data.answer : '',
            anchor_run_id: visible ? runAnchorId.value : null,
            citations: visible ? data.citations : [], tasks: visible ? data.tasks || [] : [],
            clarification_reply: visible
              ? ('clarification_reply' in data ? data.clarification_reply : turn.clarification_reply) : null,
            artifacts: normalizeRunArtifacts(visible ? data.artifacts : undefined) }
        })
        lastEvent.value = data.last_event_sequence
        runStatus.value = data.status; running.value = false; closeStream()
        error.value = runFailureLabel(data.error_code)
          || (data.status === 'failed' ? '问答运行失败，请核对来源或重新提问' : '')
        if (data.error_code === 'model_changed') resetChatModel()
      } else if (data.status === 'awaiting_input') {
        runAnchorId.value = positiveId(data.anchor_run_id) ? data.anchor_run_id : null
        if (data.artifacts !== undefined) {
          restoreRunArtifacts(normalizeRunArtifacts(data.artifacts))
        }
        if (data.tasks !== undefined || data.artifacts !== undefined) {
          restoreStreamPrefix(data)
        }
        lastEvent.value = data.last_event_sequence
        closeStream(); running.value = false; runStatus.value = 'awaiting_input'
        pendingClarification.value = data.pending_clarification; error.value = ''
        confirmPending?.(data.pending_clarification)
      } else {
        if (data.stream_prefix && data.last_event_sequence >= lastEvent.value) {
          runAnchorId.value = positiveId(data.anchor_run_id) ? data.anchor_run_id : null
          restoreRunArtifacts(normalizeRunArtifacts(data.artifacts))
          restoreStreamPrefix(data)
        } else if (data.tasks) restoreTasks(data.tasks, true)
        if (reconnect) {
          error.value = ''; runStatus.value = data.status
          openRunStream()
        } else {
          running.value = eventSource !== null
          runStatus.value = eventSource ? data.status : 'disconnected'
          error.value = ''
          if (!eventSource) scheduleAutoReconnect()
        }
      }
    } catch (failure) {
      if (!current()) return
      if (unavailable) {
        answer.value = ''; citations.value = []; lastEvent.value = 0; resetRunArtifacts()
        clarificationReply.value = ''; lastClarificationReceipt.value = null
        hideHistoryTurn(requestedRunId)
        running.value = false
        runStatus.value = mode === 'auto' ? 'unknown' : 'failed'
        closeStream()
        error.value = failure instanceof Error ? failure.message : '无法恢复运行状态'
        if (mode === 'auto') scheduleAutoReconnect()
      } else {
        running.value = false
        runStatus.value = 'disconnected'
        closeStream()
        error.value = ''
        scheduleAutoReconnect()
      }
    } finally {
      if (current()) { recovering.value = false; recoveryController = null }
    }
  }

  function clarificationAnswered(receipt: ClarificationAnswerReceipt, reply: string) {
    const pending = pendingClarification.value
    if (!pending || receipt.run_id !== runId.value || receipt.request_id !== pending.request_id
      || receipt.revision !== pending.revision + 1 || receipt.task_id !== pending.task_id
      || runStatus.value !== 'awaiting_input') return
    closeStream(); lastClarificationReceipt.value = receipt; clarificationReply.value = reply
    pendingClarification.value = null; error.value = ''; runStatus.value = 'queued'
    streamReconnectAttempts = 0
    // Preserve the original run, accepted event IDs, completed steps and cursor.
    openRunStream()
  }

  function openRunStream() {
    if (!runId.value) return
    closeStream()
    if (streamRunId !== runId.value) {
      seenStreamEvents.clear()
      streamRunId = runId.value
    }
    eventSource = new EventSource(`/api/conversation/stream/?run_id=${runId.value}&after=${lastEvent.value}`)
    traceConnection.value++
    running.value = true
    const stream = eventSource
    const epoch = workspaceEpoch, session = sessionEpoch, owner = authenticatedUserId.value
    const mode = conversationMode.value, selected = conversationId.value, requestedRunId = runId.value
    const current = () => eventSource === stream && epoch === workspaceEpoch && session === sessionEpoch
      && owner === authenticatedUserId.value && mode === conversationMode.value
      && selected === conversationId.value && requestedRunId === runId.value
    const failStream = (message = '问答事件无效') => {
      if (!current()) return
      settleRunSteps('failed'); runComparison.value = null
      runStatus.value = 'failed'; running.value = false; error.value = message; closeStream()
    }
    eventSource.addEventListener('task', event => {
      if (!current() || !acceptStreamEvent(event, false)) return
      let payload: unknown
      try { payload = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      if (!positiveId(Number((event as MessageEvent).lastEventId)) || !validTurnTask(payload) || !receiveTask(payload)) { failStream(); return }
      acceptStreamEvent(event)
    })
    eventSource.addEventListener('step', (event) => {
      if (!current() || !acceptStreamEvent(event, false)) return
      let payload: unknown
      try { payload = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      if (!positiveId(Number((event as MessageEvent).lastEventId)) || !isConversationStepEvent(payload)
          || !applyRunStep(payload)) { failStream(); return }
      acceptStreamEvent(event)
      if (payload.step_id === 'answer_generation' && payload.status === 'started') {
        running.value = true; runStatus.value = 'running'
      }
    })
    eventSource.addEventListener('reasoning', event => {
      if (!current() || !acceptStreamEvent(event, false)) return
      let payload: unknown
      try { payload = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      if (!positiveId(Number((event as MessageEvent).lastEventId)) || !isConversationReasoningEvent(payload)
          || !applyRunReasoning(payload)) { failStream(); return }
      acceptStreamEvent(event)
    })
    eventSource.addEventListener('business_tool', event => {
      if (!current() || !acceptStreamEvent(event, false)) return
      let payload: unknown
      try { payload = JSON.parse((event as MessageEvent).data) } catch { return }
      const seq = Number((event as MessageEvent).lastEventId)
      if (!positiveId(seq) || !isBusinessToolEvent(payload)) return
      if (applyRunActivity(businessToolToActivity(payload, seq))) acceptStreamEvent(event)
    })
    eventSource.addEventListener('business_refresh', event => {
      if (!current() || !acceptStreamEvent(event, false)) return
      let payload: unknown
      try { payload = JSON.parse((event as MessageEvent).data) } catch { return }
      const seq = Number((event as MessageEvent).lastEventId)
      if (!positiveId(seq) || !isBusinessRefreshEvent(payload)) return
      if (applyRunActivity(businessRefreshToActivity(payload, seq))) acceptStreamEvent(event)
    })
    eventSource.addEventListener('activity', event => {
      if (!current() || !acceptStreamEvent(event, false)) return
      let payload: unknown
      try { payload = JSON.parse((event as MessageEvent).data) } catch { return }
      const seq = Number((event as MessageEvent).lastEventId)
      if (!positiveId(seq) || !isConversationActivityEvent(payload, seq)) return
      if (applyRunActivity(payload)) acceptStreamEvent(event)
    })
    eventSource.addEventListener('clarification', (event) => {
      if (!current() || !acceptStreamEvent(event, false)) return
      let payload: unknown
      try { payload = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      if (!isConversationClarification(payload) || !belongsToTurn(payload.task_id, runTasks.value.length)) { failStream(); return }
      acceptStreamEvent(event)
      if (lastClarificationReceipt.value?.request_id === payload.request_id
        && lastClarificationReceipt.value.revision > payload.revision) return
      // This can also be an old replayed question. Verify current pending state
      // before displaying inputs or closing a stream that is already resuming.
      if (pendingClarification.value?.request_id !== payload.request_id
        || pendingClarification.value.revision !== payload.revision) pendingClarification.value = null
      runStatus.value = 'awaiting_input'; running.value = false
      void recoverRun(false)
    })
    eventSource.addEventListener('clarification_answered', (event) => {
      if (!current() || !acceptStreamEvent(event, false)) return
      let receipt: unknown
      try { receipt = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      if (!isClarificationAnswerReceipt(receipt) || receipt.run_id !== requestedRunId
          || !belongsToTurn(receipt.task_id, runTasks.value.length)) { failStream(); return }
      acceptStreamEvent(event); lastClarificationReceipt.value = receipt
      pendingClarification.value = null; runStatus.value = 'queued'; running.value = true
    })
    eventSource.addEventListener('comparison', (event) => {
      if (!current() || !acceptStreamEvent(event, false)) return
      let payload: unknown
      try { payload = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      if (!positiveId(Number((event as MessageEvent).lastEventId)) || !isConversationComparison(payload)
          || runComparison.value !== null) { failStream(); return }
      acceptStreamEvent(event); runComparison.value = payload
    })
    eventSource.addEventListener('retrieval', (event) => {
      if (!current()) return
      if (!acceptStreamEvent(event)) return
      if (runStatus.value !== 'awaiting_input') runStatus.value = 'retrieving'
    })
    eventSource.addEventListener('answer', (event) => {
      if (!current()) return
      if (!acceptStreamEvent(event, false)) return
      let data: any
      try { data = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      if (!data || typeof data.text !== 'string') { failStream(); return }
      if ((runTasks.value.length || data.task_id !== undefined) && (!validTaskId(data.task_id) || !runTasks.value.some(task => task.task_id === data.task_id && task.status === 'running'))) { failStream(); return }
      acceptStreamEvent(event)
      if (data.task_id !== undefined) taskStream(runTasks.value.find(task => task.task_id === data.task_id)!).text.value += data.text
      answer.value += data.text; runStatus.value = 'answering'
    })
    eventSource.addEventListener('citation', (event) => {
      if (!current()) return
      if (!acceptStreamEvent(event, false)) return
      let data: any
      try { data = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      if (!data || !Array.isArray(data.citations)) { failStream(); return }
      if ((runTasks.value.length || data.task_id !== undefined) && (!validTaskId(data.task_id) || !runTasks.value.some(task => task.task_id === data.task_id && task.status === 'running'))) { failStream(); return }
      acceptStreamEvent(event)
      if (data.task_id !== undefined) runTasks.value = runTasks.value.map(task => task.task_id === data.task_id ? { ...task, citations: data.citations } : task)
      citations.value = data.citations
    })
    eventSource.addEventListener('complete', (event) => {
      if (!current()) return
      if (!acceptStreamEvent(event, false)) return
      let data: any
      try { data = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      if (!data || typeof data.answer !== 'string' || !Array.isArray(data.citations)
          || runTasks.value.length > 0 && (!Array.isArray(data.tasks) || data.tasks.length !== runTasks.value.length)
          || data.tasks !== undefined && (!validTurnTasks(data.tasks) || data.tasks.some((task: TurnTask) => task.status !== 'completed'))) {
        failStream(); return
      }
      acceptStreamEvent(event)
      if (data.tasks) {
        restoreTasks(data.tasks, true)
        clearRestrictedTaskArtifacts(data.tasks)
      }
      answer.value = data.answer; citations.value = data.citations
      runAnchorId.value = positiveId(data.anchor_run_id) ? data.anchor_run_id : null
      settleRunSteps('completed')
      runStatus.value = 'completed'; running.value = false; closeStream()
      if (mode === 'auto' && selected) {
        snapshotCurrentSession()
        void loadSidebar()
        notifyBroadcastSidebar()
      }
    })
    eventSource.addEventListener('cancelled', (event) => {
      if (!current()) return
      if (!acceptStreamEvent(event, false)) return
      let payload: any
      try { payload = JSON.parse((event as MessageEvent).data) } catch { failStream(); return }
      acceptStreamEvent(event)
      runAnchorId.value = positiveId(payload?.anchor_run_id) ? payload.anchor_run_id : null
      if (['access_revoked', 'cancelled_or_access_revoked', 'identity_disabled', 'source_deleted'].includes(payload?.reason)) {
        answer.value = ''; citations.value = []; resetRunArtifacts()
        clarificationReply.value = ''; lastClarificationReceipt.value = null
        hideHistoryTurn(requestedRunId)
        error.value = '问答来源或访问权限已撤销，内容已隐藏'
      }
      if (payload?.reason === 'model_changed') {
        error.value = '模型已变更，生成中断。请选择可用模型后重新发送。'
        resetChatModel()
      }
      settleRunSteps('cancelled')
      runStatus.value = 'cancelled'; running.value = false; closeStream()
      if (mode === 'auto' && selected) {
        snapshotCurrentSession()
        void loadSidebar()
        notifyBroadcastSidebar()
      }
    })
    eventSource.addEventListener('error', (event) => {
      if (!current()) return
      // A named server error carries a persisted sequence and payload.  A
      // transport error has no event id/data and is handled by status query.
      const messageEvent = event as MessageEvent
      if (messageEvent.lastEventId && !acceptStreamEvent(event)) return
      if (messageEvent.data) {
        let detail = '问答运行失败'
        try {
          const payload = JSON.parse(messageEvent.data)
          runAnchorId.value = positiveId(payload?.anchor_run_id) ? payload.anchor_run_id : null
          const code = payload?.error_code ?? payload?.code
          detail = runFailureLabel(code) || (code == null
            ? runFailureLabel(payload?.detail) || (typeof payload?.detail === 'string' && payload.detail ? payload.detail : detail)
            : detail)
        } catch { /* transport payload */ }
        failStream(detail); return
      }
      if (running.value) {
        error.value = ''; runStatus.value = 'disconnected'
        running.value = false; closeStream()
        if (streamReconnectAttempts < 2) {
          streamReconnectAttempts += 1
          void recoverRun(true)
        } else {
          scheduleAutoReconnect()
        }
      }
    })
  }

  async function ask() {
    if (conversationMode.value === 'auto' && (!chatModelReady.value || !selectedChatModel.value)) {
      error.value = '请选择当前可用的对话模型后发送。'
      return
    }
    if (!isAuthenticated.value || !positiveId(authenticatedUserId.value) || !conversationMode.value || conversationBusy.value || historyLoading.value || !query.value.trim()
        || conversationMode.value === 'single' && !libraryId.value) {
      // An empty box simply does nothing: the box is cleared the moment a question is sent, so a
      // second Enter (or the form's own submit) right after sending must not raise an error.
      return
    }
    const scope: ReturnType<typeof standardQueryOptions> = conversationMode.value === 'auto' ? {} : standardQueryOptions()
    if ((scope.applicable_project_id || scope.region_code || scope.purpose_code)
        && !(scope.applicable_project_id && scope.region_code && scope.purpose_code)) {
      error.value = '限定标准适用范围进行问答时，请同时选择项目依据并填写地域和用途代码'
      return
    }
    const requestedModel = conversationMode.value === 'auto' && selectedChatModel.value
      ? { ...selectedChatModel.value } : null
    closePreview()
    if (conversationMode.value === 'auto' && positiveId(runId.value) && currentQuestion.value
        && terminalRunStatuses.includes(runStatus.value)) {
      // Retain words already delivered in this tab. These never become model
      // memory; reopening history obtains fresh source permissions from HTTP.
      historyTurns.value = [{ id: runId.value, status: runStatus.value, scope_mode: 'auto',
        anchor_run_id: runAnchorId.value,
        question: currentQuestion.value, answer: answer.value, answer_visible: true, available: false,
        clarification_reply: clarificationReply.value,
        artifacts: { steps: runSteps.value.map(step => ({ ...step })), activities: runActivities.value.map(item => ({ ...item })), comparison: runComparison.value, reasoningDeferred: false },
        citations: citations.value, tasks: runTasks.value.map(task => ({ ...task })) }, ...historyTurns.value.filter(item => item.id !== runId.value)]
    }
    closeStream(); seenStreamEvents.clear(); streamRunId = null; streamReconnectAttempts = 0
    currentQuestion.value = ''; historyRequest += 1
    runId.value = null
    answer.value = ''; citations.value = []; error.value = ''
    running.value = true; runStatus.value = 'creating'; lastEvent.value = 0
    const epoch = workspaceEpoch
    const question = query.value.trim()
    // The box empties at once for the next message; a failed send puts the draft back.
    query.value = ''; currentQuestion.value = question
    void nextTick(resizeComposer)
    const knowledgeBaseId = Number(libraryId.value)
    const selectedConversationId = conversationId.value
    let expectedConversationId = selectedConversationId
    const session = sessionEpoch, owner = authenticatedUserId.value, mode = conversationMode.value
    const requestId = ++createRequest
    scopeRequest += 1; projectPickerContext.value += 1
    const draftProjectId = selectedProject.value?.id ?? null
    const current = () => epoch === workspaceEpoch && session === sessionEpoch && owner === authenticatedUserId.value
      && mode === conversationMode.value && requestId === createRequest && expectedConversationId === conversationId.value
    try {
      let scopeSelection: ConversationSelection | undefined
      if (mode === 'auto' && selectedConversationId !== null) {
        const metadata = await readConversationScope(selectedConversationId, current)
        if (!current() || !metadata) return
        if (metadata.project_id !== null || metadata.scope_definition.mode !== 'all') {
          scopeSelection = { version: 'conversation-selection/v1', conversation_revision: metadata.conversation_revision,
            project_id: metadata.project_id, project_revision: metadata.project_revision, scope_definition: { version: 1, mode: 'all' } }
        }
      } else if (mode === 'auto' && selectedGroup.value) {
        scopeSelection = { version: 'conversation-selection/v1', conversation_revision: null, project_id: null, project_revision: null,
          scope_definition: { version: 1, mode: 'group', group_id: selectedGroup.value.id } }
      } else if (mode === 'auto' && draftProjectId !== null) {
        const project = await readSelectedProject(draftProjectId, current)
        if (!current() || !project) return
        selectedProject.value = project
        if (project.scope_status !== 'available') throw new Error('项目资料当前不可用于问答，请检查资料权限或重新选择项目')
        scopeSelection = { version: 'conversation-selection/v1', conversation_revision: null,
          project_id: project.id, project_revision: project.revision, scope_definition: { version: 1, mode: 'all' } }
      }
      const headers = await csrfHeaders()
      if (!current()) return
      const response = await fetch('/api/conversation/runs/', {
        method: 'POST', credentials: 'same-origin',
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify({ question,
          ...(requestedModel ? { model_choice: requestedModel } : {}),
          ...(mode === 'single' ? { knowledge_base_id: knowledgeBaseId, ...scope,
            ...(scope.as_of ? { temporal_mode: 'historical' } : {}) } : {}),
          ...(scopeSelection ? { scope_selection: scopeSelection } : {}),
          ...(selectedConversationId === null ? {} : { conversation_id: selectedConversationId }) })
      })
      const sameOwnerAuto = session === sessionEpoch && owner === authenticatedUserId.value && mode === 'auto' && isAuthenticated.value
      if (!current()) {
        if (sameOwnerAuto && response.ok) {
          try {
            const bgRun = await response.json()
            if (sameOwnerAuto && bgRun && positiveId(bgRun.id) && positiveId(bgRun.conversation_id)
                && serverRunStatuses.includes(bgRun.status) && !terminalRunStatuses.includes(bgRun.status)) {
              const cid = bgRun.conversation_id as number
              backgroundRuns.value = {
                ...backgroundRuns.value,
                [cid]: { conversationId: cid, sessionKey: sessionKeyFor(cid), runId: bgRun.id, status: bgRun.status, lastEvent: 0 },
              }
              scheduleBackgroundPoll(800)
              void loadSidebar(); notifyBroadcastSidebar()
            }
          } catch { /* ignore background creation tracking parse error */ }
        }
        return
      }
      if (response.status === 401 && mode === 'auto') { forgetIdentity(); return }
      if (!response.ok) {
        let detail = ''
        try { const rejected = await response.json(); if (typeof rejected?.detail === 'string') detail = rejected.detail } catch { /* fixed fallback */ }
        if (!current()) return
        if (detail === 'model_changed' || detail === 'model_unavailable') {
          resetChatModel()
          throw new Error('所选模型已失效或停用，请重新选择可用模型后发送。')
        }
        if (detail === 'embedding_rebuild_required') throw new Error('资料正在等待重新索引，请稍后重试。')
        if (detail === 'Multiple enabled business templates for this task kind') throw new Error('基础模板配置存在冲突，请联系管理员。')
        if (response.status === 429) {
          throw new Error('当前并行问答已达上限或请求过快，请等待任一会话完成或停止后再发。')
        }
        throw new Error(response.status === 409 && mode === 'auto'
          ? '对话、资料范围或配置已变化，请重新发送' : '无法创建问答运行')
      }
      const run = await response.json()
      if (!current()) return
      if (!run || !positiveId(run.id) || !positiveId(run.conversation_id) || !serverRunStatuses.includes(run.status)
          || selectedConversationId !== null && run.conversation_id !== selectedConversationId
          || mode === 'auto' && (run.scope_mode !== 'auto' || run.knowledge_base_id !== null)) {
        throw new Error('问答响应与当前会话不匹配')
      }
      runId.value = run.id; runStatus.value = run.status
      expectedConversationId = run.conversation_id; conversationId.value = run.conversation_id
      currentQuestion.value = question
      if (mode === 'auto') {
        sessionPool.delete('draft')
        storedDrafts.delete('draft')
        persistDraftsToStorage()
      }
      openRunStream()
      if (mode === 'auto') { projectSidebarContext.value += 1; void loadSidebar(); notifyBroadcastSidebar() }
    } catch (failure) {
      if (!current()) return
      running.value = false; runStatus.value = 'failed'; error.value = failure instanceof Error ? failure.message : '问答服务暂不可用'
      if (!runId.value) {
        currentQuestion.value = ''
        if (!query.value.trim()) { query.value = question; void nextTick(resizeComposer) }
      }
    }
  }

  async function cancelAsk() {
    if (!runId.value || cancelling.value) return
    const requestedRunId = runId.value
    const epoch = workspaceEpoch
    const library = libraryId.value
    const session = sessionEpoch, owner = authenticatedUserId.value, mode = conversationMode.value
    const selected = conversationId.value
    const current = () => epoch === workspaceEpoch && library === libraryId.value && runId.value === requestedRunId
      && session === sessionEpoch && owner === authenticatedUserId.value && mode === conversationMode.value
      && selected === conversationId.value
    stopRunRecovery(); cancelling.value = true
    let reconcile = false
    try {
      const headers = await csrfHeaders()
      if (!current()) return
      const response = await fetch(`/api/conversation/runs/${requestedRunId}/cancel/`, { method: 'POST', credentials: 'same-origin', headers })
      if (!current()) return
      if (response.status === 401 && mode === 'auto') { forgetIdentity(); return }
      if (!response.ok) {
        if ([401, 403, 404].includes(response.status)) {
          answer.value = ''; citations.value = []; lastEvent.value = 0; resetRunArtifacts()
          clarificationReply.value = ''; lastClarificationReceipt.value = null
          hideHistoryTurn(requestedRunId)
          runStatus.value = 'failed'; running.value = false; closeStream()
          error.value = '运行已不可见或已撤权，内容已隐藏'
          return
        }
        throw new Error('取消尚未完成')
      }
      const data = await response.json()
      if (!current()) return
      if (!data || data.id !== requestedRunId || data.status !== 'cancelled') {
        throw new Error('尚未确认问答已停止')
      }
      settleRunSteps('cancelled'); runComparison.value = null
      runAnchorId.value = positiveId(data.anchor_run_id) ? data.anchor_run_id : null
      runStatus.value = data.status; running.value = false; error.value = ''; closeStream()
      historyTurns.value = historyTurns.value.map(turn => turn.id === requestedRunId
        ? { ...turn, status: data.status, anchor_run_id: runAnchorId.value } : turn)
      if (mode === 'auto') void loadSidebar()
    } catch (failure) {
      if (current() && !terminalRunStatuses.includes(runStatus.value)) {
        error.value = failure instanceof Error ? failure.message : '取消失败'
        reconcile = true
      }
    } finally {
      if (current()) {
        cancelling.value = false
        if (reconcile) void recoverRun(false)
      }
    }
  }

  async function changeDocumentPage(direction: number) {
    if (loadingSection.value || ![-1, 1].includes(direction)
        || (direction === -1 && documentOffset.value === 0)
        || (direction === 1 && (!documentHasNext.value || documentOffset.value >= 1_000_000))) return
    documentOffset.value += direction * 50
    await refreshSection('documents')
  }

  async function applyDocumentFilters() {
    appliedDocumentQuery = documentQuery.value.trim()
    appliedDocumentStatus = documentStatus.value
    documentOffset.value = 0
    await refreshSection('documents')
  }

  async function refreshSection(section = activeSection.value) {
    if (conversationMode.value !== 'single' || !libraryId.value) return
    const epoch = workspaceEpoch
    const requestId = ++sectionRequest
    loadingSection.value = true
    error.value = ''
    const target = section === 'documents' || section === 'workspace' ? documents
      : section === 'uploads' ? uploadTasks : section === 'access' ? accessRequests
      : section === 'reviews' ? reviews : null
    if (target) target.value = []
    if (target === documents) documentHasNext.value = false
    try {
      if (section === 'entities') {
        await searchEntities()
        return
      }
      if (section === 'operations' || section === 'evidence-workflow') return
      const url = section === 'documents' || section === 'workspace'
        ? `/api/documents/?${new URLSearchParams({ knowledge_base_id: libraryId.value,
          limit: '50', offset: String(section === 'workspace' ? 0 : documentOffset.value),
          q: section === 'workspace' ? '' : appliedDocumentQuery,
          status: section === 'workspace' ? '' : appliedDocumentStatus })}`
        : section === 'uploads' ? `/api/ingestion/tasks/?knowledge_base_id=${libraryId.value}`
        : section === 'access' ? `/api/access-requests/?knowledge_base_id=${encodeURIComponent(libraryId.value)}&page=${accessPage.value}`
        : section === 'reviews' ? `/api/reviews/?${new URLSearchParams({ knowledge_base_id: libraryId.value, limit: '20', offset: String(reviewOffset.value) })}` : '/api/health/'
      const response = await fetch(url, { credentials: 'same-origin' })
      if (!response.ok) throw new Error('暂时无法刷新该区域或访问已撤销')
      const data = await response.json()
      if (epoch !== workspaceEpoch || requestId !== sectionRequest) return
      if (section === 'reviews') {
        const rows = Array.isArray(data.results) ? data.results : []
        if (rows.some(item => Number(item.knowledge_base_id) !== Number(libraryId.value))) {
          throw new Error('审核响应与当前知识库不一致')
        }
        reviews.value = rows; reviewHasNext.value = data.has_next === true
      } else if (target) target.value = data.results || []
      else health.value = data
      if (target === documents) documentHasNext.value = data.has_next === true
      if (section === 'access') {
        accessHasNext.value = Boolean(data.next); accessHasPrevious.value = Boolean(data.previous)
      }
    } catch (failure) {
      if (epoch === workspaceEpoch && requestId === sectionRequest) {
        error.value = failure instanceof Error ? failure.message : '暂时无法刷新该区域或访问已撤销'
      }
    } finally {
      if (epoch === workspaceEpoch && requestId === sectionRequest) loadingSection.value = false
    }
  }

  async function actOnParse(task: any, action: string) {
    if (parsePending.value !== null) return
    const operation = ['approve', 'reject'].includes(action) ? 'review' : action
    if (!['review', 'publish', 'retry', 'cancel'].includes(operation)
        || !task.actions?.includes(operation)) return
    const epoch = workspaceEpoch
    parsePending.value = task.id; error.value = ''; uploadStatus.value = ''
    try {
      const headers = await csrfHeaders()
      if (epoch !== workspaceEpoch) return
      const response = await fetch(`/api/ingestion/tasks/${task.id}/${operation === 'cancel' ? '' : `${operation}/`}`, {
        method: operation === 'cancel' ? 'DELETE' : 'POST', credentials: 'same-origin',
        headers: { ...headers, 'Content-Type': 'application/json' },
        ...(operation === 'review' ? { body: JSON.stringify({ approved: action === 'approve', notes: task.reviewNotes || '' }) } : {})
      })
      if (epoch !== workspaceEpoch) return
      if (!response.ok) throw new Error(response.status === 404
        ? '任务不可见或权限已撤销' : '操作未完成，任务状态或质量检查不满足要求，请刷新后核对')
      uploadStatus.value = '操作已完成，正在刷新任务状态'
      await refreshSection('uploads')
    } catch (failure) {
      if (epoch === workspaceEpoch) error.value = failure instanceof Error ? failure.message : '任务操作失败'
    } finally { parsePending.value = null }
  }

  function selectSection(section: string) {
    if (conversationMode.value !== 'single') return
    activeSection.value = section; refreshSection(section)
  }

  async function searchEntities() {
    const requestId = ++entityRequest
    entities.value = []; entityGraph.value = null
    if (!entityQuery.value.trim() || !libraryId.value) return
    try {
      const response = await fetch(`/api/entities/?q=${encodeURIComponent(entityQuery.value.trim())}&knowledge_base_id=${libraryId.value}`, { credentials: 'same-origin' })
      if (!response.ok) throw new Error('实体查询失败，请检查访问权限')
      const data = await response.json()
      if (requestId === entityRequest) entities.value = data.results || []
    } catch (failure) {
      if (requestId === entityRequest) error.value = failure instanceof Error ? failure.message : '实体查询失败'
    }
  }

  async function openEntity(entityId: number, hops = 1) {
    const requestId = ++entityRequest
    entityGraph.value = null
    try {
      const filter = relationType.value ? `&relation_type=${encodeURIComponent(relationType.value)}` : ''
      const response = await fetch(`/api/entities/${entityId}/?hops=${hops}&knowledge_base_id=${libraryId.value}${filter}`, { credentials: 'same-origin' })
      if (!response.ok) throw new Error('实体证据不可用')
      const data = await response.json()
      if (requestId === entityRequest) entityGraph.value = data.results
    } catch (failure) {
      if (requestId === entityRequest) error.value = failure instanceof Error ? failure.message : '实体证据不可用'
    }
  }

  function changeRelationType() { entityRequest += 1; entityGraph.value = null }
  function clearEntityResults() { entityRequest += 1; entities.value = []; entityGraph.value = null; closePreview() }

  function nodePoint(nodeId: number) {
    const index = entityGraph.value?.nodes?.findIndex((node: any) => node.id === nodeId) ?? -1
    const safeIndex = index < 0 ? 0 : index
    return { x: 50 + (safeIndex % 4) * 88, y: 42 + Math.floor(safeIndex / 4) * 72 }
  }

  async function decideAccess(request: any, action: 'approve' | 'reject') {
    if (request.knowledge_base_id && Number(request.knowledge_base_id) !== Number(libraryId.value)) return
    const epoch = workspaceEpoch
    try {
      const library = libraries.value.find(item => String(item.id) === String(request.knowledge_base_id))
      const expected = Number(request.policy_version || library?.policy_version || 0)
      if (!expected) throw new Error('缺少当前授权策略版本')
      const headers = await csrfHeaders()
      if (epoch !== workspaceEpoch) return
      const response = await fetch(`/api/access-requests/${request.id}/${action}/`, {
        method: 'POST', credentials: 'same-origin',
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify({ expected_version: expected, expected_project_version: request.project_policy_version }),
      })
      if (!response.ok) throw new Error(await accessFailureMessage(response, action === 'approve' ? '批准失败' : '拒绝失败'))
      if (epoch === workspaceEpoch) await refreshSection('access')
    } catch (failure) {
      if (epoch === workspaceEpoch) error.value = failure instanceof Error ? failure.message : '权限操作失败'
    }
  }

  async function requestActionAccess() {
    if (requestingAccess.value || !currentLibrary.value) return
    const epoch = workspaceEpoch
    const library = currentLibrary.value
    const action = requestedAction.value
    if (!['download', 'export'].includes(action)) return
    requestingAccess.value = true; error.value = ''; accessStatus.value = ''
    try {
      const headers = await csrfHeaders()
      if (epoch !== workspaceEpoch) return
      const response = await fetch(`/api/knowledge-bases/${library.id}/access-requests/`, {
        method: 'POST', credentials: 'same-origin',
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_id: library.project, action, requested_role: 'reader', clearance: library.security_level })
      })
      if (epoch !== workspaceEpoch) return
      if (!response.ok) throw new Error('权限申请未提交，请检查当前知识库或稍后重试')
      accessStatus.value = '申请已提交，审批通过前不会授予此动作权限'
      await refreshSection('access')
    } catch (failure) {
      if (epoch === workspaceEpoch) error.value = failure instanceof Error ? failure.message : '权限申请失败'
    } finally { requestingAccess.value = false }
  }

  function cancelExport() {
    exportController?.abort(); exportController = null; exportPending.value = false
  }

  async function exportDocuments(versionIds: number[]) {
    if (exportPending.value || !currentLibrary.value || !Array.isArray(versionIds)) return
    const ids = [...new Set(versionIds.filter((id) => Number.isSafeInteger(id) && id > 0))]
    if (!ids.length || ids.length > 100) {
      error.value = '当前页没有可导出的版本，或导出数量超过上限'
      return
    }
    const epoch = workspaceEpoch
    const library = libraryId.value
    const controller = new AbortController()
    exportController = controller
    exportPending.value = true; error.value = ''
    try {
      const headers = await csrfHeaders()
      if (epoch !== workspaceEpoch) return
      const response = await fetch('/api/documents/exports/', {
        method: 'POST', credentials: 'same-origin', signal: controller.signal,
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify({ knowledge_base_id: Number(library), version_ids: ids }),
      })
      if (epoch !== workspaceEpoch) return
      if (!response.ok) {
        let detail = ''
        try { detail = (await response.json()).detail || '' } catch (_) { /* binary/error response */ }
        throw new Error(detail === 'Export too large' ? '导出内容超过大小上限' : '导出不可用，权限可能已变化')
      }
      const blob = await response.blob()
      if (epoch !== workspaceEpoch) return
      const size = Number(response.headers.get('Content-Length'))
      if (response.headers.get('Content-Type') !== 'application/zip'
          || !Number.isSafeInteger(size) || size < 1 || blob.size !== size) {
        throw new Error('导出响应不完整，请重新导出')
      }
      const objectUrl = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = objectUrl
      anchor.download = `knowledge-base-${library}.zip`
      anchor.click()
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 0)
    } catch (failure) {
      if (epoch === workspaceEpoch) error.value = failure instanceof Error ? failure.message : '导出失败'
    } finally {
      if (exportController === controller) { exportController = null; exportPending.value = false }
    }
  }

  async function changeAccessPage(direction: number) {
    if (loadingSection.value || ![-1, 1].includes(direction)
        || direction === 1 && !accessHasNext.value
        || direction === -1 && !accessHasPrevious.value) return
    accessPage.value += direction
    await refreshSection('access')
  }

  async function changeReviewPage(direction: number) {
    if (loadingSection.value || ![-1, 1].includes(direction)
        || direction === -1 && reviewOffset.value === 0
        || direction === 1 && !reviewHasNext.value) return
    reviewOffset.value += direction * 20
    await refreshSection('reviews')
  }

  async function updateReview(review: any, decision: 'accepted' | 'rejected' | 'deferred' | 'retry') {
    if (review.knowledge_base_id && Number(review.knowledge_base_id) !== Number(libraryId.value)) return
    const epoch = workspaceEpoch
    try {
      if (decision === 'retry' && review.decision !== 'deferred') return
      const headers = await csrfHeaders()
      if (epoch !== workspaceEpoch) return
      const response = await fetch(`/api/reviews/${review.id}/`, {
        method: 'PUT', credentials: 'same-origin',
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify({ decision, ...(Number.isSafeInteger(review.revision)
          ? { expected_revision: review.revision } : {}) }),
      })
      if (!response.ok) throw new Error('审核提交失败')
      if (epoch === workspaceEpoch) await refreshSection('reviews')
    } catch (failure) {
      if (epoch === workspaceEpoch) error.value = failure instanceof Error ? failure.message : '审核提交失败'
    }
  }

  async function previewVersion(versionId: number, locator: any = {}) {
    const owner = authenticatedUserId.value, context = messageContextKey.value
    if (conversationMode.value === 'auto') await openPreview(versionId, locator)
    else if (conversationMode.value === 'single') await openPreview(versionId, locator, Number(libraryId.value))
    await nextTick()
    if (owner === authenticatedUserId.value && context === messageContextKey.value) previewLayout.value?.reopen()
  }

  async function previewWorkspaceFile(versionId: number, knowledgeBaseId: number) {
    if (conversationMode.value !== 'auto' || activeSection.value !== 'files'
        || !positiveId(versionId) || !positiveId(knowledgeBaseId)) return
    await openPreview(versionId, {}, knowledgeBaseId)
  }

  async function previewGroupFile(versionId: number) {
    if (conversationMode.value !== 'auto' || activeSection.value !== 'groups' || !positiveId(versionId)) return
    await openPreview(versionId)
  }
  function closeGroupPreview() {
    closePreview()
    if (activeSection.value === 'groups') groupWorkspace.value?.restoreAfterPreview()
  }

  async function refreshInstallation() {
    const session = sessionEpoch, attempt = ++installationCheck.value
    checkingSession.value = true; error.value = ''
    const current = () => session === sessionEpoch && attempt === installationCheck.value
    try {
      const response = await fetch('/api/installation/status/', { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(15_000) })
      if (!current()) return
      const data: unknown = response.status === 200 ? await response.json() : null
      if (!current()) return
      if (!data || typeof data !== 'object' || Array.isArray(data) || Object.keys(data).length !== 1
          || !('status' in data) || !['uninitialized', 'initialized', 'recovery_required'].includes(String(data.status))) throw new Error('无法确认安装状态，请刷新或联系部署维护人员')
      installationStatus.value = data.status as 'uninitialized' | 'initialized' | 'recovery_required'
      if (data.status === 'uninitialized') {
        if (window.location.pathname !== '/startup') window.history.replaceState(window.history.state, '', '/startup')
      } else if (data.status === 'initialized') {
        if (window.location.pathname === '/startup') window.history.replaceState(window.history.state, '', '/')
        const username = await syncIdentity(session)
        if (session === sessionEpoch && username) await enterWorkspace(session)
      }
    } catch (failure) {
      if (current()) { installationStatus.value = 'unavailable'; error.value = failure instanceof Error ? failure.message : '安装状态暂不可用' }
    } finally {
      if (attempt === installationCheck.value) checkingSession.value = false
    }
  }
  function installationCompleted() {
    loginAfterLogout.value = true
    void refreshInstallation()
  }
  onBeforeUnmount(() => { installationCheck.value += 1; clearReconnectTimer() })
  void refreshInstallation()
  return {
    installationStatus, installationCheck, refreshInstallation, installationCompleted, mustChangePassword,
    selectedChatModel, chatModelReady, chatModelContext, resetChatModel, selectChatModel,
    messageContextKey, messageViewport, loadEarlierHistory, previewLayout, copyAnswer, copiedAnswerId, answerCopyError, submitComposerForm, sendComposerButton, blurComposer,
    selectedProject, conversationScope, projectPickerContext, selectConversationProject, conversationWelcome, timeGreeting, topBarBusy, conversationRangeLabel,
    isWebCitation, webHost, managementSections, managementCategories, managementCategory, personalArea, workspaceArea, breadcrumbRoot, breadcrumbTitle, breadcrumbSubTitle, clickBreadcrumbRoot, clickBreadcrumbCategory, commandPaletteOpen, openCommandPalette, closeCommandPalette, navigateFromCommandPalette,
    appearanceChoices, chatPrompts, useChatPrompt, managementPage, selectManagementPage, returnFromManagement, leaveAccountMenu, deleteBackdrop,
    automaticUploadDialog, fileWorkspace, groupWorkspace, activeUploads, activeUploadCount, openAutomaticUpload, openUploadQueue, openAskFromUpload, automaticUploadAssigned, showUploadProgress, previewGroupFile, closeGroupPreview,
    openGroupUpload, automaticGroupShared, pendingGroupInvitation, reviewGroupInvitation,
    selfPasswordChange, openSelfPasswordChange, passwordChanged, mfaEnabled, securityChanged,
    authenticatedRole, conversationMode, retryIdentity, forgetIdentity, selectWorkspaceSection, previewWorkspaceFile, conversationBusy, currentQuestion, orderedHistoryTurns, runStatusLabels,
    currentTurnCollapseKey, turnPlan, isTurnProcessExpanded, historyTurnIdsForPlan, toggleCompletedTurnProcess, summaryTaskIdForHistory, summaryTaskIdForLive, turnHasCollapsibleProcess,
    sidebarCursor, sidebarLoading, recentsCollapsed, groupConversationSections, plainConversations, sidebarLoaded, sidebarError, loadSidebar, projectSidebarContext, conversationProjectChanged, conversationMoved,
    sidebarFilter, sidebarFilterInput, filteredHistoryConversations,
    backgroundRuns, unreadCompletedIds, conversationBadgeStatus,
    unreadNotification, onNotificationsUnreadChanged,
    appearance, themePalette, themePalettes, currentPalette, chooseThemePalette, paletteMenuOpen, paletteMenuRoot, effectiveAppearance, toggleWorkspaceAppearance, answerStream, hasAnswer, runTasks, taskReplies, timelineHasAnswer, showTaskList, composerOverlay, composerTail, chooseWorkspaceAppearance, sidebarWidth, sidebarMaximum, sidebarDrawerOpen, sidebarToggle,
    accountMenuOpen, accountMenuRoot, accountButton, toggleAccountMenu, accountMenuKey,
    startSidebarResize, moveSidebarResize, finishSidebarResize, resizeSidebarByKey,
    composerInput, resizeComposer, submitComposerKey, releaseComposerKey, composerPointerDown,
    resetComposerComposition, startComposerComposition, endComposerComposition,
    deleteTarget, deletingConversationId, fadingConversationIds, collapsingConversationIds, isConversationDeleting, isConversationCollapsing, deleteError, deleteDialog, newConversationButton,
    requestDeleteConversation, cancelDeleteConversation, confirmDeleteConversation, canPreviewCitation, citationLocator, numberedCitations,
    selectedGroup, selectConversationGroup, sections, activeSection, currentLibrary, isAuthenticated, loginUsername, authenticatedUsername, authenticatedUserId, password, loginFactor, loginMfaChallenge, resetLoginChallenge, checkingSession, loginAfterLogout, signingIn, reduceMotion, loginSurface, loginTransitionSurface, loginTransitionActive, finishLoginTransition, signIn, signOut, csrfHeaders,
    query, results, searchNotice, searchPending, libraries, libraryId, answer, citations, error, running, recovering, cancelling, runPending, runStatus, runStatusLabel, runId,
    runSteps, runActivities, runComparison, liveTrace, traceConnection, loadDeferredArtifacts, attentionLabel, runFailureLabel, businessSkillContext, makeClosingOverlayInert,
    pendingClarification, clarificationTaskTitle, clarificationReply, clarificationAnswered,
    standardAsOf, standardProjectBasis, standardRegion, standardPurpose,
    conversationId, historyConversations, historyTurns, historyCursor, historyLoading, loadHistory, newConversation,
    hasBusinessOnlyReceipt,
    uploadStatus, documents, documentOffset, documentHasNext, documentQuery, documentStatus,
    changeDocumentPage, applyDocumentFilters, uploadTasks, parsePending, actOnParse, accessRequests, entities, reviews, health, preview,
    loadingSection, search, ask, cancelAsk, recoverRun, selectSection, onLibraryChange,
    refreshSection, previewVersion, closePreview, previewLoading, previewImageLoading, previewError, changePreviewPage, jumpPreviewPage, locatePreviewRegion, previewImageFailed, decideAccess, updateReview,
    requestedAction, requestingAccess, accessStatus, requestActionAccess, exportPending, exportDocuments,
    accessPage, accessHasNext, accessHasPrevious, changeAccessPage, reviewOffset, reviewHasNext, changeReviewPage,
    entityQuery, entityGraph, relationType, searchEntities, openEntity, changeRelationType, clearEntityResults,
    nodePoint,
  }
} }
</script>

<template>
  <section v-if="checkingSession" class="session-check" role="status" aria-live="polite">
    <div class="session-check-inner"><BrandSymbol class="session-check-mark" /><span>正在核验安全会话…</span></div>
  </section>
  <InstallationStartup v-else-if="installationStatus === 'uninitialized'" :key="installationCheck" :get-csrf="csrfHeaders"
    @completed="installationCompleted" @refresh-status="refreshInstallation" />
  <section v-else-if="installationStatus !== 'initialized'" class="auth-gate" aria-label="部署维护">
    <h1>{{ installationStatus === 'recovery_required' ? '此实例需要部署维护' : '暂时无法确认服务状态' }}</h1>
    <p>{{ installationStatus === 'recovery_required' ? '已有账号或业务资产，当前不能通过网页认领管理员。请联系部署维护人员恢复既有初始化绑定。' : '请确认连接到当前部署版本后重试。' }}</p>
    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <button type="button" class="secondary" @click="refreshInstallation">重新检查</button>
  </section>
  <div v-else-if="!isAuthenticated" ref="loginSurface"><LoginExperience v-model:username="loginUsername" v-model:password="password"
    v-model:factor="loginFactor" :mfa-required="!!loginMfaChallenge" :challenge-expires-at="loginMfaChallenge?.expires_at"
    :busy="signingIn" :error="error" :reduce-motion="reduceMotion || loginAfterLogout" @submit="signIn" @restart="resetLoginChallenge" /></div>
  <ForcedPasswordChange v-else-if="mustChangePassword" :key="authenticatedUserId" :owner-id="authenticatedUserId" :get-csrf="csrfHeaders"
    :busy="signingIn" @changed="passwordChanged" @identity-expired="forgetIdentity" @sign-out="signOut" />
  <section v-else-if="!conversationMode" class="auth-gate" aria-label="服务版本不兼容">
    <h1>服务版本不兼容，请稍后重试</h1>
    <p>已确认您的身份，当前服务尚未提供可用的问答模式。</p>
    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <button type="button" class="secondary" @click="retryIdentity">重新获取身份</button>
    <button type="button" class="quiet" :disabled="signingIn" @click="signOut">退出登录</button>
  </section>
  <div v-else-if="conversationMode === 'auto'" class="app-shell conversation-shell" :data-reduced-motion="reduceMotion"
    :inert="loginTransitionActive || undefined" :aria-hidden="loginTransitionActive || undefined">
    <p v-if="pendingGroupInvitation" class="ws-pending-invitation" role="status">收到组邀请。<button type="button" @click="reviewGroupInvitation">查看邀请并申请加入</button></p>
    <div class="conversation-layout" :class="{ 'sidebar-drawer-open': sidebarDrawerOpen }" :style="{ '--conversation-sidebar-width': `${sidebarWidth}px` }">
      <button v-if="sidebarDrawerOpen" type="button" class="conversation-sidebar-backdrop" aria-label="返回主区" @click="sidebarDrawerOpen = false"></button>
      <aside id="workspace-sidebar" class="conversation-sidebar" aria-label="本人对话">
        <div class="conversation-sidebar-brand">
          <button type="button" class="ws-logo" aria-label="返回新聊天" @click="newConversation"><BrandSymbol class="ws-logo-mark" /><span>MCP RAG<small>AGENT WORKSPACE</small></span></button>
          <button type="button" class="quiet conversation-sidebar-close" @click="sidebarDrawerOpen = false">返回主区</button>
        </div>
        <nav v-nav-indicator class="conversation-sidebar-actions conversation-workspace-nav" aria-label="工作区">
          <button ref="newConversationButton" type="button" :aria-current="activeSection === 'search' ? 'page' : undefined" @click="newConversation"><UiIcon name="chat" />新聊天</button>
          <button type="button" :aria-current="activeSection === 'files' ? 'page' : undefined" :title="activeUploadCount ? `${activeUploadCount} 项文件上传处理中` : undefined" @click="selectWorkspaceSection('files')"><UiIcon name="file" />文件<span v-if="activeUploadCount" class="ws-nav-badge" :data-count="activeUploadCount" aria-hidden="true"></span></button>
          <button type="button" :aria-current="activeSection === 'graph' ? 'page' : undefined" @click="selectWorkspaceSection('graph')"><UiIcon name="graph" />知识图谱</button>
          <button type="button" :aria-current="activeSection === 'groups' ? 'page' : undefined" @click="selectWorkspaceSection('groups')"><UiIcon name="groups" />项目组</button>
          <button v-if="authenticatedRole === 'admin'" type="button" :aria-current="activeSection === 'manage' ? 'page' : undefined" @click="selectWorkspaceSection('manage')"><UiIcon name="settings" />管理</button>
        </nav>
        <div v-if="activeSection === 'manage' && authenticatedRole === 'admin'" class="ws-secondary-nav">
          <p class="ws-section-label">管理功能</p>
          <nav v-nav-indicator class="conversation-sidebar-actions conversation-management-nav" aria-label="管理">
            <button v-for="category in managementCategories" :key="category.id" type="button"
              :aria-current="managementCategory?.id === category.id ? 'page' : undefined" @click="selectManagementPage(category.pages[0]!.id)"><UiIcon :name="category.icon" />{{ category.label }}</button>
          </nav>
          <button type="button" class="quiet ws-manage-back" @click="returnFromManagement"><UiIcon name="chevron-left" />返回工作台</button>
        </div>
        <div v-else-if="personalArea" class="ws-secondary-nav">
          <p class="ws-section-label">我的工作区</p>
          <nav v-nav-indicator class="conversation-sidebar-actions" aria-label="我的工作区">
            <button type="button" :aria-current="activeSection === 'notifications' ? 'page' : undefined" @click="selectWorkspaceSection('notifications')"><UiIcon name="bell" />通知与提醒</button>
            <button type="button" :aria-current="activeSection === 'settings' ? 'page' : undefined" @click="selectWorkspaceSection('settings')"><UiIcon name="settings" />个人设置</button>
          </nav>
        </div>
        <ConversationProjectSidebar v-if="workspaceArea" :owner-id="authenticatedUserId"
          :context-key="projectSidebarContext" :current-conversation-id="conversationId" :busy="historyLoading"
          :get-csrf="csrfHeaders" @changed="conversationProjectChanged" @select="loadHistory" @identity-expired="forgetIdentity" />
        <section v-show="workspaceArea" id="recent-conversations" class="recent-conversations" aria-label="最近对话">
          <div v-if="historyConversations.length > 0" class="sidebar-filter-wrap">
            <UiIcon name="search" class="sidebar-filter-icon" />
            <input ref="sidebarFilterInput" v-model="sidebarFilter" type="text" maxlength="80" class="sidebar-filter-input" aria-label="筛选对话" placeholder="筛选对话 (Ctrl+K)">
            <button v-if="sidebarFilter" type="button" class="quiet sidebar-filter-clear" aria-label="清空筛选" @click="sidebarFilter = ''"><UiIcon name="close" /></button>
          </div>
          <section v-for="section in groupConversationSections" :key="`group-${section.id}`" class="group-conversations" :aria-label="section.name">
            <div class="conversation-list-heading"><h2><span class="recents-toggle group-conversations-title" :title="section.name">{{ section.name }}</span></h2></div>
            <ul class="conversation-list">
            <li v-for="item in section.rows" :key="item.id" class="conversation-row" :class="{ selected: conversationId === item.id, 'is-deleting': isConversationDeleting(item.id), 'is-collapsing': isConversationCollapsing(item.id) }">
              <button type="button" class="conversation-select" :title="item.title" :aria-label="item.title"
                :aria-current="conversationId === item.id ? 'page' : undefined" :disabled="isConversationDeleting(item.id)" @click="loadHistory(item.id)">
                <span><span class="conversation-title">{{ item.title }}</span><span v-if="conversationBadgeStatus(item.id, item.latest_run?.status)" class="conv-status-dot" :class="`is-${conversationBadgeStatus(item.id, item.latest_run?.status)}`" :aria-label="conversationBadgeStatus(item.id, item.latest_run?.status) === 'running' ? '运行中' : conversationBadgeStatus(item.id, item.latest_run?.status) === 'awaiting' ? '等待补充' : '有新完成回复'"></span><small v-if="item.latest_run && attentionLabel(item.latest_run.status)">{{ attentionLabel(item.latest_run.status) }}</small></span>
              </button>
              <button type="button" class="quiet conversation-delete" :aria-label="`删除对话：${item.title}`" :title="isConversationDeleting(item.id) ? '正在删除' : '删除对话'"
                :disabled="isConversationDeleting(item.id)" @click="requestDeleteConversation(item, $event)"><UiIcon name="trash" /><span class="ws-sr-only">{{ isConversationDeleting(item.id) ? '正在删除' : '删除对话' }}</span></button>
            </li>
            </ul>
          </section>
          <div class="conversation-list-heading"><h2><button type="button" class="recents-toggle" :aria-expanded="!recentsCollapsed" aria-controls="recent-conversations-body" @click="recentsCollapsed = !recentsCollapsed">最近对话<UiIcon name="chevron" /></button></h2></div>
          <div id="recent-conversations-body" class="recents-grid" :class="{ collapsed: recentsCollapsed }" :inert="recentsCollapsed || undefined"><div class="recents-clip">
          <div v-if="sidebarLoading && !sidebarLoaded && !plainConversations.length" class="sidebar-skeleton" role="status" aria-label="正在加载对话">
            <span class="sidebar-skeleton-row"></span><span class="sidebar-skeleton-row is-mid"></span><span class="sidebar-skeleton-row is-short"></span><span class="sidebar-skeleton-row is-mid"></span>
          </div>
          <p v-if="sidebarError" class="alert" role="alert">{{ sidebarError }}</p>
          <p v-if="sidebarLoaded && !sidebarLoading && !sidebarError && !plainConversations.length" class="muted ws-sidebar-empty">{{ sidebarFilter.trim() ? '无匹配对话' : '暂无对话' }}</p>
          <ul class="conversation-list">
            <li v-for="item in plainConversations" :key="item.id" class="conversation-row" :class="{ selected: conversationId === item.id, 'is-deleting': isConversationDeleting(item.id), 'is-collapsing': isConversationCollapsing(item.id) }">
              <button type="button" class="conversation-select" :title="item.title" :aria-label="item.title"
                :aria-current="conversationId === item.id ? 'page' : undefined" :disabled="isConversationDeleting(item.id)" @click="loadHistory(item.id)">
                <span><span class="conversation-title">{{ item.title }}</span><span v-if="conversationBadgeStatus(item.id, item.latest_run?.status)" class="conv-status-dot" :class="`is-${conversationBadgeStatus(item.id, item.latest_run?.status)}`" :aria-label="conversationBadgeStatus(item.id, item.latest_run?.status) === 'running' ? '运行中' : conversationBadgeStatus(item.id, item.latest_run?.status) === 'awaiting' ? '等待补充' : '有新完成回复'"></span><small v-if="item.latest_run && attentionLabel(item.latest_run.status)">{{ attentionLabel(item.latest_run.status) }}</small></span>
              </button>
              <button type="button" class="quiet conversation-delete" :aria-label="`删除对话：${item.title}`" :title="isConversationDeleting(item.id) ? '正在删除' : '删除对话'"
                :disabled="isConversationDeleting(item.id)" @click="requestDeleteConversation(item, $event)"><UiIcon name="trash" /><span class="ws-sr-only">{{ isConversationDeleting(item.id) ? '正在删除' : '删除对话' }}</span></button>
            </li>
          </ul>
          <button v-if="sidebarCursor && !sidebarError" type="button" class="quiet sidebar-load-more" :disabled="sidebarLoading" @click="loadSidebar(sidebarCursor)">{{ sidebarLoading ? '正在加载…' : '加载更多对话' }}</button>
          </div></div>
        </section>
        <div ref="accountMenuRoot" class="conversation-account" @keydown="accountMenuKey" @focusout="leaveAccountMenu">
          <Transition :key="authenticatedUserId" name="workspace-popover" @before-leave="makeClosingOverlayInert">
            <div v-if="accountMenuOpen" id="workspace-account-menu" class="conversation-account-menu workspace-popover workspace-popover--center" role="menu" aria-label="本人操作">
              <p class="conversation-account-name">{{ authenticatedUsername }}</p>
              <button type="button" role="menuitem" @click="selectWorkspaceSection('settings')">个人设置</button>
              <button type="button" role="menuitem" @click="selectWorkspaceSection('notifications')">通知/提醒</button>
              <button type="button" role="menuitem" @click="selectWorkspaceSection('settings')">账号安全</button>
              <button type="button" role="menuitem" :disabled="signingIn" @click="signOut">退出登录</button>
            </div>
          </Transition>
          <button ref="accountButton" type="button" class="conversation-account-button" :aria-label="`我的：${authenticatedUsername}`" aria-haspopup="menu" :aria-expanded="accountMenuOpen" aria-controls="workspace-account-menu" @click="toggleAccountMenu"><span class="conversation-avatar" aria-hidden="true">{{ authenticatedUsername.slice(0, 1).toUpperCase() }}</span><span class="ws-account-copy"><strong class="conversation-account-name">{{ authenticatedUsername }}</strong><small>{{ authenticatedRole === 'admin' ? '管理员' : '成员' }}</small></span><UiIcon name="chevron" /></button>
        </div>
      </aside>
      <div class="conversation-sidebar-separator" role="separator" aria-label="调整侧栏宽度" aria-orientation="vertical" tabindex="0" :aria-valuemin="220" :aria-valuemax="sidebarMaximum" :aria-valuenow="sidebarWidth"
        @pointerdown="startSidebarResize" @pointermove="moveSidebarResize" @pointerup="finishSidebarResize" @pointercancel="finishSidebarResize" @lostpointercapture="finishSidebarResize" @keydown="resizeSidebarByKey"></div>
      <div class="ws-content">
      <header class="ws-topbar">
        <button ref="sidebarToggle" type="button" class="ws-icon-button conversation-sidebar-toggle" :aria-expanded="sidebarDrawerOpen" aria-controls="workspace-sidebar" title="打开侧栏" @click="sidebarDrawerOpen = !sidebarDrawerOpen"><UiIcon name="menu" /><span class="ws-sr-only">打开侧栏</span></button>
        <nav class="ws-breadcrumbs" aria-label="当前位置">
          <button type="button" class="ws-crumb-link" @click="clickBreadcrumbRoot">{{ breadcrumbRoot }}</button>
          <UiIcon name="right" />
          <template v-if="breadcrumbSubTitle">
            <button type="button" class="ws-crumb-link" @click="clickBreadcrumbCategory">{{ breadcrumbTitle }}</button>
            <UiIcon name="right" />
            <strong>{{ breadcrumbSubTitle }}</strong>
          </template>
          <strong v-else>{{ breadcrumbTitle }}</strong>
        </nav>
        <div class="ws-top-right">
          <button type="button" class="ws-cmdk-trigger" aria-label="快速跳转（Ctrl+P）" title="快速跳转（Ctrl+P / Ctrl+Shift+K）" @click="openCommandPalette">
            <UiIcon name="search" /><span>快速跳转</span><span class="ws-cmdk-kbd">Ctrl+P</span>
          </button>
          <div ref="paletteMenuRoot" class="ws-palette-root">
            <button type="button" class="ws-palette-trigger" aria-label="切换全站配色" title="切换全站配色" aria-haspopup="dialog" :aria-expanded="paletteMenuOpen" @click="paletteMenuOpen = !paletteMenuOpen">
              <span class="ws-palette-dot" :style="{ background: currentPalette.dot }" aria-hidden="true"></span>
              <span>{{ currentPalette.label }}</span>
            </button>
            <Transition name="workspace-popover" @before-leave="makeClosingOverlayInert">
              <div v-if="paletteMenuOpen" class="ws-palette-menu workspace-popover" role="dialog" aria-label="配色方案">
                <div class="ws-palette-head"><strong>配色方案</strong><small>支持浅/深双色 · 12 种氛围</small></div>
                <div class="ws-palette-grid" role="group" aria-label="选择主题色系">
                  <button v-for="item in themePalettes" :key="item.id" type="button" class="ws-palette-item" :aria-pressed="themePalette === item.id" @click="chooseThemePalette(item.id)">
                    <span class="ws-palette-swatch" :style="{ background: item.swatch }" aria-hidden="true"></span>
                    <span class="ws-palette-copy"><strong>{{ item.label }}</strong><small>{{ item.desc }}</small></span>
                  </button>
                </div>
                <div class="ws-palette-footer">
                  <button type="button" class="ws-palette-toggle" @click="toggleWorkspaceAppearance">
                    <span class="ws-palette-toggle-label"><UiIcon :name="effectiveAppearance === 'dark' ? 'sun' : 'moon'" />明暗模式</span>
                    <span class="ws-palette-pill is-on">{{ effectiveAppearance === 'dark' ? '深色' : '浅色' }}</span>
                  </button>
                </div>
              </div>
            </Transition>
          </div>
          <button type="button" class="ws-icon-button" :aria-label="effectiveAppearance === 'dark' ? '切换为浅色' : '切换为深色'" :title="effectiveAppearance === 'dark' ? '切换为浅色' : '切换为深色'" @click="toggleWorkspaceAppearance"><UiIcon :name="effectiveAppearance === 'dark' ? 'sun' : 'moon'" /></button>
          <button type="button" class="ws-icon-button ws-bell-button" :aria-label="unreadNotification ? '通知与提醒（有未读）' : '通知与提醒'" title="通知与提醒" @click="selectWorkspaceSection('notifications')"><UiIcon name="bell" /><span v-if="unreadNotification" class="ws-bell-dot" aria-hidden="true"></span></button>
        </div>
        <span class="ws-route-progress" :class="{ 'is-active': topBarBusy }" aria-hidden="true"></span>
      </header>
      <main v-if="activeSection === 'files'" class="conversation-main" aria-label="文件">
        <FileWorkspace ref="fileWorkspace" :key="authenticatedUserId" :owner-id="authenticatedUserId" :get-csrf="csrfHeaders" :reduce-motion="reduceMotion" :preview-open="Boolean(preview || previewLoading || previewError)"
          @preview="previewWorkspaceFile" @close-preview="closePreview" @identity-expired="forgetIdentity" @upload="openAutomaticUpload" @ask="openAskFromUpload">
          <template #preview="details">
            <DocumentPreviewPanel embedded :preview="preview" :loading="previewLoading" :image-loading="previewImageLoading" :error="previewError"
              @close="closePreview" @page="changePreviewPage" @jump-page="jumpPreviewPage" @region="locatePreviewRegion" @image-failed="previewImageFailed">
              <template #actions>
                <section v-if="details.file" class="file-preview-actions" aria-label="本人文件操作">
                  <h3>{{ details.file.name }}</h3>
                  <p class="muted">来源：{{ details.sourceLabel }}</p>
                  <label>文件版本<select :value="details.versionId" :disabled="details.busy" @change="details.selectVersion(Number(($event.target as HTMLSelectElement).value))">
                    <option v-for="version in details.file.versions" :key="version.id" :value="version.id">版本 {{ version.version }} · {{ details.statusLabel(version.status) }}</option>
                  </select></label>
                  <p v-if="details.file.excluded" class="muted">已停用本人问答，仍可预览</p>
                  <button type="button" class="quiet" :disabled="details.busy" @click="details.togglePreference()">{{ details.file.excluded ? '启用问答' : '停用问答' }}</button>
                  <button v-if="details.deletable" type="button" class="quiet danger" :disabled="details.busy" @click="details.delete()">删除文件</button>
                  <button v-else-if="details.file.removed" type="button" class="quiet" :disabled="details.busy" @click="details.restore()">恢复到我的文件</button>
                  <p v-if="details.file.removed" class="muted">这是历史个人移除记录。问答仍以当前授权及个人停用状态为准。</p>
                </section>
              </template>
            </DocumentPreviewPanel>
          </template>
        </FileWorkspace>
      </main>
      <main v-else-if="activeSection === 'graph'" class="conversation-main conversation-main--fullbleed" aria-label="知识图谱">
        <KnowledgeGraphWorkspace :key="authenticatedUserId" :owner-id="authenticatedUserId" :reduce-motion="reduceMotion"
          @preview="previewVersion" @identity-expired="forgetIdentity" />
        <DocumentPreviewPanel :preview="preview" :loading="previewLoading" :image-loading="previewImageLoading" :error="previewError"
          @close="closePreview" @page="changePreviewPage" @jump-page="jumpPreviewPage" @region="locatePreviewRegion" @image-failed="previewImageFailed" />
      </main>
      <main v-else-if="activeSection === 'groups'" class="conversation-main" aria-label="组">
        <GroupWorkspace ref="groupWorkspace" :key="authenticatedUserId" :owner-id="authenticatedUserId" :get-csrf="csrfHeaders" :pending-uploads="activeUploads"
          @identity-expired="forgetIdentity" @preview="previewGroupFile" @close-preview="closePreview" @upload="openGroupUpload" @open-upload-queue="openUploadQueue" />
        <DocumentPreviewPanel :preview="preview" :loading="previewLoading" :image-loading="previewImageLoading" :error="previewError"
          @close="closeGroupPreview" @page="changePreviewPage" @jump-page="jumpPreviewPage" @region="locatePreviewRegion" @image-failed="previewImageFailed" />
      </main>
      <main v-else-if="activeSection === 'notifications'" class="conversation-main" aria-label="通知与提醒">
        <WorkspaceInbox :owner-id="authenticatedUserId" :get-csrf="csrfHeaders" @identity-expired="forgetIdentity" @unread-changed="onNotificationsUnreadChanged" />
      </main>
      <main v-else-if="activeSection === 'settings'" class="conversation-main conversation-settings" aria-label="个人设置">
        <header class="ws-page-heading"><div><h1>个人设置</h1><p>界面偏好仅保存在本浏览器的当前账号下。</p></div></header>
        <section class="ws-profile-card" aria-label="账号资料">
          <span class="ws-profile-avatar" aria-hidden="true">{{ authenticatedUsername.slice(0, 1).toUpperCase() }}</span>
          <div class="ws-profile-info">
            <strong>{{ authenticatedUsername }}</strong>
            <div class="ws-profile-badges">
              <span class="ws-badge" :class="authenticatedRole === 'admin' ? 'blue' : ''">{{ authenticatedRole === 'admin' ? '唯一管理员' : '成员' }}</span>
              <span v-if="mfaEnabled !== null" class="ws-badge" :class="mfaEnabled ? 'green' : 'amber'">{{ mfaEnabled ? '二次验证已保护' : '二次验证未开启' }}</span>
            </div>
          </div>
        </section>
        <section class="ws-settings-section" aria-labelledby="appearance-setting-heading"><h2 id="appearance-setting-heading">外观与体验</h2><p>选择浅色、深色，或跟随系统自动切换。</p>
          <div class="ws-theme-choices" role="group" aria-label="外观">
            <button v-for="choice in appearanceChoices" :key="choice.id" v-card-tilt="{ maxTilt: 6, shift: 3 }" type="button" :aria-pressed="appearance === choice.id" @click="chooseWorkspaceAppearance(choice.id)"><span class="ws-theme-swatch" :class="choice.id" aria-hidden="true"></span>{{ choice.label }}</button>
          </div>
          <div class="ws-theme-palettes" role="group" aria-label="全站配色">
            <button v-for="item in themePalettes" :key="item.id" v-card-tilt="{ maxTilt: 5, shift: 2.5 }" type="button" class="ws-palette-card" :aria-pressed="themePalette === item.id" @click="chooseThemePalette(item.id)">
              <span class="ws-palette-card-bar" :style="{ background: item.swatch }" aria-hidden="true"></span>
              <strong>{{ item.label }}</strong>
              <small>{{ item.desc }}</small>
            </button>
          </div>
          <label class="ws-setting-row conversation-motion-setting"><input v-model="reduceMotion" type="checkbox">减少动效</label>
        </section>
        <section class="ws-settings-section" aria-labelledby="shortcuts-setting-heading"><h2 id="shortcuts-setting-heading">快捷键速查</h2><p>熟悉这些组合键，可在全站任意位置秒速切换。</p>
          <div class="ws-shortcuts-grid">
            <div class="ws-shortcut-item"><span>打开全局快速跳转</span><kbd>Ctrl + P</kbd></div>
            <div class="ws-shortcut-item"><span>聚焦侧栏筛选对话</span><kbd>Ctrl + K</kbd></div>
            <div class="ws-shortcut-item"><span>发送提问 / 换行</span><kbd>Enter / Shift+Enter</kbd></div>
            <div class="ws-shortcut-item"><span>关闭弹窗与全屏图谱</span><kbd>Esc</kbd></div>
          </div>
        </section>
        <section class="ws-settings-section" aria-labelledby="self-password-setting-heading"><h2 id="self-password-setting-heading">账号安全</h2><p>修改登录密码，或开启两步验证。</p>
          <div class="ws-settings-actions"><button type="button" class="secondary" :disabled="mfaEnabled === null" @click="openSelfPasswordChange($event)">修改密码</button></div>
          <SelfMfaSettings :key="authenticatedUserId" :owner-id="authenticatedUserId" :get-csrf="csrfHeaders" @identity-expired="forgetIdentity" @security-changed="securityChanged" @state="mfaEnabled = $event" /></section>
        <div class="ws-settings-actions"><button type="button" class="danger" :disabled="signingIn" @click="signOut">退出登录</button></div>
      </main>
      <main v-else-if="activeSection === 'manage' && authenticatedRole === 'admin'" class="conversation-main" aria-label="管理">
        <template v-if="managementCategory">
          <header class="ws-page-heading"><div><h1>{{ managementCategory.label }}</h1><p>{{ managementCategory.description }}</p></div></header>
          <nav v-if="managementCategory.pages.length > 1" v-tab-slider class="ws-tabs" aria-label="页面分类">
            <button v-for="item in managementCategory.pages" :key="item.id" type="button" class="ws-tab" :aria-current="managementPage === item.id ? 'page' : undefined" @click="selectManagementPage(item.id)">{{ item.label }}</button>
          </nav>
        </template>
        <ModelConfigurationWorkbench v-if="managementPage === 'models'" :key="authenticatedUserId" :owner-id="authenticatedUserId" :get-csrf="csrfHeaders" @changed="resetChatModel" @identity-expired="forgetIdentity" />
        <BackupAdministration v-else-if="managementPage === 'backups'" :key="authenticatedUserId" :owner-id="authenticatedUserId" :get-csrf="csrfHeaders" @identity-expired="forgetIdentity" />
        <BusinessSkillAdministration v-else-if="managementPage === 'business-skills'" :key="authenticatedUserId" :owner-id="authenticatedUserId" :context-key="businessSkillContext" :get-csrf="csrfHeaders" @identity-expired="forgetIdentity" />
        <GraphSyncAdministration v-else-if="managementPage === 'graph'" :key="authenticatedUserId" :get-csrf="csrfHeaders" @identity-expired="forgetIdentity" />
        <WebSearchAdministration v-else-if="managementPage === 'web-search'" :key="authenticatedUserId" :get-csrf="csrfHeaders" @identity-expired="forgetIdentity" />
        <ResourcePressureAdministration v-else-if="managementPage === 'pressure'" :key="authenticatedUserId" :get-csrf="csrfHeaders" @identity-expired="forgetIdentity" />
        <ManagementWorkspace v-else-if="managementPage" :key="`${authenticatedUserId}:${managementPage}`" :owner-id="authenticatedUserId" :page="managementPage" :get-csrf="csrfHeaders" @identity-expired="forgetIdentity" @preview="previewVersion" />
        <template v-else>
          <header class="ws-page-heading"><div><h1>管理</h1><p>五个入口，按正在处理的对象进入管理。</p></div></header>
          <section v-card-tilt="{ maxTilt: 2.5, shift: 2 }" class="ws-admin-hero" aria-label="管理工作台概览">
            <div class="ws-admin-hero-copy">
              <p class="ws-admin-chip"><UiIcon name="shield" />管理员工作区</p>
              <h2>系统治理与模型调度中枢</h2>
              <p>按文件资产、项目组、成员权限、五类模型与系统运维五大维度集中治理，点击下方卡片直达对应工作台。</p>
            </div>
            <div class="ws-admin-hero-actions">
              <button type="button" class="primary" @click="selectManagementPage('models')"><UiIcon name="server" />配置模型</button>
              <button type="button" class="secondary" @click="selectManagementPage('originals')"><UiIcon name="folder" />全部原件</button>
              <button type="button" class="secondary" @click="selectManagementPage('logs')"><UiIcon name="activity" />操作日志</button>
            </div>
          </section>
          <div class="ws-admin-home ws-stagger">
            <button v-for="category in managementCategories" :key="category.id" v-card-tilt type="button" class="ws-admin-card" :data-cat="category.id" @click="selectManagementPage(category.pages[0]!.id)">
              <div class="ws-admin-card-head">
                <span class="ws-admin-card-icon" aria-hidden="true"><UiIcon :name="category.icon" /></span>
                <span class="ws-admin-card-count">{{ category.pages.length }} 项功能</span>
              </div>
              <strong>{{ category.label }}</strong>
              <span>{{ category.description }}</span>
              <div class="ws-admin-card-tags"><i v-for="pg in category.pages" :key="pg.id">{{ pg.label }}</i></div>
              <small>进入管理</small>
            </button>
          </div>
        </template>
        <DocumentPreviewPanel :preview="preview" :loading="previewLoading" :image-loading="previewImageLoading" :error="previewError"
          @close="closePreview" @page="changePreviewPage" @jump-page="jumpPreviewPage" @region="locatePreviewRegion" @image-failed="previewImageFailed" />
      </main>
      <main v-else class="conversation-main conversation-chat" aria-label="问答">
        <Transition name="ws-fade"><LoadingPulse v-if="historyLoading" overlay label="正在载入对话" /></Transition>
        <ConversationPreviewLayout ref="previewLayout" :open="Boolean(preview || previewLoading || previewError)" :context-key="messageContextKey" :reduce-motion="reduceMotion" dismiss-on-outside @dismiss="closePreview">
        <ConversationMessageViewport ref="messageViewport" :context-key="messageContextKey" :reduce-motion="reduceMotion" :tail-inset="composerTail" :class="{ 'conversation-viewport-empty': !historyLoading && !historyTurns.length && !currentQuestion }">
          <div v-if="historyLoading && !historyTurns.length && !currentQuestion" class="ws-chat-skeleton" role="status" aria-label="正在载入对话">
            <span class="ws-skeleton-block ws-chat-skeleton-q"></span>
            <div class="ws-chat-skeleton-a">
              <span class="ws-skeleton-block"></span>
              <span class="ws-skeleton-block"></span>
              <span class="ws-skeleton-block"></span>
            </div>
          </div>
          <div v-if="!historyLoading && !historyTurns.length && !currentQuestion" class="conversation-empty"><div class="ws-welcome-halo"><BrandSymbol class="conversation-welcome-icon" data-landing-mark /></div><span class="ws-welcome-greeting"><i aria-hidden="true"></i>{{ timeGreeting }}，{{ authenticatedUsername }}</span><h1>{{ conversationWelcome }}</h1><p>从一份资料开始，连接每一次思考。</p>
            <div class="ws-chat-prompts ws-stagger"><button v-for="prompt in chatPrompts" :key="prompt.label" v-card-tilt="{ maxTilt: 6, shift: 4 }" type="button" :disabled="conversationBusy" @click="useChatPrompt(prompt.text)"><span class="ws-prompt-icon" :data-tone="prompt.tone" aria-hidden="true"><UiIcon :name="prompt.icon" /></span><span class="ws-prompt-title">{{ prompt.label }}</span><span class="ws-prompt-desc">{{ prompt.desc }}</span><span class="ws-prompt-arrow" aria-hidden="true"><UiIcon name="arrow-up-right" /></span></button></div></div>
          <button v-if="historyCursor" type="button" class="quiet" :disabled="conversationBusy || historyLoading" @click="loadEarlierHistory">查看更早记录</button>
          <article v-for="turn in orderedHistoryTurns" :key="`${messageContextKey}:${turn.id}`" :data-message-id="turn.id" class="conversation-turn"
            :data-turn-mode="turnPlan(`turn:${turn.id}`).mode" :data-process-expanded="isTurnProcessExpanded(`turn:${turn.id}`)">
            <template v-if="turn.answer_visible === true">
              <p class="conversation-question">{{ turn.question }}</p>
              <p v-if="turn.clarification_reply" class="conversation-question">本轮补充：{{ turn.clarification_reply }}</p>
              <div class="turn-collapse-shell"
                :data-collapsed="turnPlan(`turn:${turn.id}`).mode === 'absorbed_interrupted' && !isTurnProcessExpanded(`turn:${turn.id}`)"
                :aria-hidden="turnPlan(`turn:${turn.id}`).mode === 'absorbed_interrupted' && !isTurnProcessExpanded(`turn:${turn.id}`)"
                :inert="(turnPlan(`turn:${turn.id}`).mode === 'absorbed_interrupted' && !isTurnProcessExpanded(`turn:${turn.id}`)) || undefined">
                <div class="turn-collapse-clip">
              <div class="conversation-answer">
                <ConversationRunArtifacts v-if="!turn.trace.sections.length || turn.trace.global.steps.length || turn.trace.global.activities.length || turn.artifacts?.comparison"
                  :key="turn.id" :steps="turn.trace.global.steps" :activities="turn.trace.global.activities" :planned-count="turn.trace.sections.length"
                  :citations="turn.trace.sections.length ? [] : (turn.citations || []).filter(citation => canPreviewCitation(citation) || isWebCitation(citation))"
                  :comparison="turn.artifacts?.comparison || null" :run-status="turn.status"
                  :historical="true" :reasoning-deferred="turn.artifacts?.reasoningDeferred"
                  :has-answer="Boolean(turn.answer.trim())" :reduce-motion="reduceMotion"
                  :process-collapsed="!isTurnProcessExpanded(`turn:${turn.id}`)"
                  @load-reasoning="loadDeferredArtifacts(turn.id)" @preview="previewVersion" />
                <p v-if="runFailureLabel(turn.error_code)" class="muted">{{ runFailureLabel(turn.error_code) }}</p>
                <template v-if="turn.trace.sections.length">
                  <template v-for="{ task, steps, activities } in turn.trace.sections" :key="`${turn.id}:${task.task_id}`">
                    <div v-if="(task.answer?.trim() || task.status !== 'completed' && (steps.length || activities.length)) && summaryTaskIdForHistory(turn) !== null && task.task_id !== summaryTaskIdForHistory(turn)"
                      class="turn-collapse-shell" :data-collapsed="!isTurnProcessExpanded(`turn:${turn.id}`)"
                      :aria-hidden="!isTurnProcessExpanded(`turn:${turn.id}`)" :inert="!isTurnProcessExpanded(`turn:${turn.id}`) || undefined">
                      <div class="turn-collapse-clip">
                        <section class="conversation-task-answer" :data-task-id="task.task_id">
                          <h3>{{ task.title }}</h3>
                          <ConversationRunArtifacts :steps="steps" :activities="activities" :comparison="null" :tasks="[task]"
                            :citations="(task.citations || []).filter(citation => canPreviewCitation(citation) || isWebCitation(citation))"
                            :run-status="task.status === 'running' ? turn.status : task.status" :historical="true"
                            :reasoning-deferred="turn.artifacts?.reasoningDeferred" :has-answer="Boolean(task.answer?.trim())"
                            :reduce-motion="reduceMotion" :process-collapsed="!isTurnProcessExpanded(`turn:${turn.id}`)"
                            @load-reasoning="loadDeferredArtifacts(turn.id)" @preview="previewVersion" />
                          <InlineCitedAnswer v-if="task.answer?.trim()" :text="task.answer" :citations="numberedCitations(task.citations || [])"
                            :historical="true" :context-key="`${messageContextKey}:${turn.id}:${task.task_id}`"
                            @citation="citation => previewVersion(citation.version_id, citationLocator(citation))" />
                          <small v-if="task.status === 'completed' && !task.citations?.length && task.answer !== '无法根据已授权证据确定。'"
                            class="answer-uncited">{{ hasBusinessOnlyReceipt(activities, steps) ? '未引用文档' : '未引用资料' }}</small>
                        </section>
                      </div>
                    </div>
                    <section v-else-if="task.answer?.trim() || task.status !== 'completed' && (steps.length || activities.length)"
                      class="conversation-task-answer" :class="{ 'is-summary-only': !isTurnProcessExpanded(`turn:${turn.id}`) }" :data-task-id="task.task_id">
                      <div class="turn-collapse-shell" :data-collapsed="!isTurnProcessExpanded(`turn:${turn.id}`)"
                        :aria-hidden="!isTurnProcessExpanded(`turn:${turn.id}`)" :inert="!isTurnProcessExpanded(`turn:${turn.id}`) || undefined">
                        <div class="turn-collapse-clip">
                          <h3>{{ task.title }}</h3>
                        </div>
                      </div>
                      <ConversationRunArtifacts :steps="steps" :activities="activities" :comparison="null" :tasks="[task]"
                        :citations="(task.citations || []).filter(citation => canPreviewCitation(citation) || isWebCitation(citation))"
                        :run-status="task.status === 'running' ? turn.status : task.status" :historical="true"
                        :reasoning-deferred="turn.artifacts?.reasoningDeferred" :has-answer="Boolean(task.answer?.trim())"
                        :reduce-motion="reduceMotion" :process-collapsed="!isTurnProcessExpanded(`turn:${turn.id}`)"
                        @load-reasoning="loadDeferredArtifacts(turn.id)" @preview="previewVersion" />
                      <InlineCitedAnswer v-if="task.answer?.trim()" :text="task.answer" :citations="numberedCitations(task.citations || [])"
                        :historical="true" :context-key="`${messageContextKey}:${turn.id}:${task.task_id}`"
                        @citation="citation => previewVersion(citation.version_id, citationLocator(citation))" />
                      <small v-if="task.status === 'completed' && !task.citations?.length && task.answer !== '无法根据已授权证据确定。'"
                        class="answer-uncited">{{ hasBusinessOnlyReceipt(activities, steps) ? '未引用文档' : '未引用资料' }}</small>
                    </section>
                  </template>
                </template>
                <InlineCitedAnswer v-else-if="turn.answer.trim()" :text="turn.answer" :citations="numberedCitations(turn.citations || [])" :historical="true" :context-key="`turn:${turn.id}`" @citation="citation => previewVersion(citation.version_id, citationLocator(citation))" />
                <small v-if="!turn.trace.sections.length && turn.status === 'completed' && turn.answer && turn.answer !== '无法根据已授权证据确定。' && !turn.citations?.length" class="answer-uncited">{{ hasBusinessOnlyReceipt(turn.artifacts?.activities, turn.artifacts?.steps) ? '未引用文档' : '未引用资料' }}</small>
                <div v-if="turn.answer || (turnPlan(`turn:${turn.id}`).mode === 'completed_summary' && turnHasCollapsibleProcess(turnPlan(`turn:${turn.id}`), turn.trace))" class="answer-footer-actions">
                  <button v-if="turn.answer" type="button" class="quiet answer-copy" :class="{ 'copy-success': copiedAnswerId === `turn-${turn.id}` }" :aria-label="copiedAnswerId === `turn-${turn.id}` ? '已复制' : '复制回答'" :title="copiedAnswerId === `turn-${turn.id}` ? '已复制' : '复制回答'" @click="copyAnswer(turn.answer, `turn-${turn.id}`)"><UiIcon :name="copiedAnswerId === `turn-${turn.id}` ? 'check' : 'copy'" /></button>
                  <button v-if="turnPlan(`turn:${turn.id}`).mode === 'completed_summary' && turnHasCollapsibleProcess(turnPlan(`turn:${turn.id}`), turn.trace)"
                    type="button" class="quiet turn-process-toggle" :aria-expanded="isTurnProcessExpanded(`turn:${turn.id}`)"
                    @click="toggleCompletedTurnProcess(`turn:${turn.id}`, historyTurnIdsForPlan(`turn:${turn.id}`, turn.id))">
                    <span>{{ isTurnProcessExpanded(`turn:${turn.id}`) ? '收起过程' : (turnPlan(`turn:${turn.id}`).absorbedKeys.length ? '查看完整过程' : '查看过程') }}</span>
                    <span class="turn-process-chevron" aria-hidden="true"></span>
                  </button>
                </div>
              </div>
                </div>
              </div>
            </template><p v-else class="muted">此回合内容已不可用。</p>
          </article>
          <article v-if="currentQuestion" :data-message-id="`current-${runId ?? 'pending'}`" class="conversation-turn"
            :data-turn-mode="turnPlan(currentTurnCollapseKey).mode" :data-process-expanded="isTurnProcessExpanded(currentTurnCollapseKey)">
            <p class="conversation-question">{{ currentQuestion }}</p>
            <p v-if="clarificationReply" class="conversation-question">本轮补充：{{ clarificationReply }}</p>
            <div class="conversation-answer">
              <ConversationRunArtifacts v-if="!liveTrace.sections.length || liveTrace.global.steps.length || liveTrace.global.activities.length || runComparison"
                :key="`${messageContextKey}:${runId ?? 'pending'}:${traceConnection}`"
                :steps="liveTrace.global.steps" :activities="liveTrace.global.activities" :planned-count="liveTrace.sections.length"
                :citations="liveTrace.sections.length ? [] : (runTasks.length === 1 ? runTasks[0].citations || [] : citations).filter(citation => canPreviewCitation(citation, false) || isWebCitation(citation))"
                :comparison="runComparison" :run-status="runStatus" :has-answer="timelineHasAnswer"
                :reduce-motion="reduceMotion" :process-collapsed="!isTurnProcessExpanded(currentTurnCollapseKey)"
                @preview="previewVersion" />
              <template v-if="liveTrace.sections.length">
                <template v-for="{ task, steps, activities } in liveTrace.sections" :key="`${messageContextKey}:${runId}:${task.task_id}`">
                  <div v-if="(task.stream.text.value.trim() || task.status !== 'completed' && (task.status !== 'pending' || steps.length || activities.length)) && summaryTaskIdForLive() !== null && task.task_id !== summaryTaskIdForLive()"
                    class="turn-collapse-shell" :data-collapsed="!isTurnProcessExpanded(currentTurnCollapseKey)"
                    :aria-hidden="!isTurnProcessExpanded(currentTurnCollapseKey)" :inert="!isTurnProcessExpanded(currentTurnCollapseKey) || undefined">
                    <div class="turn-collapse-clip">
                      <section class="conversation-task-answer" :data-task-id="task.task_id">
                        <h3>{{ task.title }}</h3>
                        <ConversationRunArtifacts :key="traceConnection" :steps="steps" :activities="activities" :comparison="null" :tasks="[task]"
                          :citations="(task.citations || []).filter(citation => canPreviewCitation(citation, false) || isWebCitation(citation))"
                          :run-status="task.status === 'running' ? runStatus : task.status" :has-answer="Boolean(task.stream.text.value.trim())"
                          :reduce-motion="reduceMotion" :process-collapsed="!isTurnProcessExpanded(currentTurnCollapseKey)"
                          @preview="previewVersion" />
                        <LiveAnswerText v-if="task.stream.text.value.trim()" :stream="task.stream" :citations="numberedCitations(task.citations || [])"
                          :historical="false" :active="running && task.status === 'running'"
                          :context-key="`${messageContextKey}:${runId}:${task.task_id}${task.status === 'awaiting_input' ? ':partial' : ''}`"
                          :reduce-motion="reduceMotion" @citation="citation => previewVersion(citation.version_id, citationLocator(citation))" />
                        <small v-if="task.status === 'completed' && !task.citations?.length && task.answer !== '无法根据已授权证据确定。'"
                          class="answer-uncited">{{ hasBusinessOnlyReceipt(activities, steps) ? '未引用文档' : '未引用资料' }}</small>
                      </section>
                    </div>
                  </div>
                  <section v-else-if="task.stream.text.value.trim() || task.status !== 'completed' && (task.status !== 'pending' || steps.length || activities.length)"
                    class="conversation-task-answer" :class="{ 'is-summary-only': !isTurnProcessExpanded(currentTurnCollapseKey) }" :data-task-id="task.task_id">
                    <div class="turn-collapse-shell" :data-collapsed="!isTurnProcessExpanded(currentTurnCollapseKey)"
                      :aria-hidden="!isTurnProcessExpanded(currentTurnCollapseKey)" :inert="!isTurnProcessExpanded(currentTurnCollapseKey) || undefined">
                      <div class="turn-collapse-clip">
                        <h3>{{ task.title }}</h3>
                      </div>
                    </div>
                    <ConversationRunArtifacts :key="traceConnection" :steps="steps" :activities="activities" :comparison="null" :tasks="[task]"
                      :citations="(task.citations || []).filter(citation => canPreviewCitation(citation, false) || isWebCitation(citation))"
                      :run-status="task.status === 'running' ? runStatus : task.status" :has-answer="Boolean(task.stream.text.value.trim())"
                      :reduce-motion="reduceMotion" :process-collapsed="!isTurnProcessExpanded(currentTurnCollapseKey)"
                      @preview="previewVersion" />
                    <LiveAnswerText v-if="task.stream.text.value.trim()" :stream="task.stream" :citations="numberedCitations(task.citations || [])"
                      :historical="false" :active="running && task.status === 'running'"
                      :context-key="`${messageContextKey}:${runId}:${task.task_id}${task.status === 'awaiting_input' ? ':partial' : ''}`"
                      :reduce-motion="reduceMotion" @citation="citation => previewVersion(citation.version_id, citationLocator(citation))" />
                    <small v-if="task.status === 'completed' && !task.citations?.length && task.answer !== '无法根据已授权证据确定。'"
                      class="answer-uncited">{{ hasBusinessOnlyReceipt(activities, steps) ? '未引用文档' : '未引用资料' }}</small>
                  </section>
                </template>
              </template>
              <LiveAnswerText v-else-if="timelineHasAnswer" :stream="answerStream" :citations="numberedCitations(runTasks.length === 1 ? runTasks[0].citations || [] : citations)" :historical="false" :active="running" :context-key="`${messageContextKey}:${runId}${runTasks[0]?.status === 'awaiting_input' ? ':partial' : ''}`" :reduce-motion="reduceMotion" @citation="citation => previewVersion(citation.version_id, citationLocator(citation))" />
              <small v-if="!liveTrace.sections.length && runStatus === 'completed' && !citations.length && hasAnswer && answer !== '无法根据已授权证据确定。'" class="answer-uncited">{{ hasBusinessOnlyReceipt(runActivities, runSteps) ? '未引用文档' : '未引用资料' }}</small>
              <div v-if="hasAnswer || (turnPlan(currentTurnCollapseKey).mode === 'completed_summary' && turnHasCollapsibleProcess(turnPlan(currentTurnCollapseKey), liveTrace))" class="answer-footer-actions">
                <button v-if="hasAnswer" type="button" class="quiet answer-copy" :class="{ 'copy-success': copiedAnswerId === 'current' }" :aria-label="copiedAnswerId === 'current' ? '已复制' : '复制回答'" :title="copiedAnswerId === 'current' ? '已复制' : '复制回答'" @click="copyAnswer(answer, 'current')"><UiIcon :name="copiedAnswerId === 'current' ? 'check' : 'copy'" /></button>
                <button v-if="turnPlan(currentTurnCollapseKey).mode === 'completed_summary' && turnHasCollapsibleProcess(turnPlan(currentTurnCollapseKey), liveTrace)"
                  type="button" class="quiet turn-process-toggle" :aria-expanded="isTurnProcessExpanded(currentTurnCollapseKey)"
                  @click="toggleCompletedTurnProcess(currentTurnCollapseKey, historyTurnIdsForPlan(currentTurnCollapseKey))">
                  <span>{{ isTurnProcessExpanded(currentTurnCollapseKey) ? '收起过程' : (turnPlan(currentTurnCollapseKey).absorbedKeys.length ? '查看完整过程' : '查看过程') }}</span>
                  <span class="turn-process-chevron" aria-hidden="true"></span>
                </button>
              </div>
            </div>
            <ConversationClarification v-if="runId && pendingClarification && runStatus === 'awaiting_input'"
              :owner-id="authenticatedUserId" :run-id="runId" :request="pendingClarification" :context-key="messageContextKey" :task-title="clarificationTaskTitle"
              :get-csrf="csrfHeaders" :disabled="recovering || cancelling || running"
              @answered="clarificationAnswered" @refresh="recoverRun(false, $event)" @identity-expired="forgetIdentity" />
          </article>
        </ConversationMessageViewport>
        <nav v-if="runId" class="conversation-run-actions" aria-label="问答状态">
          <span class="ws-sr-only" role="status" aria-live="polite">{{ runStatusLabel }}</span>
        </nav>
        <p v-if="error" class="conversation-inline-notice" role="alert">{{ error }}</p>
        <p v-if="deleteError && !deleteTarget" class="conversation-inline-notice" role="alert">{{ deleteError }}</p>
        <p v-if="answerCopyError" class="conversation-inline-notice" role="alert">{{ answerCopyError }}</p>
        <div class="conversation-compose-area">
          <div v-if="showTaskList" ref="composerOverlay" class="conversation-task-overlay"><TurnTaskChecklist :tasks="runTasks" :run-status="runStatus" /></div>
          <div v-if="conversationId === null" class="composer-tray">
            <div class="conversation-project-range">
            <ConversationGroupPicker v-if="conversationId === null" :owner-id="authenticatedUserId" :context-key="projectPickerContext"
              :selected-group="selectedGroup" :disabled="conversationBusy || historyLoading"
              @select="selectConversationGroup" @identity-expired="forgetIdentity" />
            </div>
          </div>
          <form class="conversation-composer" @submit.prevent="submitComposerForm">
            <label for="conversation-question" class="conversation-visually-hidden">提问内容</label>
            <textarea id="conversation-question" ref="composerInput" v-model="query" rows="1" placeholder="向你的知识提问…" aria-describedby="conversation-composer-hint" @input="resizeComposer"
              @keydown="submitComposerKey" @keyup="releaseComposerKey" @compositionstart="startComposerComposition" @compositionend="endComposerComposition" @pointerdown="composerPointerDown" @blur="blurComposer"></textarea>
            <span id="conversation-composer-hint" class="conversation-visually-hidden">Enter发送，Shift+Enter换行</span>
            <div class="conversation-composer-tools">
              <span class="ws-composer-hint" aria-hidden="true">Enter 发送 · Shift+Enter 换行</span>
              <ConversationModelPicker :owner-id="authenticatedUserId" :context-key="chatModelContext"
                :disabled="conversationBusy || historyLoading" @select="selectChatModel" @ready="chatModelReady = $event" @identity-expired="forgetIdentity" />
              <button v-if="runId && (running || runPending)" type="button" class="conversation-send secondary" aria-label="停止生成" :title="cancelling ? '正在确认停止…' : '停止生成'" :disabled="cancelling || recovering" @click="cancelAsk"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="1"></rect></svg></button>
              <button v-else type="button" class="conversation-send primary" aria-label="发送" :title="runStatus === 'creating' ? '正在创建…' : '发送'" :disabled="!query.trim() || conversationBusy || historyLoading || !chatModelReady || !selectedChatModel" @click="sendComposerButton"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5m-6 6 6-6 6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"></path></svg></button>
            </div>
          </form>
          <div class="ws-composer-spacer" aria-hidden="true"></div>
          <button v-if="!historyLoading && !historyTurns.length && !currentQuestion" type="button" class="quiet ws-chat-files-link" @click="selectWorkspaceSection('files')"><UiIcon name="file" />管理问答所用的文件</button>
        </div>
        <template #preview><DocumentPreviewPanel embedded :preview="preview" :loading="previewLoading" :image-loading="previewImageLoading" :error="previewError"
          @close="closePreview" @page="changePreviewPage" @jump-page="jumpPreviewPage" @region="locatePreviewRegion" @image-failed="previewImageFailed" /></template>
        </ConversationPreviewLayout>
      </main>
      </div>
    </div>
    <SelfPasswordChange ref="selfPasswordChange" :key="authenticatedUserId" :owner-id="authenticatedUserId"
      :get-csrf="csrfHeaders" :mfa-enabled="mfaEnabled === true" @password-changed="passwordChanged" @identity-expired="forgetIdentity" />
    <AutomaticUploadDialog ref="automaticUploadDialog" :key="authenticatedUserId" :owner-id="authenticatedUserId" :get-csrf="csrfHeaders" :navigation-busy="false"
      @identity-expired="forgetIdentity" @assigned="automaticUploadAssigned" @shared="automaticGroupShared" @show-progress="showUploadProgress" @activity="activeUploads = $event" />
    <dialog v-if="deleteTarget" ref="deleteDialog" class="conversation-delete-dialog" aria-labelledby="conversation-delete-heading" @cancel.prevent="cancelDeleteConversation"
      @pointerdown="deleteBackdrop.pointerdown" @pointercancel="deleteBackdrop.pointercancel" @click="deleteBackdrop.click">
      <div class="delete-dialog-body">
        <div class="delete-dialog-icon" aria-hidden="true"><UiIcon name="trash" /></div>
        <h2 id="conversation-delete-heading">删除对话</h2>
        <p class="conversation-delete-title">{{ deleteTarget.title }}</p>
        <p class="delete-dialog-desc">仅删除这段对话，文件不受影响。</p>
        <p v-if="deleteError" class="alert delete-dialog-alert" role="alert">{{ deleteError }}</p>
      </div>
      <div class="delete-dialog-actions">
        <button type="button" class="delete-dialog-confirm" :disabled="deletingConversationId !== null" @click="confirmDeleteConversation">确认删除</button>
        <p class="delete-dialog-hint">按 Esc 或点击空白处返回</p>
      </div>
    </dialog>
    <WorkspaceCommandPalette
      :open="commandPaletteOpen"
      :role="authenticatedRole"
      :appearance="effectiveAppearance"
      :conversations="historyConversations"
      :management-categories="managementCategories"
      @close="closeCommandPalette"
      @new-chat="newConversation"
      @select-section="selectWorkspaceSection"
      @select-management="navigateFromCommandPalette"
      @select-conversation="id => loadHistory(id)"
      @toggle-appearance="toggleWorkspaceAppearance"
      @open-upload="openAutomaticUpload(null)"
    />
    <ToastHost :reduce-motion="reduceMotion" />
  </div>
  <div v-else class="app-shell" :data-reduced-motion="reduceMotion" :inert="loginTransitionActive || undefined" :aria-hidden="loginTransitionActive || undefined">
    <header class="topbar"><div class="brand"><BrandMark class="brand-mark" /><div><strong>MCP RAG Agent</strong><small>智能知识工作台</small></div></div><label class="library-picker">当前知识库<select v-model="libraryId" aria-label="当前知识库" @change="onLibraryChange"><option value="" disabled>选择知识库</option><option v-for="library in libraries" :key="library.id" :value="String(library.id)">{{ library.name }}</option></select></label><div class="identity"><span>{{ authenticatedUsername || '未登录' }}</span><span class="status-dot" aria-hidden="true"></span></div></header>
    <label class="motion-preference"><input v-model="reduceMotion" type="checkbox">减少动效</label>
    <div v-if="isAuthenticated" class="layout"><nav class="sidebar" aria-label="业务区域"><button v-for="section in sections" :key="section.id" class="nav-item" :aria-label="section.label" :aria-current="activeSection === section.id ? 'page' : undefined" :class="{ active: activeSection === section.id }" @click="selectSection(section.id)"><span class="nav-icon" aria-hidden="true">{{ section.label.slice(0, 1) }}</span>{{ section.label }}</button></nav>
      <main class="content"><section class="welcome-row"><div><p class="eyebrow">{{ currentLibrary?.name || '工作区' }}</p><h1>{{ sections.find(item => item.id === activeSection)?.label }}</h1><p class="muted">资料、证据和运行状态集中在一个受权工作区。</p></div><div class="run-chip" :class="runStatus" role="status" aria-live="polite"><span class="status-pulse" aria-hidden="true"></span>{{ runStatusLabel }}</div></section>
        <section v-if="['workspace', 'search'].includes(activeSection)" class="panel search-panel" aria-label="提问与回答依据">
          <div class="panel-heading"><h2>提问</h2><span class="panel-kicker">{{ citations.length }} 个引用</span></div>
          <form @submit.prevent="ask">
            <input v-model="query" aria-label="提问内容" placeholder="输入问题、文档关键词或条款编号">
            <button class="primary" type="submit" :disabled="!libraryId || !query.trim() || running || runPending || recovering || historyLoading">{{ running ? '回答中' : '提问' }}</button>
            <button v-if="running" class="quiet danger" type="button" :disabled="cancelling" @click="cancelAsk">取消</button>
          </form>
          <p class="muted">系统将在当前授权知识库中查找依据并回答。</p>
          <p v-if="runId" role="status" aria-live="polite">{{ runStatusLabel }}</p>
          <div v-if="answer" class="answer-box"><span class="panel-kicker">模型回答</span><p>{{ answer }}</p></div>
          <div v-if="citations.length" class="citation-list" aria-label="回答依据">
            <button v-for="citation in citations" :key="citation.chunk_id" type="button" class="citation" @click="previewVersion(citation.version_id, citationLocator(citation))">证据 {{ citation.chunk_id }} · 版本 {{ citation.version_id }} · {{ citation.locator?.page ? `第 ${citation.locator.page} 页` : citation.locator?.sheet || citation.locator?.section || '原文定位' }} · 打开原文</button>
          </div>
          <p v-if="error" class="alert" role="alert">{{ error }}</p>
        </section>
        <details v-if="['workspace', 'search'].includes(activeSection)" class="panel standard-query-scope">
          <summary>标准适用范围</summary>
          <p class="muted">留空按当前时间检索；历史日期和项目依据同时用于检索与问答。问答限定适用范围时，项目依据、地域和用途须同时填写。此条件不会扩大知识库权限。</p>
          <div class="scope-fields">
            <label>查询日期<input v-model="standardAsOf" type="date" :disabled="running || runPending || recovering" aria-label="标准查询日期"></label>
            <label>地域代码<input v-model="standardRegion" maxlength="64" pattern="[A-Z][A-Z0-9_-]{0,63}" placeholder="如 CN-BJ" :disabled="running || runPending || recovering"></label>
            <label>用途代码<input v-model="standardPurpose" maxlength="64" pattern="[A-Z][A-Z0-9_-]{0,63}" placeholder="如 DESIGN" :disabled="running || runPending || recovering"></label>
            <label><input v-model="standardProjectBasis" type="checkbox" :disabled="!currentLibrary?.project || running || runPending || recovering">使用当前库所属项目的标准依据</label>
          </div>
        </details>
          <nav v-if="runId && ['workspace', 'search'].includes(activeSection)" aria-label="问答运行恢复">
            <button v-if="runPending && !running" type="button" :disabled="cancelling" @click="cancelAsk">取消本次问答</button>
            <span v-if="recovering" role="status">正在同步问答状态</span>
          </nav>
        <section v-if="activeSection === 'search'" class="panel" aria-label="会话历史">
          <div class="panel-heading"><h2>{{ conversationId ? `会话 #${conversationId} · 可继续提问` : '会话历史' }}</h2>
            <button type="button" :disabled="running || runPending || recovering || historyLoading" @click="newConversation">新对话</button>
            <button type="button" :disabled="running || runPending || recovering || historyLoading" @click="loadHistory()">查看历史会话</button>
            <button v-if="conversationId" type="button" :disabled="running || runPending || recovering || historyLoading" @click="loadHistory(conversationId)">刷新回合</button></div>
          <p v-if="historyLoading" role="status">正在重新检查历史来源</p>
          <ul><li v-for="item in historyConversations" :key="item.id"><button type="button" :disabled="running || runPending || recovering || historyLoading" @click="loadHistory(item.id)">会话 #{{ item.id }} · {{ item.created_at }}</button></li></ul>
          <article v-for="turn in historyTurns" :key="turn.id" class="answer-box"><template v-if="turn.available"><strong>{{ turn.question }}</strong><p>{{ turn.answer }}</p>
            <button v-for="citation in turn.citations" :key="citation.chunk_id" type="button" @click="previewVersion(citation.version_id, citationLocator(citation))">证据 {{ citation.chunk_id }} · 版本 {{ citation.version_id }}</button></template>
            <p v-else>此回合未完成或来源已不可用，内容已隐藏。</p></article>
          <button v-if="historyCursor" type="button" :disabled="running || runPending || recovering || historyLoading" @click="loadHistory(conversationId, historyCursor)">查看更早记录</button>
        </section>
        <DocumentWorkbench v-if="activeSection === 'documents'" :records="documents"
          :loading="loadingSection" :exporting="exportPending" :error="error" :offset="documentOffset"
          :has-next="documentHasNext" :has-library="Boolean(libraryId)"
          :library-id="libraryId" :get-csrf="csrfHeaders"
          v-model:query="documentQuery" v-model:status="documentStatus"
          @filter="applyDocumentFilters" @refresh="refreshSection('documents')"
          @page="changeDocumentPage" @preview="previewVersion" @export="exportDocuments" />
        <EvidenceWorkflowWorkbench v-if="activeSection === 'evidence-workflow'" :library-id="libraryId" :get-csrf="csrfHeaders" @preview="previewVersion" />
        <UploadWorkbench v-if="activeSection === 'uploads'" :library-id="libraryId" :tasks="uploadTasks"
          :owner-id="authenticatedUserId"
          :loading="loadingSection" :error="error" :pending="parsePending" :get-csrf="csrfHeaders"
          @refresh="refreshSection('uploads')" @received="refreshSection('uploads')"
          @preview="previewVersion" @action="actOnParse" />
        <ProjectAccessWorkbench v-if="activeSection === 'access'" :get-csrf="csrfHeaders" />
        <section v-if="activeSection === 'access' && currentLibrary" class="panel">
          <div class="panel-heading"><h2>知识库权限</h2><button class="secondary" type="button" @click="refreshSection('access')">刷新</button></div>
          <form @submit.prevent="requestActionAccess"><label>申请当前库动作 <select v-model="requestedAction"><option value="download">下载原文</option><option value="export">导出许可</option></select></label><button type="submit" :disabled="requestingAccess || !currentLibrary">提交申请</button></form>
          <p v-if="accessStatus" role="status">{{ accessStatus }}</p><p v-if="error" role="alert">{{ error }}</p>
          <nav aria-label="权限申请分页"><button type="button" :disabled="loadingSection || !accessHasPrevious" @click="changeAccessPage(-1)">上一页</button><span>第 {{ accessPage }} 页</span><button type="button" :disabled="loadingSection || !accessHasNext" @click="changeAccessPage(1)">下一页</button></nav>
          <div v-for="request in accessRequests" :key="request.id" class="task-row"><strong>申请 #{{ request.id }}</strong><span>{{ request.status }}</span><small>{{ request.action }} · 策略 {{ request.policy_version }}</small><div class="row-actions"><button v-if="request.can_approve" class="link-button" type="button" @click="decideAccess(request, 'approve')">批准</button><button v-if="request.can_reject" class="link-button danger-text" type="button" @click="decideAccess(request, 'reject')">拒绝</button></div></div><p v-if="!accessRequests.length" class="empty">暂无权限申请</p>
        </section>
        <section v-if="activeSection === 'entities'" class="panel">
          <h2>实体与别名</h2>
          <label>关系范围 <select v-model="relationType" @change="changeRelationType"><option value="">全部关系</option><option value="belongs_to">属于</option><option value="references">引用</option><option value="applies_to">适用</option><option value="supersedes">替代</option><option value="connects">连接</option><option value="describes">描述</option><option value="same_as">同一实体</option></select></label>
          <form @submit.prevent="searchEntities"><label>名称或别名 <input v-model="entityQuery" required maxlength="255"></label><button type="submit">查询实体</button></form>
          <p v-if="loadingSection" role="status">正在查询实体</p><p v-if="error" role="alert">{{ error }}</p>
          <div class="entity-grid"><article v-for="entity in entities" :key="entity.id" class="entity-item"><span>{{ entity.type }}</span><strong>{{ entity.name }}</strong><button type="button" @click="openEntity(entity.id)">查看一跳证据</button><button type="button" @click="openEntity(entity.id, 2)">查看两跳证据</button></article></div>
          <p v-if="!entities.length">请输入名称查询当前知识库内的实体。</p>
          <section v-if="entityGraph" aria-label="实体关系证据">
            <p v-if="entityGraph.truncated" role="status">结果达到显示上限，仅展示部分关系。</p>
            <p v-if="!entityGraph.nodes?.length">实体不可见或权限已变化。</p>
            <svg v-if="entityGraph.nodes?.length" class="entity-canvas" viewBox="0 0 380 210" role="img" aria-label="受权实体关系图">
              <g v-for="edge in entityGraph.edges" :key="`line-${edge.id}`"><line :x1="nodePoint(edge.subject_id).x" :y1="nodePoint(edge.subject_id).y" :x2="nodePoint(edge.object_id).x" :y2="nodePoint(edge.object_id).y" stroke="#9db5bf" stroke-width="1.5"></line><text :x="(nodePoint(edge.subject_id).x + nodePoint(edge.object_id).x) / 2" :y="(nodePoint(edge.subject_id).y + nodePoint(edge.object_id).y) / 2 - 4" class="entity-edge-label">{{ edge.predicate }}</text></g>
              <g v-for="node in entityGraph.nodes" :key="`node-${node.id}`" tabindex="0" :aria-label="`${node.name}，${node.type}`"><circle :cx="nodePoint(node.id).x" :cy="nodePoint(node.id).y" r="20" fill="#edf6f5" stroke="#2f9f98"></circle><text :x="nodePoint(node.id).x" :y="nodePoint(node.id).y + 4" text-anchor="middle" class="entity-node-label">{{ node.name.slice(0, 8) }}</text></g>
            </svg>
            <article v-for="node in entityGraph.nodes" :key="node.id"><h3>{{ node.name }} · {{ node.type }}</h3><button v-for="alias in node.aliases" :key="alias.id" type="button" @click="previewVersion(alias.evidence.version_id, alias.evidence.locator)">别名 {{ alias.name }} · 查看来源</button></article>
            <ul><li v-for="edge in entityGraph.edges" :key="edge.id">{{ entityGraph.nodes.find((node: any) => node.id === edge.subject_id)?.name }} → {{ edge.predicate }} → {{ entityGraph.nodes.find((node: any) => node.id === edge.object_id)?.name }} <button type="button" @click="previewVersion(edge.evidence.version_id, edge.evidence.locator)">查看关系证据</button></li></ul>
          </section>
        </section>
        <section v-if="activeSection === 'reviews'" class="panel">
          <div class="panel-heading"><h2>审核队列</h2><button class="secondary" type="button" :disabled="loadingSection" @click="refreshSection('reviews')">刷新</button></div>
          <p v-if="loadingSection" role="status">正在加载审核队列</p><p v-if="error" class="alert" role="alert">{{ error }}</p>
          <div v-for="review in reviews" :key="review.id" class="task-row">
            <strong>审核 #{{ review.id }}</strong><span>{{ review.status || review.decision }}</span>
            <small>{{ review.kind || review.task_type || '待处理' }} · 版本 {{ review.version_id }}</small>
            <LocalScreeningSummary :summary="review.local_screening || null" @preview="previewVersion" />
            <div v-if="review.decision === 'pending'" class="row-actions"><button class="link-button" type="button" @click="updateReview(review, 'accepted')">接受</button><button class="link-button danger-text" type="button" @click="updateReview(review, 'rejected')">驳回</button></div>
            <div v-else-if="review.decision === 'deferred'" class="row-actions"><button class="link-button" type="button" @click="updateReview(review, 'retry')">重新排队</button></div>
          </div>
          <p v-if="!reviews.length && !loadingSection && !error" class="empty">暂无待审核内容</p>
          <nav aria-label="审核队列分页"><button type="button" :disabled="loadingSection || reviewOffset === 0" @click="changeReviewPage(-1)">上一页</button><span>第 {{ reviewOffset / 20 + 1 }} 页</span><button type="button" :disabled="loadingSection || !reviewHasNext" @click="changeReviewPage(1)">下一页</button></nav>
        </section>
        <GraphCandidateWorkbench v-if="activeSection === 'entities'" :library-id="libraryId" :get-csrf="csrfHeaders" @preview="previewVersion" />
        <EntityMergeWorkbench v-if="activeSection === 'entities'" :library-id="libraryId" :get-csrf="csrfHeaders" @preview="previewVersion" @changed="clearEntityResults" />
        <EvidenceFeedbackWorkbench v-if="activeSection === 'reviews'" :library-id="libraryId"
          :get-csrf="csrfHeaders" @preview="previewVersion" />
        <RuntimeWorkbench v-if="activeSection === 'operations'" :library-id="libraryId" />
        <ModelConfigurationWorkbench v-if="activeSection === 'models'" :owner-id="authenticatedUserId" :get-csrf="csrfHeaders" :library-id="Number(libraryId) || null" @changed="resetChatModel" @identity-expired="forgetIdentity" />
        <DocumentPreviewPanel :preview="preview" :loading="previewLoading" :image-loading="previewImageLoading" :error="previewError"
          @close="closePreview" @page="changePreviewPage" @jump-page="jumpPreviewPage" @region="locatePreviewRegion" @image-failed="previewImageFailed" />
      </main>
    </div>
    <section class="login-strip"><div class="session-actions"><span>已登录：{{ authenticatedUsername }}</span><button class="quiet" type="button" :disabled="signingIn" @click="signOut">退出登录</button></div></section>
  </div>
  <section v-if="loginTransitionActive" class="login-transition" role="status" aria-label="正在进入工作区">
    <LoginMeteorTransition @finished="finishLoginTransition" />
    <button class="meteor-skip" type="button" @click="finishLoginTransition">跳过</button>
  </section>
</template>

<style scoped>
.conversation-compose-area { position: relative; z-index: 3; }
.conversation-task-overlay { position: absolute; inset: auto 24px calc(100% + 8px); max-height: min(50dvh, 24rem); overflow-y: auto; }
@media (max-width: 720px) { .conversation-task-overlay { left: 0; right: 0; } }
.conversation-task-answer + .conversation-task-answer { margin-top: 18px; }
.conversation-task-answer.is-summary-only { margin-top: 0; }
.conversation-task-answer > h3,
.conversation-task-answer > .turn-collapse-shell > .turn-collapse-clip > h3 { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; overflow-wrap: anywhere; margin: 0 0 6px; font-size: 12px; font-weight: 550; color: var(--muted); line-height: 1.5; }
.session-check { display: grid; place-items: center; min-height: 100svh; background: var(--mra-bg); color: var(--mra-text); font-size: 14px; }
.session-check-inner { display: grid; justify-items: center; gap: 14px; color: var(--muted); font-size: 13px; letter-spacing: 0.04em; }
.session-check-mark { width: 38px; height: 38px; color: var(--mra-brand); animation: mra-session-breathe 1.8s ease-in-out infinite; }
@keyframes mra-session-breathe { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: 0.45; transform: scale(0.94); } }
@media (prefers-reduced-motion: reduce) { .session-check-mark { animation: none; } }
.login-transition { position: fixed; inset: 0; z-index: 100; overflow: hidden; }
.meteor-skip { position: absolute; z-index: 2; top: 24px; right: 5vw; padding: 5px 14px; border: 1px solid rgb(228 201 152 / 22%); border-radius: 24px; background: rgb(255 255 255 / 4%); color: rgb(230 220 200 / 70%); font-size: 12px; letter-spacing: 2px; cursor: pointer; transition: color .32s, border-color .32s; }
.meteor-skip:hover { color: #e6dcc8; border-color: rgb(228 201 152 / 45%); }
.brand-mark.mra-flow-mark { width: 26px; height: 26px; color: var(--mra-text); background: transparent; border-radius: 0; }
.conversation-welcome-mark.mra-flow-mark { width: 48px; height: 48px; color: var(--mra-muted); background: transparent; border: 0; }
.scope-fields { display: flex; flex-wrap: wrap; gap: 16px; margin-top: 12px; }
.scope-fields label { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.scope-fields label:last-child { flex-direction: row; align-items: center; }
.scope-fields input:not([type=checkbox]) { width: 100%; max-width: 240px; box-sizing: border-box; }
.standard-query-scope summary { cursor: pointer; }
</style>
