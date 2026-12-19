export type WorkspaceRouteTarget =
  | { kind: 'chat'; conversationId: number | null }
  | { kind: 'section'; section: 'files' | 'graph' | 'groups' | 'notifications' | 'settings' }
  | { kind: 'manage'; page: string }

const validManagementPages = new Set([
  'logs', 'assignments', 'models', 'users', 'groups',
  'backups', 'business-skills', 'graph', 'pressure', 'originals', 'web-search',
])

export function parseWorkspaceRoute(pathname: string): WorkspaceRouteTarget | null {
  const normalized = pathname.replace(/\/+$/, '') || '/'
  if (normalized === '/' || normalized === '/startup') return { kind: 'chat', conversationId: null }
  if (normalized === '/chat') return { kind: 'chat', conversationId: null }
  const chatMatch = /^\/chat\/([1-9]\d*)$/.exec(normalized)
  if (chatMatch) {
    const id = Number(chatMatch[1])
    if (Number.isSafeInteger(id) && id > 0) return { kind: 'chat', conversationId: id }
  }
  if (normalized === '/files') return { kind: 'section', section: 'files' }
  if (normalized === '/graph') return { kind: 'section', section: 'graph' }
  if (normalized === '/groups') return { kind: 'section', section: 'groups' }
  if (normalized === '/notifications') return { kind: 'section', section: 'notifications' }
  if (normalized === '/settings') return { kind: 'section', section: 'settings' }
  if (normalized === '/manage') return { kind: 'manage', page: '' }
  const manageMatch = /^\/manage\/([a-z-]+)$/.exec(normalized)
  if (manageMatch && validManagementPages.has(manageMatch[1]!)) {
    return { kind: 'manage', page: manageMatch[1]! }
  }
  return null
}

export function formatWorkspaceRoute(target: WorkspaceRouteTarget): string {
  if (target.kind === 'chat') return target.conversationId ? `/chat/${target.conversationId}` : '/'
  if (target.kind === 'section') return `/${target.section}`
  return target.page ? `/manage/${target.page}` : '/manage'
}

export function canAccessWorkspaceRoute(target: WorkspaceRouteTarget, role: 'user' | 'admin' | null): boolean {
  return target.kind !== 'manage' || role === 'admin'
}
