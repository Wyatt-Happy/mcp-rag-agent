import type { PersonalGraph } from '../features/knowledgeGraph/workspaceGraph.ts'
import type { ConversationRunArtifactsPayload } from '../features/conversation/conversationArtifacts.ts'
import type { WorkspaceGroupCandidate } from '../features/conversation/projectScopes.ts'
import type { GroupFileRow, GroupMember } from '../features/documents/groupWorkspaceTypes.ts'

function hex64(seed: string): string {
  let h1 = 0xdeadbeef ^ seed.length
  let h2 = 0x41c6ce57 ^ seed.length
  for (let i = 0; i < seed.length; i++) {
    const ch = seed.charCodeAt(i)
    h1 = Math.imul(h1 ^ ch, 2654435761)
    h2 = Math.imul(h2 ^ ch, 1597334677)
  }
  const chunks: string[] = []
  for (let i = 0; i < 8; i++) {
    h1 = Math.imul(h1 ^ (h1 >>> 15), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909)
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909)
    chunks.push(((h1 ^ h2) >>> 0).toString(16).padStart(8, '0'))
  }
  return chunks.join('').slice(0, 64)
}

const KB_ID = 1
const NOW_ISO = '2026-12-19T14:20:00Z'

export const DEMO_USER = {
  id: 1,
  username: 'Demo',
  role: 'admin' as const,
  conversation_mode: 'auto' as const,
  must_change_password: false,
  mfa_enabled: false,
}

export const DEMO_MODELS = [
  { id: 101, revision: 1, label: 'Claude 3.7 Sonnet', model: 'claude-3-7-sonnet-202602' },
  { id: 102, revision: 1, label: 'GPT-4o', model: 'gpt-4o-2025-11' },
  { id: 103, revision: 1, label: 'Gemini 2.5 Pro', model: 'gemini-2.5-pro' },
  { id: 104, revision: 1, label: 'DeepSeek-R1', model: 'deepseek-r1-0528' },
]

export const DEMO_LIBRARIES = [
  { id: KB_ID, name: 'Personal Knowledge Hub' },
]

export type DemoDocument = {
  id: number
  version_id: number
  artifact_id: number
  generation: number
  name: string
  content_type: string
  size: number
  page_count: number
  sha256: string
  snapshot_sha256: string
  excluded: boolean
  removed: boolean
  personal_revision: number
  document_revision: number
  updated_at: string
  groups: { id: number; name: string }[]
  excerpt: string
  pages: { page: number; title: string; paragraphs: string[]; highlight?: string }[]
}

