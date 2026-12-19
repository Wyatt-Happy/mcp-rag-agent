export type ConversationScopeDefinition =
  | { version: 1; mode: 'all' }
  | { version: 1; mode: 'files'; document_ids: number[] }
  | { version: 1; mode: 'group'; group_id: number }

export type ConversationProject = {
  id: number
  name: string
  revision: number
  scope_definition: ConversationScopeDefinition
  scope_status: 'available' | 'unavailable'
  created_at: string
  updated_at: string
}

export type ConversationProjectPage = {
  results: ConversationProject[]
  next_before: number | null
}

export type ProjectConversationRow = {
  id: number
  title: string
  created_at: string
  last_activity_at: string
  latest_run: { id: number; status: string } | null
}

export type ProjectConversationPage = { results: ProjectConversationRow[]; next_cursor: string | null }

// Same accepted row scalars, timestamps and statuses as the existing recent index.
export function isProjectConversationPage(value: unknown): value is ProjectConversationPage {
  if (!value || typeof value !== 'object') return false
  const page = value as ProjectConversationPage
  const timestamp = (date: unknown) => typeof date === 'string'
    && /(?:Z|[+-]\d{2}:\d{2})$/.test(date) && Number.isFinite(Date.parse(date))
  return Array.isArray(page.results) && page.results.length <= 20
    && (page.next_cursor === null || typeof page.next_cursor === 'string' && page.next_cursor.length > 0 && page.next_cursor.length <= 256)
    && page.results.every(row => row && positive(row.id) && typeof row.title === 'string' && !!row.title.trim()
      && timestamp(row.created_at) && timestamp(row.last_activity_at)
      && (row.latest_run === null || row.latest_run && positive(row.latest_run.id)
        && ['queued', 'running', 'awaiting_input', 'completed', 'cancelled', 'failed'].includes(row.latest_run.status)))
}

export type QaFileCandidate = { document_id: number; name: string }

export type WorkspaceGroupCandidate = {
  id: number
  name: string
  revision: number
  is_system: boolean
  is_creator: boolean
  allowed_actions: ('invite' | 'request_leave' | 'manage_files')[]
  qa_available: boolean
  member_count: number
  file_count: number
}

type WorkspaceDirectoryPage<T> = {
  results: T[]
  limit: number
  offset: number
  has_next: boolean
}

export type QaFileCandidatePage = WorkspaceDirectoryPage<QaFileCandidate>
export type WorkspaceGroupCandidatePage = WorkspaceDirectoryPage<WorkspaceGroupCandidate>

export type ConversationScopeMetadata = {
  version: 'conversation-scope/v1'
  conversation_id: number
  conversation_revision: number
  project_id: number | null
  project_revision: number | null
  scope_definition: ConversationScopeDefinition
}

export type ConversationSelection = {
  version: 'conversation-selection/v1'
  conversation_revision: number | null
  project_id: number | null
  project_revision: number | null
  scope_definition: ConversationScopeDefinition
}

function exact(value: unknown, keys: string[]): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).length === keys.length
    && keys.every(key => Object.prototype.hasOwnProperty.call(value, key))
}

