import {
  DEMO_DOCUMENTS,
  DEMO_GRAPH,
  DEMO_GROUP_MEMBERS,
  DEMO_GROUPS,
  DEMO_LIBRARIES,
  DEMO_MODELS,
  DEMO_NOTIFICATIONS,
  DEMO_USER,
  INITIAL_DEMO_CONVERSATIONS,
  buildDemoGroupFiles,
  buildDemoPdfPreviewPayload,
  makeDemoCitation,
  renderDemoPdfPagePng,
  type DemoConversation,
} from './demoFixtures'

type DemoState = {
  authenticated: boolean
  conversations: DemoConversation[]
  documents: typeof DEMO_DOCUMENTS
  notifications: typeof DEMO_NOTIFICATIONS
  nextConversationId: number
  nextRunId: number
  runs: Map<number, {
    conversationId: number
    question: string
    answer: string
    citations: ReturnType<typeof makeDemoCitation>[]
    status: 'queued' | 'running' | 'completed' | 'cancelled'
  }>
}

function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  })
}

function startsOnLoginScreen(): boolean {
  try {
    return new URLSearchParams(window.location.search).get('demo') === 'login'
  } catch {
    return false
  }
}

function createInitialState(): DemoState {
  return {
    authenticated: !startsOnLoginScreen(),
    conversations: structuredClone(INITIAL_DEMO_CONVERSATIONS),
    documents: structuredClone(DEMO_DOCUMENTS),
    notifications: structuredClone(DEMO_NOTIFICATIONS),
    nextConversationId: 600,
    nextRunId: 8000,
    runs: new Map(),
  }
}

function buildDemoReply(question: string) {
  const q = question.toLowerCase()
  const citations = q.includes('球体') || q.includes('图谱') || q.includes('3d')
    ? [makeDemoCitation(1, DEMO_DOCUMENTS[2]!, 1), makeDemoCitation(2, DEMO_DOCUMENTS[0]!, 2)]
    : [makeDemoCitation(1, DEMO_DOCUMENTS[0]!, 1), makeDemoCitation(2, DEMO_DOCUMENTS[1]!, 1)]
  const answer = `已收到问题：**${question.trim()}**。\n\n当前 **MCP RAG Agent 纯前端 Live Demo** 已完成模拟检索与引用绑定：\n\n1. **混合召回与精排**：Milvus Dense + BM25 经 RRF (k = 60) 融合并由 bge-reranker-v2-m3 精排 [1]。\n2. **MCP 受权工具校验**：仅暴露最小权限白名单工具，轨迹透明可控 [2]。\n3. **证据级回溯**：点击 [1] 或 [2] 可打开右侧模拟 PDF 原文页图与高亮区域 [1]。`
  return { answer, citations }
}

// A demo on a reused localhost port must never open a real account's drafts,
// upload queue, model presets or graph. Its state lasts for this page only.
function temporaryStorage(): Storage {
  const entries = new Map<string, string>()
  return {
    get length() { return entries.size },
    clear() { entries.clear() },
    key(index: number) { return [...entries.keys()][index] ?? null },
    getItem(key: string) { return entries.get(String(key)) ?? null },
    removeItem(key: string) { entries.delete(String(key)) },
    setItem(key: string, value: string) { entries.set(String(key), String(value)) },
  }
}