export const DEMO_DOCUMENTS: DemoDocument[] = [
  {
    id: 11,
    version_id: 1011,
    artifact_id: 2011,
    generation: 1,
    name: 'Hybrid-RAG-Architecture-Blueprint.pdf',
    content_type: 'application/pdf',
    size: 4_820_416,
    page_count: 3,
    sha256: hex64('doc-11-hybrid-rag'),
    snapshot_sha256: hex64('snap-11-hybrid-rag'),
    excluded: false,
    removed: false,
    personal_revision: 1,
    document_revision: 1,
    updated_at: '2026-12-18T11:30:00Z',
    groups: [{ id: 1, name: 'Core RAG Architecture' }],
    excerpt: 'Milvus 召回 768 维 Dense 向量与 BM25 稀疏候选后，服务端按 RRF（k=60）跨通道融合，授权复核后截取 Top 140 条送入 bge-reranker-v2-m3，最终返回 16 条高置信证据。',
    pages: [
      {
        page: 1,
        title: '1. Hybrid Retrieval & RRF Fusion Pipeline',
        paragraphs: [
          'Modern agentic retrieval cannot rely solely on single-channel cosine similarity. Technical queries often contain exact symbols, model IDs, and clause identifiers alongside semantic intent.',
          'Our production pipeline runs Dense vector search (768-dim EmbeddingGemma BF16) in parallel with BM25 lexical recall inside Milvus, then fuses both lists using Reciprocal Rank Fusion (RRF, k = 60).',
          'After strict per-request authorization verification, up to 140 candidates are forwarded to bge-reranker-v2-m3 in batches of 64. The top 16 verified passages enter the synthesis prompt.',
        ],
        highlight: 'RRF (k = 60) -> Auth Filter -> bge-reranker-v2-m3 (Top 140 -> Top 16)',
      },
      {
        page: 2,
        title: '2. Evidence Binding & Deterministic Citation',
        paragraphs: [
          'Every retrieved chunk carries an immutable preview binding composed of artifact_id, generation, source_sha256, and knowledge_base_id.',
          'When a user clicks an inline marker such as [1], the viewer fetches the exact PDF raster page and validates the X-MCP-Preview-Snapshot header before rendering.',
          'Stale or revoked bindings fail closed with HTTP 409, preventing hallucinated locations or cross-version drift.',
        ],
        highlight: 'Immutable preview_binding guarantees byte-accurate citation replay',
      },
      {
        page: 3,
        title: '3. Latency Budget & Reranking Telemetry',
        paragraphs: [
          'Typical end-to-end retrieval completes in 420 ms on warm GPU nodes: 85 ms embedding, 60 ms dual Milvus recall, 240 ms BGE cross-encoder reranking, and 35 ms ACL filtering.',
          'When a question is classified as direct chat or no valid candidates exist, the orchestrator bypasses reranking gracefully and records the exact decision inside the run timeline.',
        ],
      },
    ],
  },
  {
    id: 12,
    version_id: 1012,
    artifact_id: 2012,
    generation: 1,
    name: 'MCP-Protocol-Tool-Security-Spec.pdf',
    content_type: 'application/pdf',
    size: 2_318_912,
    page_count: 2,
    sha256: hex64('doc-12-mcp-spec'),
    snapshot_sha256: hex64('snap-12-mcp-spec'),
    excluded: false,
    removed: false,
    personal_revision: 1,
    document_revision: 1,
    updated_at: '2026-12-17T16:45:00Z',
    groups: [{ id: 2, name: 'MCP Tooling & Skills' }],
    excerpt: '所有 MCP 工具调用均通过严格白名单与 scoped token 校验，规划器仅接收本轮授权工具列表；未启用的能力（如联网搜索）不会暴露给模型，也不会发起外呼。',
    pages: [
      {
        page: 1,
        title: '1. Capability-Scoped MCP Dispatch',
        paragraphs: [
          'Model Context Protocol (MCP) enables agents to connect external APIs, local databases, and structured skill scripts through a uniform JSON-RPC schema.',
          'In MCP RAG Agent, the LangGraph planner never receives a global tool registry. Each run computes an intersection of user permissions, active project group scope, and enabled skill toggles.',
          'Tool receipts are streamed in real time as structured activity events, displaying elapsed time, sanitized summaries, and degraded fallback status when upstream services are unreachable.',
        ],
        highlight: 'Least-privilege exposure: disabled capabilities stay invisible to the planner',
      },
      {
        page: 2,
        title: '2. Clarification Loops & Resumable Execution',
        paragraphs: [
          'When required parameters are missing, the orchestrator pauses the affected subtask into awaiting_input without losing independent completed subtasks.',
          'User replies trigger a revision-checked clarification receipt and resume execution smoothly over the same Server-Sent Events (SSE) stream.',
        ],
      },
    ],
  },
  {
    id: 13,
    version_id: 1013,
    artifact_id: 2013,
    generation: 1,
    name: 'Knowledge-Sphere-3D-Rendering-Guide.pdf',
    content_type: 'application/pdf',
    size: 3_194_880,
    page_count: 2,
    sha256: hex64('doc-13-sphere'),
    snapshot_sha256: hex64('snap-13-sphere'),
    excluded: false,
    removed: false,
    personal_revision: 1,
    document_revision: 1,
    updated_at: '2026-12-19T09:15:00Z',
    groups: [{ id: 1, name: 'Core RAG Architecture' }],
    excerpt: '3D 知识球体采用 Fibonacci 球面均匀播种与四元数无万向节死锁旋转，叠加玻璃星轨环、晶核星点与光纤贝塞尔弧线，支持 12 色调色盘实时联动。',
    pages: [
      {
        page: 1,
        title: '1. Quaternion Sphere Topology & Fiber Arcs',
        paragraphs: [
          'Flat 2D force-directed graphs frequently tangle once entity counts exceed twenty nodes. Mapping entities onto a unit 3D sphere using Fibonacci distribution maintains constant angular separation.',
          'Interactive dragging updates rotation through normalized quaternions, eliminating gimbal lock and allowing silky inertial momentum.',
          'Cross-cluster relations are rendered as elevated great-circle fiber arcs with depth-attenuated opacity and luminous traveling pulses.',
        ],
        highlight: 'Fibonacci seeding + Quaternion rotation = tangle-free 3D navigation',
      },
      {
        page: 2,
        title: '2. Theme Synchronization & Reduced Motion',
        paragraphs: [
          'All specular glass rings, core glows, and node accents read live CSS design tokens from the 12-palette theme engine.',
          'When prefers-reduced-motion is active, auto-rotation and pulse animations pause cleanly while preserving full click-to-focus inspection.',
        ],
      },
    ],
  },
  {
    id: 14,
    version_id: 1014,
    artifact_id: 2014,
    generation: 1,
    name: 'RAG-Evaluation-Benchmark-2026.xlsx',
    content_type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    size: 864_256,
    page_count: 1,
    sha256: hex64('doc-14-eval'),
    snapshot_sha256: hex64('snap-14-eval'),
    excluded: false,
    removed: false,
    personal_revision: 1,
    document_revision: 1,
    updated_at: '2026-12-16T20:10:00Z',
    groups: [{ id: 3, name: 'Evaluation & Benchmarks' }],
    excerpt: '在 480 条多跳文档问答基准集上，启用 Hybrid RRF + BGE Reranker 后 Recall@10 从 71.4% 提升至 92.8%，引用定位准确率达 96.3%。',
    pages: [{ page: 1, title: 'Evaluation Summary', paragraphs: ['Recall@10: 92.8% (+21.4 pts vs dense-only)', 'Citation Precision: 96.3%'] }],
  },
  {
    id: 15,
    version_id: 1015,
    artifact_id: 2015,
    generation: 1,
    name: 'LangGraph-Multi-Agent-Patterns.md',
    content_type: 'text/markdown',
    size: 148_920,
    page_count: 1,
    sha256: hex64('doc-15-langgraph'),
    snapshot_sha256: hex64('snap-15-langgraph'),
    excluded: false,
    removed: false,
    personal_revision: 1,
    document_revision: 1,
    updated_at: '2026-12-15T18:00:00Z',
    groups: [{ id: 2, name: 'MCP Tooling & Skills' }],
    excerpt: '使用有向状态图编排 Intent Router、Document Retriever、MCP Tool Executor 与 Evidence Verifier，确保每轮回答可中断、可重放、可审计。',
    pages: [{ page: 1, title: 'LangGraph Patterns', paragraphs: ['Stateful graph execution with checkpoint recovery and structured SSE activity events.'] }],
  },
  {
    id: 16,
    version_id: 1016,
    artifact_id: 2016,
    generation: 1,
    name: 'Document-Parsing-Chunking-Notes.docx',
    content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    size: 1_245_184,
    page_count: 1,
    sha256: hex64('doc-16-chunking'),
    snapshot_sha256: hex64('snap-16-chunking'),
    excluded: false,
    removed: false,
    personal_revision: 1,
    document_revision: 1,
    updated_at: '2026-12-14T10:25:00Z',
    groups: [{ id: 1, name: 'Core RAG Architecture' }],
    excerpt: '版面感知切块保留标题层级、跨页表格语义与公式 LaTeX 表达，并对重复嵌图做 SHA-256 去重以节省 19% 以上 OCR 算力。',
    pages: [{ page: 1, title: 'Layout-Aware Chunking', paragraphs: ['Deduplicated OCR batches overlap with CPU chunking and GPU vector precomputation.'] }],
  },
]