function positive(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

function isWorkspaceDirectoryPage(value: unknown): value is WorkspaceDirectoryPage<unknown> {
  return exact(value, ['results', 'limit', 'offset', 'has_next'])
    && positive(value.limit) && value.limit <= 100
    && typeof value.offset === 'number' && Number.isSafeInteger(value.offset)
    && value.offset >= 0 && value.offset <= 1000000
    && typeof value.has_next === 'boolean' && Array.isArray(value.results)
    && value.results.length <= value.limit && (!value.has_next || value.results.length === value.limit)
}

export function isQaFileCandidate(value: unknown): value is QaFileCandidate {
  return exact(value, ['document_id', 'name']) && positive(value.document_id)
    && typeof value.name === 'string' && value.name.trim().length > 0 && value.name.length <= 255
}

export function isWorkspaceGroupCandidate(value: unknown): value is WorkspaceGroupCandidate {
  return exact(value, ['id', 'name', 'revision', 'is_system', 'is_creator', 'allowed_actions', 'qa_available',
    'member_count', 'file_count'])
    && positive(value.id) && positive(value.revision)
    && Number.isSafeInteger(value.member_count) && Number(value.member_count) >= 0
    && Number.isSafeInteger(value.file_count) && Number(value.file_count) >= 0
    && typeof value.name === 'string' && value.name.trim().length > 0 && value.name.length <= 200
    && typeof value.is_system === 'boolean' && typeof value.is_creator === 'boolean'
    && typeof value.qa_available === 'boolean' && Array.isArray(value.allowed_actions)
    && value.allowed_actions.every(action => typeof action === 'string'
      && ['invite', 'request_leave', 'manage_files'].includes(action))
    && new Set(value.allowed_actions).size === value.allowed_actions.length
}

export function isQaFileCandidatePage(value: unknown): value is QaFileCandidatePage {
  return isWorkspaceDirectoryPage(value) && value.results.every(isQaFileCandidate)
    && value.results.every((row, index, rows) => index === 0 || row.document_id > rows[index - 1]!.document_id)
}

export function isWorkspaceGroupCandidatePage(value: unknown): value is WorkspaceGroupCandidatePage {
  return isWorkspaceDirectoryPage(value) && value.results.every(isWorkspaceGroupCandidate)
    && value.results.every((row, index, rows) => index === 0 || row.id > rows[index - 1]!.id)
}

export function isConversationScopeDefinition(value: unknown): value is ConversationScopeDefinition {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const scope = value as Record<string, unknown>
  if (scope.version !== 1) return false
  if (scope.mode === 'all') return exact(scope, ['version', 'mode'])
  if (scope.mode === 'group') return exact(scope, ['version', 'mode', 'group_id']) && positive(scope.group_id)
  if (scope.mode !== 'files' || !exact(scope, ['version', 'mode', 'document_ids'])
    || !Array.isArray(scope.document_ids) || scope.document_ids.length < 1 || scope.document_ids.length > 200) return false
  const ids = scope.document_ids
  return ids.every(positive) && new Set(ids).size === ids.length
}

export function isConversationProject(value: unknown): value is ConversationProject {
  return exact(value, ['id', 'name', 'revision', 'scope_definition', 'scope_status', 'created_at', 'updated_at'])
    && positive(value.id) && positive(value.revision)
    && typeof value.name === 'string' && value.name.trim().length > 0 && value.name.length <= 160
    && isConversationScopeDefinition(value.scope_definition)
    && (value.scope_status === 'available' || value.scope_status === 'unavailable')
    && typeof value.created_at === 'string' && Number.isFinite(Date.parse(value.created_at))
    && typeof value.updated_at === 'string' && Number.isFinite(Date.parse(value.updated_at))
}

export function isConversationProjectPage(value: unknown): value is ConversationProjectPage {
  if (!exact(value, ['results', 'next_before']) || !Array.isArray(value.results)
    || value.results.length > 20 || !value.results.every(isConversationProject)) return false
  const projects = value.results
  return new Set(projects.map(project => project.id)).size === projects.length
    && (value.next_before === null || (positive(value.next_before) && projects.length === 20
      && value.next_before === projects[projects.length - 1]?.id))
}

export function isConversationScopeMetadata(value: unknown, conversationId?: number): value is ConversationScopeMetadata {
  return exact(value, ['version', 'conversation_id', 'conversation_revision', 'project_id', 'project_revision', 'scope_definition'])
    && value.version === 'conversation-scope/v1' && positive(value.conversation_id)
    && (conversationId === undefined || value.conversation_id === conversationId)
    && positive(value.conversation_revision)
    && ((value.project_id === null && value.project_revision === null)
      || (positive(value.project_id) && positive(value.project_revision)))
    && isConversationScopeDefinition(value.scope_definition)
}