export function installDemoMode(): boolean {
  const win = window as unknown as {
    __MCP_RAG_DEMO_INSTALLED__?: boolean
    fetch: typeof fetch
    EventSource: typeof EventSource
  }
  if (win.__MCP_RAG_DEMO_INSTALLED__) return true
  Object.defineProperties(window, {
    localStorage: { value: temporaryStorage(), configurable: true },
    sessionStorage: { value: temporaryStorage(), configurable: true },
  })
  win.__MCP_RAG_DEMO_INSTALLED__ = true

  const state = createInitialState()
  const nativeFetch = window.fetch.bind(window)

  document.documentElement.dataset.demoMode = startsOnLoginScreen() ? 'login' : 'workspace'

  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const rawUrl = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    const parsed = new URL(rawUrl, window.location.origin)
    if (parsed.origin !== window.location.origin) throw new TypeError('Demo is offline')
    if (!parsed.pathname.startsWith('/api/')) {
      const method = init?.method || (input instanceof Request ? input.method : 'GET')
      if (!['GET', 'HEAD'].includes(method.toUpperCase())) throw new TypeError('Demo is offline')
      return nativeFetch(input, { ...init, credentials: 'omit', redirect: 'error' })
    }

    const path = parsed.pathname
    const method = (init?.method || (input instanceof Request ? input.method : 'GET')).toUpperCase()
    const bodyText = typeof init?.body === 'string' ? init.body : ''
    let body: Record<string, unknown> = {}
    if (bodyText) {
      try { body = JSON.parse(bodyText) as Record<string, unknown> } catch { body = {} }
    }

    // Installation & Auth
    if (path === '/api/installation/status/') return jsonResponse({ status: 'initialized' })
    if (path === '/api/identity/csrf/') return jsonResponse({ ok: true })
    if (path === '/api/identity/me/') {
      return state.authenticated ? jsonResponse(DEMO_USER) : jsonResponse({ detail: 'unauthenticated' }, 401)
    }
    if (path === '/api/identity/login/' && method === 'POST') {
      state.authenticated = true
      return jsonResponse({ ok: true })
    }
    if (path === '/api/identity/logout/' && method === 'POST') {
      state.authenticated = false
      return jsonResponse({ ok: true })
    }
    if (path === '/api/identity/notifications/') {
      if (method === 'PUT') {
        const match = path.match(/\/api\/identity\/notifications\/(\d+)\//)
        if (match) {
          const item = state.notifications.find(n => n.id === Number(match[1]))
          if (item) item.read_at = new Date().toISOString()
        }
        return jsonResponse({ ok: true })
      }
      const unreadOnly = parsed.searchParams.get('unread') === 'true'
      const results = unreadOnly ? state.notifications.filter(n => !n.read_at) : state.notifications
      return jsonResponse({ results, count: results.length, has_next: false })
    }
    const notifMatch = path.match(/^\/api\/identity\/notifications\/(\d+)\/$/)
    if (notifMatch && method === 'PUT') {
      const item = state.notifications.find(n => n.id === Number(notifMatch[1]))
      if (item) item.read_at = new Date().toISOString()
      return jsonResponse({ ok: true })
    }

    // Knowledge Bases & Models
    const demoWriterLabel = 'Demo · Vector'
    if (path === '/api/knowledge-bases/') return jsonResponse({ results: DEMO_LIBRARIES })
    if (path === '/api/model-configurations/available/') {
      return jsonResponse({ results: DEMO_MODELS, default_profile_id: DEMO_MODELS[0]!.id })
    }
    if (path === '/api/model-configurations/') {
      if (method !== 'GET') return jsonResponse({ detail: 'Demo is read-only' }, 403)
      const purpose = parsed.searchParams.get('purpose') ?? 'chat'
      const activation_purposes = ['chat', 'embedding', 'classification', 'graph', 'rerank']
      if (!activation_purposes.includes(purpose)) return jsonResponse({ detail: 'Unknown purpose' }, 400)
      if (purpose === 'embedding') {
        return jsonResponse({
          purpose, activation_purposes, results: [], bindings: [], availability: [], registered_models: [],
          effective_embedding: { status: 'configured', managed: true, label: demoWriterLabel },
        })
      }
      const entries = purpose === 'chat' ? DEMO_MODELS : [
        { id: 200 + activation_purposes.indexOf(purpose), label: 'Demo · ' + purpose, model: 'demo-' + purpose },
      ]
      return jsonResponse({
        purpose, activation_purposes,
        results: entries.map(({ id, model, label }) => ({ id, model, label, purpose, endpoint: 'https://demo.example.test/v1' })),
        bindings: [{ purpose, profile_id: entries[0]!.id, revision: 1 }],
        availability: purpose === 'chat'
          ? DEMO_MODELS.map(({ id, revision }) => ({ profile_id: id, revision, is_open: true, verified_at: null }))
          : [],
      })
    }
    if (path === '/api/model-configurations/test/' && method === 'POST'
      && body?.purpose === 'embedding' && body.use_current === true && Object.keys(body).length === 2) {
      return jsonResponse({ source: 'current_embedding', label: demoWriterLabel, demo: true })
    }
    if (path.startsWith('/api/model-configurations/')) return jsonResponse({ detail: 'Demo is read-only' }, 403)

    // 3D Knowledge Graph
    if (path === '/api/knowledge-graph/') {
      return jsonResponse(DEMO_GRAPH)
    }

    // Conversation Sidebar, History & Scope
    if (path === '/api/conversation/history/' && parsed.searchParams.get('view') === 'sidebar') {
      const results = state.conversations.map(conv => ({
        id: conv.id,
        title: conv.title,
        created_at: conv.created_at,
        last_activity_at: conv.last_activity_at,
        ...(conv.group ? { group: conv.group } : {}),
        latest_run: conv.turns[0] ? { id: conv.turns[0].id, status: conv.turns[0].status } : null,
      }))
      return jsonResponse({ results, next_cursor: null })
    }

    const scopeMatch = path.match(/^\/api\/conversation\/history\/(\d+)\/scope\/$/)
    if (scopeMatch) {
      const convId = Number(scopeMatch[1])
      const conv = state.conversations.find(c => c.id === convId)
      const hasGroup = !!conv?.group
      return jsonResponse({
        version: 'conversation-scope/v1',
        conversation_id: convId,
        conversation_revision: 1,
        project_id: hasGroup ? conv!.group!.id : null,
        project_revision: hasGroup ? 1 : null,
        scope_definition: hasGroup ? { version: 1, mode: 'group', group_id: conv!.group!.id } : { version: 1, mode: 'all' },
      })
    }

    if (path === '/api/conversation/projects/' && method === 'GET') {
      return jsonResponse({ results: [], next_before: null })
    }

    const projectConvsMatch = path.match(/^\/api\/conversation\/projects\/(\d+)\/conversations\/$/)
    if (projectConvsMatch) {
      return jsonResponse({ results: [], next_cursor: null })
    }

    const projectMatch = path.match(/^\/api\/conversation\/projects\/(\d+)\/$/)
    if (projectMatch) {
      const id = Number(projectMatch[1])
      const group = DEMO_GROUPS.find(g => g.id === id)
      if (!group) return jsonResponse({ detail: 'not_found' }, 404)
      return jsonResponse({
        id: group.id,
        name: group.name,
        revision: 1,
        scope_definition: { version: 1, mode: 'group', group_id: group.id },
        scope_status: 'available',
        created_at: '2026-12-10T08:00:00Z',
        updated_at: '2026-12-19T08:00:00Z',
      })
    }

    const historyMatch = path.match(/^\/api\/conversation\/history\/(\d+)\/$/)
    if (historyMatch) {
      const convId = Number(historyMatch[1])
      if (method === 'DELETE') {
        state.conversations = state.conversations.filter(c => c.id !== convId)
        return jsonResponse({ ok: true })
      }
      const conv = state.conversations.find(c => c.id === convId)
      if (!conv) return jsonResponse({ detail: 'not_found' }, 404)
      return jsonResponse({ id: conv.id, results: conv.turns, next_before: null })
    }

    if (path === '/api/conversation/runs/' && method === 'POST') {
      const question = String(body.question || '请介绍 MCP RAG Agent 的核心架构').trim()
      const requestedConvId = typeof body.conversation_id === 'number' ? body.conversation_id : null
      let conv = requestedConvId ? state.conversations.find(c => c.id === requestedConvId) : undefined
      if (!conv) {
        const now = new Date().toISOString()
        conv = {
          id: state.nextConversationId++,
          title: question.length > 24 ? `${question.slice(0, 24)}…` : question,
          created_at: now,
          last_activity_at: now,
          turns: [],
        }
        state.conversations.unshift(conv)
      }
      const runId = state.nextRunId++
      const { answer, citations } = buildDemoReply(question)
      state.runs.set(runId, { conversationId: conv.id, question, answer, citations, status: 'running' })
      conv.turns.unshift({
        id: runId,
        status: 'completed',
        answer_visible: true,
        question,
        answer,
        citations,
        artifacts: {
          steps: [
            { step_id: 'intent', status: 'completed', elapsed_ms: 110, result: 'mixed' },
            { step_id: 'retrieval', status: 'completed', elapsed_ms: 280 },
            { step_id: 'evidence_validation', status: 'completed', elapsed_ms: 42 },
            { step_id: 'answer_generation', status: 'completed', elapsed_ms: 640 },
          ],
          comparison: null,
          reasoning_deferred: false,
          activities: [
            { action_id: `demo-ret-${runId}`, kind: 'tool', role: 'document', label: 'Milvus Hybrid 召回与 BGE 精排', status: 'completed', elapsed_ms: 280 },
            { action_id: `demo-mcp-${runId}`, kind: 'mcp', role: 'mcp', label: 'MCP 权限白名单核验', status: 'completed', elapsed_ms: 92, tool_name: 'mcp://registry/capabilities' },
          ],
        },
      })
      conv.last_activity_at = new Date().toISOString()
      return jsonResponse({ run_id: runId, conversation_id: conv.id, status: 'queued' }, 201)
    }

    const cancelMatch = path.match(/^\/api\/conversation\/runs\/(\d+)\/cancel\/$/)
    if (cancelMatch && method === 'POST') {
      const run = state.runs.get(Number(cancelMatch[1]))
      if (run) run.status = 'cancelled'
      return jsonResponse({ ok: true, status: 'cancelled' })
    }

    const runDetailMatch = path.match(/^\/api\/conversation\/runs\/(\d+)\/$/)
    if (runDetailMatch) {
      const id = Number(runDetailMatch[1])
      const run = state.runs.get(id)
      if (!run) return jsonResponse({ id, status: 'completed', last_event_sequence: 0 })
      return jsonResponse({ id, status: run.status, last_event_sequence: 0 })
    }

    // Documents & Preview
    if (path === '/api/documents/') {
      const removed = parsed.searchParams.get('removed') === 'true'
      const q = (parsed.searchParams.get('q') || '').trim().toLowerCase()
      const offset = Number(parsed.searchParams.get('offset') || '0')
      const limit = Number(parsed.searchParams.get('limit') || '50')
      const filtered = state.documents
        .filter(d => d.removed === removed && (!q || d.name.toLowerCase().includes(q)))
        .slice(offset, offset + limit)
        .map(d => ({
          id: d.id,
          name: d.name,
          knowledge_base_id: 1,
          excluded: d.excluded,
          removed: d.removed,
          personal_revision: d.personal_revision,
          document_revision: d.document_revision,
          can_delete_private_original: false,
          origin: { kind: 'upload', name: DEMO_USER.username },
          sources: { uploaded_by_me: true, groups: d.groups, assigned_to_me: false },
          versions: [{
            id: d.version_id,
            version: 1,
            status: 'searchable',
            size: d.size,
            sha256: d.sha256,
            updated_at: d.updated_at,
            page_count: d.page_count,
          }],
        }))
      return jsonResponse({ results: filtered, offset, limit, has_next: false })
    }

    const prefMatch = path.match(/^\/api\/documents\/(\d+)\/(personal-state|conversation-preference)\/$/)
    if (prefMatch && method === 'POST') {
      const doc = state.documents.find(d => d.id === Number(prefMatch[1]))
      if (!doc) return jsonResponse({ detail: 'not_found' }, 404)
      if (typeof body.excluded === 'boolean') doc.excluded = body.excluded
      if (typeof body.removed === 'boolean') doc.removed = body.removed
      doc.personal_revision++
      return jsonResponse({ document_id: doc.id, excluded: doc.excluded, removed: doc.removed, revision: doc.personal_revision })
    }

    const previewMatch = path.match(/^\/api\/documents\/versions\/(\d+)\/preview\/$/)
    if (previewMatch) {
      const versionId = Number(previewMatch[1])
      const doc = state.documents.find(d => d.version_id === versionId) || state.documents[0]!
      const page = Number(parsed.searchParams.get('page') || '1')
      if (parsed.searchParams.get('representation') === 'image') {
        const png = await renderDemoPdfPagePng(doc, page)
        return new Response(png, {
          status: 200,
          headers: {
            'Content-Type': 'image/png',
            'X-MCP-Preview-Snapshot': doc.snapshot_sha256,
          },
        })
      }
      if (doc.content_type === 'application/pdf') {
        const rawBbox = parsed.searchParams.get('bbox')
        const bbox = rawBbox ? rawBbox.split(',').map(Number) : undefined
        return jsonResponse(buildDemoPdfPreviewPayload(doc, page, bbox))
      }
      return jsonResponse({
        id: doc.version_id,
        knowledge_base_id: 1,
        source_sha256: doc.sha256,
        name: doc.name,
        version: 1,
        content_type: doc.content_type,
        preview_available: true,
        text: doc.excerpt,
        segments: [{ chunk: 'evidence:1', text: doc.excerpt }],
        focus_chunk: parsed.searchParams.get('chunk') || 'evidence:1',
        truncated: false,
      })
    }

    // Groups
    const managed = path.match(/^\/api\/management\/groups\/(?:(\d+)\/(memberships\/)?)?$/)
    if (managed) {
      if (method !== 'GET') return jsonResponse({ detail: 'Demo is read-only' }, 403)
      const offset = Number(parsed.searchParams.get('offset') || '0')
      const query = (parsed.searchParams.get('q') || '').trim().toLowerCase()
      const groups = DEMO_GROUPS.map(({ id, name, revision, is_system }) => {
        const creator = DEMO_GROUP_MEMBERS[id]?.find(member => member.is_creator)
        return { id, name, revision, is_system, active: true, sharing_clearance: 0,
          creator_id: creator?.user_id ?? null, creator_name: creator?.display_name ?? null }
      })
      if (!managed[1]) {
        const results = groups.filter(g => g.name.toLowerCase().includes(query)).slice(offset, offset + 30)
        return jsonResponse({ results, offset, limit: 30, has_next: false })
      }
      const group = groups.find(g => g.id === Number(managed[1]))
      if (!group) return jsonResponse({ detail: 'not_found' }, 404)
      if (!managed[2]) return jsonResponse(group)
      const results = (DEMO_GROUP_MEMBERS[group.id] ?? []).slice(offset, offset + 30).map(member => ({
        ...member, active: true, clearance: 0, expires_at: null, revision: 1, implicit: false,
      }))
      return jsonResponse({ results, offset, limit: 30, has_next: false })
    }
    if (path === '/api/groups/') {
      const offset = Number(parsed.searchParams.get('offset') || '0')
      const limit = Number(parsed.searchParams.get('limit') || '30')
      const q = (parsed.searchParams.get('q') || '').trim().toLowerCase()
      const results = DEMO_GROUPS.filter(g => !q || g.name.toLowerCase().includes(q)).slice(offset, offset + limit)
      return jsonResponse({ results, limit, offset, has_next: false })
    }
    const groupDetailMatch = path.match(/^\/api\/groups\/(\d+)\/$/)
    if (groupDetailMatch) {
      const group = DEMO_GROUPS.find(g => g.id === Number(groupDetailMatch[1]))
      return group ? jsonResponse(group) : jsonResponse({ detail: 'not_found' }, 404)
    }
    const groupMembersMatch = path.match(/^\/api\/groups\/(\d+)\/memberships\/$/)
    if (groupMembersMatch) {
      const id = Number(groupMembersMatch[1])
      const offset = Number(parsed.searchParams.get('offset') || '0')
      const results = DEMO_GROUP_MEMBERS[id] || []
      return jsonResponse({ results, limit: 30, offset, has_next: false })
    }
    const groupFilesMatch = path.match(/^\/api\/groups\/(\d+)\/files\/$/)
    if (groupFilesMatch) {
      const id = Number(groupFilesMatch[1])
      const offset = Number(parsed.searchParams.get('offset') || '0')
      const limit = Number(parsed.searchParams.get('limit') || '50')
      const files = buildDemoGroupFiles(id).slice(offset, offset + limit)
      const results = parsed.searchParams.get('view') === 'manage'
        ? files.map(({ excluded, removed, personal_revision, ...row }) => row) : files
      return jsonResponse({ results, limit, offset, has_next: false })
    }

    // Generic safe defaults for auxiliary panels in demo mode
    if (path === '/api/health/') return jsonResponse({ status: 'ok', mode: 'demo' })
    if (path === '/api/management/readiness/') {
      if (method !== 'GET') return jsonResponse({ detail: 'Demo is read-only' }, 403)
      return jsonResponse({
        configuration_complete: true, business_ready: false,
        checks: [{ code: 'embedding_model', configured: true, message: `演示向量模型 ${demoWriterLabel}，未连接实际服务。` }],
        message: '仅展示模拟配置，未执行实际部署检查。',
      })
    }
    if (path === '/api/management/graph-sync/' || path === '/api/management/graph-sync/run/') {
      if (method !== 'GET' || path.endsWith('/run/')) return jsonResponse({ detail: 'Demo is read-only' }, 403)
      return jsonResponse({
        model: null, nightly_enabled: false, machine_ready: false,
        schedule: '22:00–06:00 Asia/Shanghai', window_open: false, pending_versions: null, linking: [],
        recent: [{
          id: 1, version_id: 1, document_name: '示例 · 观察手册.txt', model: 'Demo · Graph',
          status: 'paused', error: 'quiet_window_closed', chunks: 4, entities: 0, aliases: 0,
          relations: 0, dropped: 0, started_at: '2026-01-01T23:00:00+08:00', finished_at: '2026-01-02T06:00:00+08:00',
        }],
      })
    }
    if (path === '/api/management/web-search/') {
      if (method !== 'GET') return jsonResponse({ detail: 'Demo is read-only' }, 403)
      return jsonResponse({ enabled: false, configured: false, revision: 0, updated_at: null })
    }
    if (path.startsWith('/api/ingestion/') || path.startsWith('/api/upload')) {
      return jsonResponse({ results: [], limit: 50, offset: 0, has_next: false })
    }
    if (path.startsWith('/api/management/') || path.startsWith('/api/agent-skills/')) {
      return jsonResponse({ results: [], limit: 20, offset: 0, has_next: false })
    }

    return jsonResponse({ results: [], has_next: false })
  }

  class DemoEventSource extends EventTarget {
    url: string
    readyState = 1
    private timers: number[] = []
    private closed = false

    constructor(url: string | URL) {
      super()
      this.url = String(url)
      const parsed = new URL(this.url, window.location.origin)
      const runId = Number(parsed.searchParams.get('run_id') || '0')
      const run = state.runs.get(runId)
      if (!run) {
        this.timers.push(window.setTimeout(() => this.close(), 50))
        return
      }
      this.scheduleStream(run)
    }

    private emit(type: string, seq: number, payload: unknown) {
      if (this.closed) return
      this.dispatchEvent(new MessageEvent(type, {
        data: JSON.stringify(payload),
        lastEventId: String(seq),
      }))
    }

    private scheduleStream(run: { question: string; answer: string; citations: ReturnType<typeof makeDemoCitation>[]; status: string }) {
      let seq = 1
      let delay = 80
      const push = (type: string, payload: unknown, stepMs = 180) => {
        const currentSeq = seq++
        this.timers.push(window.setTimeout(() => this.emit(type, currentSeq, payload), delay))
        delay += stepMs
      }

      push('step', { step_id: 'intent', status: 'started', elapsed_ms: 0 }, 120)
      push('step', { step_id: 'intent', status: 'completed', elapsed_ms: 110, result: 'mixed' }, 100)
      push('step', { step_id: 'retrieval', status: 'started', elapsed_ms: 0 }, 120)
      push('activity', { action_id: 'demo-search', kind: 'tool', role: 'document', label: 'Milvus 混合召回与 BGE 精排', detail: '正在检索 Dense + BM25 候选', status: 'started' }, 260)
      push('activity', { action_id: 'demo-search', kind: 'tool', role: 'document', label: 'Milvus 混合召回与 BGE 精排', detail: '锁定 Top 16 证据片段', status: 'completed', elapsed_ms: 260 }, 100)
      push('step', { step_id: 'retrieval', status: 'completed', elapsed_ms: 280 }, 100)
      push('step', { step_id: 'evidence_validation', status: 'started', elapsed_ms: 0 }, 90)
      push('step', { step_id: 'evidence_validation', status: 'completed', elapsed_ms: 42 }, 80)
      push('step', { step_id: 'answer_generation', status: 'started', elapsed_ms: 0 }, 120)
      push('citation', { citations: run.citations }, 80)

      const chunkSize = 18
      for (let i = 0; i < run.answer.length; i += chunkSize) {
        push('answer', { text: run.answer.slice(i, i + chunkSize) }, 42)
      }

      push('step', { step_id: 'answer_generation', status: 'completed', elapsed_ms: 640 }, 60)
      push('complete', { answer: run.answer, citations: run.citations }, 40)
      this.timers.push(window.setTimeout(() => {
        run.status = 'completed'
        this.close()
      }, delay + 20))
    }

    close() {
      this.closed = true
      this.readyState = 2
      for (const timer of this.timers) window.clearTimeout(timer)
      this.timers = []
    }
  }

  window.EventSource = DemoEventSource as unknown as typeof EventSource

  return true
}