function makeEvidence(doc: DemoDocument, page: number, chunkIndex: number) {
  return {
    version_id: doc.version_id,
    document_id: doc.id,
    locator: {
      page,
      chunk_id: `evidence:${chunkIndex}`,
      bbox: [0.08, 0.28, 0.92, 0.44],
      preview_binding: {
        artifact_id: doc.artifact_id,
        generation: doc.generation,
        source_sha256: doc.sha256,
        knowledge_base_id: KB_ID,
      },
    },
  }
}

const NODE_SPECS: Array<{ id: number; type: PersonalGraph['nodes'][number]['type']; name: string; alias: string; docIdx: number; page: number }> = [
  { id: 1, type: 'project', name: 'MCP RAG Agent', alias: 'Agent Workspace', docIdx: 0, page: 1 },
  { id: 2, type: 'pipeline', name: 'LangGraph Orchestrator', alias: 'Task Planner', docIdx: 4, page: 1 },
  { id: 3, type: 'pipeline', name: 'Hybrid RRF Pipeline', alias: 'Dual-Channel Recall', docIdx: 0, page: 1 },
  { id: 4, type: 'pipeline', name: 'Ingestion & OCR Pipeline', alias: 'Layout Parser', docIdx: 5, page: 1 },
  { id: 5, type: 'pipeline', name: 'SSE Event Stream', alias: 'Live Telemetry', docIdx: 1, page: 2 },
  { id: 6, type: 'station', name: 'MCP Tool Gateway', alias: 'JSON-RPC Router', docIdx: 1, page: 1 },
  { id: 7, type: 'station', name: 'Milvus Vector Store', alias: 'Dense + BM25 Index', docIdx: 0, page: 1 },
  { id: 8, type: 'station', name: 'Knowledge Sphere 3D', alias: 'Fibonacci Graph UI', docIdx: 2, page: 1 },
  { id: 9, type: 'station', name: 'Citation Previewer', alias: 'Raster Locator', docIdx: 0, page: 2 },
  { id: 10, type: 'station', name: 'Auth & Scope Guard', alias: 'ACL Filter', docIdx: 1, page: 1 },
  { id: 11, type: 'equipment', name: 'bge-reranker-v2-m3', alias: 'Cross Encoder', docIdx: 0, page: 1 },
  { id: 12, type: 'equipment', name: 'EmbeddingGemma BF16', alias: '768-dim Embedder', docIdx: 0, page: 1 },
  { id: 13, type: 'equipment', name: 'Semantic Chunker', alias: 'Structure Splitter', docIdx: 5, page: 1 },
  { id: 14, type: 'equipment', name: 'MinerU Parser', alias: 'PDF Layout Engine', docIdx: 5, page: 1 },
  { id: 15, type: 'equipment', name: 'Evidence Verifier', alias: 'Snapshot Checker', docIdx: 0, page: 2 },
  { id: 16, type: 'equipment', name: 'Apple Glacier UI', alias: 'Liquid Glass Theme', docIdx: 2, page: 2 },
  { id: 17, type: 'term', name: 'Reciprocal Rank Fusion', alias: 'RRF k=60', docIdx: 0, page: 1 },
  { id: 18, type: 'term', name: 'Quaternion Rotation', alias: 'Gimbal-Free Orbit', docIdx: 2, page: 1 },
  { id: 19, type: 'term', name: 'Preview Binding', alias: 'Immutable Hash Pin', docIdx: 0, page: 2 },
  { id: 20, type: 'term', name: 'Recall@10 (92.8%)', alias: 'Eval Benchmark', docIdx: 3, page: 1 },
  { id: 21, type: 'standard', name: 'MCP Protocol Spec', alias: 'Tool Schema Standard', docIdx: 1, page: 1 },
  { id: 22, type: 'standard', name: 'OpenAI-Compat API', alias: 'Model Gateway Spec', docIdx: 1, page: 1 },
  { id: 23, type: 'clause', name: 'Least-Privilege Tools', alias: 'Scoped Exposure', docIdx: 1, page: 1 },
  { id: 24, type: 'clause', name: 'Fail-Closed Citations', alias: 'HTTP 409 Drift Guard', docIdx: 0, page: 2 },
]

const EDGE_SPECS: Array<[number, PersonalGraph['edges'][number]['predicate'], number, number, number]> = [
  [1, 'belongs_to', 2, 0, 1], [1, 'belongs_to', 3, 0, 1], [1, 'belongs_to', 4, 5, 1],
  [1, 'connects', 6, 1, 1], [1, 'connects', 8, 2, 1], [1, 'describes', 16, 2, 2],
  [2, 'connects', 3, 0, 1], [2, 'connects', 6, 1, 1], [2, 'connects', 5, 1, 2],
  [2, 'applies_to', 10, 1, 1], [2, 'connects', 15, 0, 2],
  [3, 'connects', 7, 0, 1], [3, 'connects', 11, 0, 1], [3, 'connects', 12, 0, 1],
  [3, 'applies_to', 17, 0, 1], [3, 'describes', 20, 3, 1],
  [4, 'connects', 14, 5, 1], [4, 'connects', 13, 5, 1], [4, 'connects', 12, 0, 1],
  [4, 'connects', 7, 0, 1],
  [6, 'references', 21, 1, 1], [6, 'applies_to', 23, 1, 1], [6, 'connects', 10, 1, 1],
  [6, 'connects', 22, 1, 1],
  [7, 'connects', 11, 0, 1], [7, 'applies_to', 17, 0, 1],
  [8, 'applies_to', 18, 2, 1], [8, 'connects', 9, 0, 2], [8, 'connects', 16, 2, 2],
  [9, 'references', 19, 0, 2], [9, 'applies_to', 24, 0, 2], [9, 'connects', 15, 0, 2],
  [10, 'references', 23, 1, 1], [15, 'references', 19, 0, 2], [15, 'applies_to', 24, 0, 2],
  [11, 'describes', 20, 3, 1],
]

export const DEMO_GRAPH: PersonalGraph = {
  nodes: NODE_SPECS.map((spec, index) => ({
    id: spec.id,
    type: spec.type,
    name: spec.name,
    aliases: [{
      id: 500 + index + 1,
      name: spec.alias,
      evidence: makeEvidence(DEMO_DOCUMENTS[spec.docIdx]!, spec.page, 100 + index + 1),
    }],
  })),
  edges: EDGE_SPECS.map(([subjectId, predicate, objectId, docIdx, page], index) => ({
    id: 900 + index + 1,
    subject_id: subjectId,
    predicate,
    object_id: objectId,
    evidence: makeEvidence(DEMO_DOCUMENTS[docIdx]!, page, 200 + index + 1),
  })),
  truncated: false,
  fingerprint: hex64('mcp-rag-agent-demo-graph-v1'),
}

export const DEMO_GROUPS: WorkspaceGroupCandidate[] = [
  {
    id: 1,
    name: 'Core RAG Architecture',
    revision: 2,
    is_system: false,
    is_creator: true,
    allowed_actions: ['invite', 'manage_files'],
    qa_available: true,
    member_count: 4,
    file_count: 3,
  },
  {
    id: 2,
    name: 'MCP Tooling & Skills',
    revision: 1,
    is_system: false,
    is_creator: true,
    allowed_actions: ['invite', 'manage_files'],
    qa_available: true,
    member_count: 3,
    file_count: 2,
  },
  {
    id: 3,
    name: 'Evaluation & Benchmarks',
    revision: 1,
    is_system: false,
    is_creator: false,
    allowed_actions: ['request_leave'],
    qa_available: true,
    member_count: 3,
    file_count: 1,
  },
]

export const DEMO_GROUP_MEMBERS: Record<number, GroupMember[]> = {
  1: [
    { user_id: 1, display_name: DEMO_USER.username, is_creator: true, allowed_actions: [] },
    { user_id: 2, display_name: 'Linus', is_creator: false, allowed_actions: ['remove_member'] },
    { user_id: 3, display_name: 'Maya', is_creator: false, allowed_actions: ['remove_member'] },
    { user_id: 4, display_name: 'Alex', is_creator: false, allowed_actions: ['remove_member'] },
  ],
  2: [
    { user_id: 1, display_name: DEMO_USER.username, is_creator: true, allowed_actions: [] },
    { user_id: 2, display_name: 'Linus', is_creator: false, allowed_actions: ['remove_member'] },
    { user_id: 5, display_name: 'Elena', is_creator: false, allowed_actions: ['remove_member'] },
  ],
  3: [
    { user_id: 6, display_name: 'Claire', is_creator: true, allowed_actions: [] },
    { user_id: 1, display_name: DEMO_USER.username, is_creator: false, allowed_actions: [] },
    { user_id: 3, display_name: 'Maya', is_creator: false, allowed_actions: [] },
  ],
}

export function buildDemoGroupFiles(groupId: number): GroupFileRow[] {
  const groupName = DEMO_GROUPS.find(g => g.id === groupId)?.name || ''
  return DEMO_DOCUMENTS
    .filter(doc => doc.groups.some(g => g.name === groupName))
    .map(doc => ({
      id: doc.id + groupId * 100,
      document_id: doc.id,
      version_id: doc.version_id,
      name: doc.name,
      status: 'searchable',
      hidden: false,
      admin_disabled: false,
      revision: 1,
      administrative_control_revision: 0,
      allowed_actions: [],
      shared_by: DEMO_USER.username,
      shared_at: doc.updated_at,
      excluded: doc.excluded,
      removed: doc.removed,
      personal_revision: doc.personal_revision,
    }))
}

export function makeDemoCitation(num: number, doc: DemoDocument, page: number) {
  return {
    number: num,
    document_id: doc.id,
    document_name: doc.name,
    version_id: doc.version_id,
    knowledge_base_id: KB_ID,
    source_chunk_id: `evidence:${num}`,
    source_available: true,
    excerpt: doc.excerpt,
    locator: {
      page,
      bbox: [0.08, 0.28, 0.92, 0.44],
      preview_binding: {
        artifact_id: doc.artifact_id,
        generation: doc.generation,
        source_sha256: doc.sha256,
        knowledge_base_id: KB_ID,
      },
    },
  }
}

export type DemoConversationTurn = {
  id: number
  status: 'completed'
  answer_visible: true
  question: string
  answer: string
  citations: ReturnType<typeof makeDemoCitation>[]
  artifacts: ConversationRunArtifactsPayload
}

export type DemoConversation = {
  id: number
  title: string
  created_at: string
  last_activity_at: string
  group?: { id: number; name: string }
  turns: DemoConversationTurn[]
}

const DEMO_ANSWER_1 = `MCP RAG Agent 采用 **双通道 Hybrid RAG** 与 **受权 MCP 工具编排** 协同架构，兼顾检索召回率与证据级可溯源性 [1][2]。

### 1. 检索与精排流水线

| 阶段 | 核心组件 | 典型耗时 |
| :--- | :--- | ---: |
| **双路召回** | Milvus Dense (768d) + BM25 | 60 ms |
| **跨路融合** | RRF (k = 60) | 10 ms |
| **精排截断** | bge-reranker-v2-m3 (Top 16) | 240 ms |
| **证据校验** | Immutable Preview Binding | 35 ms |

### 2. MCP 安全调度机制

1. **最小权限暴露**：LangGraph 规划器仅接收当前授权工具清单 [2]。
2. **结构化实时遥测**：SSE 流式推送执行步骤、耗时与降级说明 [2]。
3. **证据级回放**：点击 [1] 或 [2] 可直达原文页与高亮区域 [1]。

在 480 条多跳基准评测中，Recall@10 达 **92.8%**，引用定位准确率 **96.3%** [1]。`

const DEMO_ARTIFACTS_1: ConversationRunArtifactsPayload = {
  steps: [
    { step_id: 'intent', status: 'completed', elapsed_ms: 145, result: 'mixed' },
    { step_id: 'scope_resolution', status: 'completed', elapsed_ms: 38 },
    { step_id: 'retrieval', status: 'completed', elapsed_ms: 342 },
    { step_id: 'evidence_validation', status: 'completed', elapsed_ms: 46 },
    {
      step_id: 'answer_generation',
      status: 'completed',
      elapsed_ms: 820,
      reasoning: '1. 用户希望了解 Hybrid RAG 与 MCP 工具调用的安全协同架构。\n2. 检索到 Hybrid-RAG-Architecture-Blueprint.pdf 与 MCP-Protocol-Tool-Security-Spec.pdf 的关键段落。\n3. 结合基准指标整理为对比表格与分点说明，并保留可点击的证据绑定编号 [1][2]。',
      reasoning_status: 'done',
      reasoning_elapsed_ms: 210,
    },
  ],
  comparison: null,
  reasoning_deferred: false,
  activities: [
    {
      action_id: 'plan-1',
      kind: 'dispatch',
      role: 'orchestrator',
      roles: ['orchestrator', 'document', 'mcp'],
      label: '规划多步骤检索与协议核验任务',
      detail: '并行检索 Hybrid RAG 架构蓝图与 MCP 安全规范',
      status: 'completed',
      elapsed_ms: 145,
    },
    {
      action_id: 'doc-1',
      parent_action_id: 'plan-1',
      kind: 'tool',
      role: 'document',
      label: 'Milvus 混合召回与 BGE 重排',
      detail: 'Dense + BM25 融合 140 条候选，精排锁定 Top 16',
      status: 'completed',
      elapsed_ms: 342,
      tool_name: 'hybrid_rag_search',
      output_summary: '命中 2 份高置信度 PDF 蓝图文档（score ≥ 0.89）',
    },
    {
      action_id: 'mcp-1',
      parent_action_id: 'plan-1',
      kind: 'mcp',
      role: 'mcp',
      label: '核对 MCP 工具权限与基准回执',
      detail: '通过 JSON-RPC 读取受权能力清单与评测摘要',
      status: 'completed',
      elapsed_ms: 118,
      tool_name: 'mcp://registry/capabilities',
      output_summary: '已确认最小权限白名单与 Recall@10 指标',
    },
    {
      action_id: 'verify-1',
      kind: 'verify',
      role: 'verify',
      label: '证据快照与引用哈希核验',
      detail: '全部 2 处引用均通过 preview_binding 一致性检查',
      status: 'completed',
      elapsed_ms: 46,
    },
  ],
}

export const INITIAL_DEMO_CONVERSATIONS: DemoConversation[] = [
  {
    id: 501,
    title: 'Hybrid RAG 与 MCP 工具编排架构解析',
    created_at: '2026-12-19T13:40:00Z',
    last_activity_at: NOW_ISO,
    group: { id: 1, name: 'Core RAG Architecture' },
    turns: [
      {
        id: 7001,
        status: 'completed',
        answer_visible: true,
        question: '请梳理本工作台中 Hybrid RAG 检索精排与 MCP 安全工具调用是如何协同工作的，并给出关键性能数据？',
        answer: DEMO_ANSWER_1,
        citations: [
          makeDemoCitation(1, DEMO_DOCUMENTS[0]!, 1),
          makeDemoCitation(2, DEMO_DOCUMENTS[1]!, 1),
        ],
        artifacts: DEMO_ARTIFACTS_1,
      },
    ],
  },
  {
    id: 502,
    title: '3D 知识球体四元数旋转与星轨视觉设计',
    created_at: '2026-12-19T10:15:00Z',
    last_activity_at: '2026-12-19T10:22:00Z',
    turns: [
      {
        id: 7002,
        status: 'completed',
        answer_visible: true,
        question: '为什么知识图谱选择 3D Fibonacci 球体而不是传统 2D 力导向图？',
        answer: `当实体与关系超过 20 个时，传统 2D 力导向图极易出现节点挤压和交叉连线。**3D 动态知识球体**通过以下设计解决可读性与沉浸感问题 [1]：\n\n- **Fibonacci 球面均匀播种**：确保节点在单位球面上拥有均衡角间距，避免局部拥挤 [1]。\n- **四元数旋转**：鼠标拖拽直接更新归一化四元数，彻底消除欧拉角万向节死锁，支持流畅惯性旋转 [1]。\n- **光纤弧线与星轨环**：跨簇关系沿抬高大圆弧线绘制，实时联动全站 12 色调色盘 Token。\n\n点击左侧导航栏的 **「知识图谱」** 并切换至深色模式，即可直接拖拽旋转并点击任意节点查看溯源详情。`,
        citations: [makeDemoCitation(1, DEMO_DOCUMENTS[2]!, 1)],
        artifacts: {
          steps: [
            { step_id: 'intent', status: 'completed', elapsed_ms: 92, result: 'retrieve' },
            { step_id: 'retrieval', status: 'completed', elapsed_ms: 195 },
            { step_id: 'answer_generation', status: 'completed', elapsed_ms: 410 },
          ],
          comparison: null,
          reasoning_deferred: false,
          activities: [
            { action_id: 'doc-s1', kind: 'tool', role: 'document', label: '检索 Knowledge-Sphere-3D-Rendering-Guide.pdf', status: 'completed', elapsed_ms: 195 },
          ],
        },
      },
    ],
  },
  {
    id: 503,
    title: '多跳 RAG 基准评测对比（Recall@10）',
    created_at: '2026-12-18T15:00:00Z',
    last_activity_at: '2026-12-18T15:08:00Z',
    group: { id: 3, name: 'Evaluation & Benchmarks' },
    turns: [
      {
        id: 7003,
        status: 'completed',
        answer_visible: true,
        question: '对比仅用向量召回和引入 RRF + BGE Reranker 后的核心指标变化？',
        answer: `根据 RAG-Evaluation-Benchmark-2026.xlsx 的 480 条多跳问答评测记录 [1]：\n\n| 配置方案 | Recall@10 | 引用准确率 |\n| :--- | ---: | ---: |\n| 仅 Dense 向量召回 | 71.4% | 84.1% |\n| **Hybrid RRF + BGE Reranker** | **92.8%** | **96.3%** |\n\n引入 BM25 词法通道与跨编码器重排后，Recall@10 提升了 **21.4 个百分点** [1][2]。`,
        citations: [
          makeDemoCitation(1, DEMO_DOCUMENTS[3]!, 1),
          makeDemoCitation(2, DEMO_DOCUMENTS[0]!, 1),
        ],
        artifacts: {
          steps: [
            { step_id: 'intent', status: 'completed', elapsed_ms: 88, result: 'retrieve' },
            { step_id: 'retrieval', status: 'completed', elapsed_ms: 224 },
            { step_id: 'answer_generation', status: 'completed', elapsed_ms: 380 },
          ],
          comparison: null,
          reasoning_deferred: false,
          activities: [
            { action_id: 'doc-e1', kind: 'tool', role: 'document', label: '核对评测基准工作表', status: 'completed', elapsed_ms: 224 },
          ],
        },
      },
    ],
  },
]

export const DEMO_NOTIFICATIONS = [
  {
    id: 1,
    category: 'system',
    title: '欢迎体验 MCP RAG Agent 演示工作台',
    body: '当前为纯前端 Live Demo 模式：可自由切换 12 色调色盘、探索 3D 动态知识球体、点击引用查看模拟原文页图，或发起流式问答。',
    created_at: NOW_ISO,
    read_at: null,
    target_section: null,
  },
]

export function buildDemoPdfPreviewPayload(doc: DemoDocument, pageNumber: number, bbox?: number[]) {
  const safePage = Math.max(1, Math.min(doc.page_count, pageNumber))
  const validBbox = Array.isArray(bbox) && bbox.length === 4 ? bbox : [0.08, 0.28, 0.92, 0.44]
  return {
    id: doc.version_id,
    knowledge_base_id: KB_ID,
    source_sha256: doc.sha256,
    name: doc.name,
    version: 1,
    content_type: 'application/pdf',
    preview_available: true,
    artifact: {
      id: doc.artifact_id,
      generation: doc.generation,
      parser_version: 'mineru-demo-v2',
    },
    snapshot_sha256: doc.snapshot_sha256,
    image_regions_version: 'pdf-embedded-image-regions/v2',
    coordinate_space: 'rotated_cropbox/v1',
    render_version: 'pypdfium2-visible-cropbox-v1',
    page_count: doc.page_count,
    pages: doc.pages.map(p => ({ page: p.page, page_label: String(p.page), image_regions: [] })),
    focus: { page: safePage, bbox: validBbox },
  }
}

// 1x1 transparent PNG fallback for headless Node environments without HTMLCanvasElement.
const FALLBACK_PNG_BYTES = Uint8Array.from(
  atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII='),
  c => c.charCodeAt(0),
)

export async function renderDemoPdfPagePng(doc: DemoDocument, pageNumber: number): Promise<Blob> {
  if (typeof document === 'undefined' || typeof HTMLCanvasElement === 'undefined') {
    return new Blob([FALLBACK_PNG_BYTES], { type: 'image/png' })
  }
  const page = doc.pages.find(p => p.page === pageNumber) || doc.pages[0]!
  const canvas = document.createElement('canvas')
  canvas.width = 960
  canvas.height = 1280
  const ctx = canvas.getContext('2d')
  if (!ctx) return new Blob([FALLBACK_PNG_BYTES], { type: 'image/png' })

  // Crisp Apple editorial PDF sheet
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(0, 0, canvas.width, canvas.height)

  // Subtle top accent bar
  const grad = ctx.createLinearGradient(0, 0, canvas.width, 0)
  grad.addColorStop(0, '#0071e3')
  grad.addColorStop(0.55, '#38bdf8')
  grad.addColorStop(1, '#6366f1')
  ctx.fillStyle = grad
  ctx.fillRect(0, 0, canvas.width, 8)

  // Header metadata
  ctx.fillStyle = '#64748b'
  ctx.font = '600 18px -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif'
  ctx.fillText('MCP RAG AGENT · TECHNICAL SPECIFICATION', 76, 86)
  ctx.fillText(`PAGE ${page.page} / ${doc.page_count}`, 770, 86)

  ctx.strokeStyle = '#e2e8f0'
  ctx.lineWidth = 1.5
  ctx.beginPath()
  ctx.moveTo(76, 112)
  ctx.lineTo(884, 112)
  ctx.stroke()

  // Document name & page heading
  ctx.fillStyle = '#0f172a'
  ctx.font = '700 32px -apple-system, BlinkMacSystemFont, "SF Pro Display", "PingFang SC", sans-serif'
  ctx.fillText(doc.name.replace(/\.pdf$/i, '').replace(/-/g, ' '), 76, 174)

  ctx.fillStyle = '#0071e3'
  ctx.font = '600 24px -apple-system, BlinkMacSystemFont, "SF Pro Display", "PingFang SC", sans-serif'
  ctx.fillText(page.title, 76, 224)

  // Highlight band aligned with bbox [0.08, 0.28, 0.92, 0.44]
  if (page.highlight) {
    ctx.fillStyle = 'rgba(0, 113, 227, 0.08)'
    ctx.strokeStyle = 'rgba(0, 113, 227, 0.35)'
    ctx.lineWidth = 2
    ctx.fillRect(76, 358, 808, 200)
    ctx.strokeRect(76, 358, 808, 200)

    ctx.fillStyle = '#0369a1'
    ctx.font = '600 16px ui-monospace, SFMono-Regular, Menlo, monospace'
    ctx.fillText('CITED EVIDENCE SPAN', 102, 398)
    ctx.fillStyle = '#0f172a'
    ctx.font = '600 22px -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif'
    ctx.fillText(page.highlight, 102, 444, 733)
    ctx.fillStyle = '#475569'
    ctx.font = '400 18px ui-monospace, SFMono-Regular, Menlo, monospace'
    ctx.fillText(`artifact=${doc.artifact_id}  gen=${doc.generation}  sha=${doc.sha256.slice(0, 16)}…`, 102, 496)
  }

  // Body paragraphs with simple word wrap
  let y = page.highlight ? 630 : 300
  ctx.fillStyle = '#334155'
  ctx.font = '400 22px -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif'
  for (const para of page.paragraphs) {
    const words = para.split(' ')
    let line = ''
    for (const word of words) {
      const test = line ? `${line} ${word}` : word
      if (ctx.measureText(test).width > 808) {
        ctx.fillText(line, 76, y)
        y += 36
        line = word
      } else {
        line = test
      }
    }
    if (line) {
      ctx.fillText(line, 76, y)
      y += 36
    }
    y += 28
  }

  // Subtle decorative architecture diagram box
  ctx.fillStyle = '#f8fafc'
  ctx.strokeStyle = '#cbd5e1'
  ctx.lineWidth = 1.5
  ctx.fillRect(76, 980, 808, 150)
  ctx.strokeRect(76, 980, 808, 150)
  const boxes = ['Query', 'Milvus + BM25', 'RRF Fusion', 'BGE Rerank', 'Verified Answer']
  boxes.forEach((label, idx) => {
    const bx = 98 + idx * 154
    ctx.fillStyle = idx === 3 ? '#0071e3' : '#ffffff'
    ctx.strokeStyle = idx === 3 ? '#0071e3' : '#94a3b8'
    ctx.fillRect(bx, 1028, 134, 54)
    ctx.strokeRect(bx, 1028, 134, 54)
    ctx.fillStyle = idx === 3 ? '#ffffff' : '#0f172a'
    ctx.font = '600 13px -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif'
    ctx.textAlign = 'center'
    ctx.fillText(label, bx + 67, 1060)
    ctx.textAlign = 'left'
    if (idx < boxes.length - 1) {
      ctx.strokeStyle = '#64748b'
      ctx.beginPath()
      ctx.moveTo(bx + 134, 1055)
      ctx.lineTo(bx + 154, 1055)
      ctx.stroke()
    }
  })

  // Footer
  ctx.fillStyle = '#94a3b8'
  ctx.font = '400 15px -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif'
  ctx.fillText('Live Demo Preview · Synthetic Technical Document (No Backend Required)', 76, 1218)

  return new Promise<Blob>(resolve => {
    canvas.toBlob(blob => resolve(blob || new Blob([FALLBACK_PNG_BYTES], { type: 'image/png' })), 'image/png')
  })
}
