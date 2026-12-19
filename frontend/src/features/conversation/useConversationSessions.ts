import type { ConversationProject } from './projectScopes'

export type SessionKey = 'draft' | string

export type ConversationSessionSnapshot = {
  key: SessionKey
  conversationId: number | null
  hasHistory: boolean
  currentQuestion: string
  runId: number | null
  runStatus: string
  selectedGroup: { id: number; name: string } | null
  selectedProject: ConversationProject | null
  draftQuery: string
}

export type BackgroundRunEntry = {
  conversationId: number | null
  sessionKey: SessionKey
  runId: number
  status: string
  lastEvent: number
}

export function sessionKeyFor(conversationId: number | null): SessionKey {
  return conversationId !== null && Number.isSafeInteger(conversationId) && conversationId > 0
    ? String(conversationId) : 'draft'
}

export function draftsStorageKey(ownerId: number): string {
  return `mra.workspace.drafts.v1.${ownerId}`
}

export function readStoredDrafts(ownerId: number): Record<string, string> {
  if (!Number.isSafeInteger(ownerId) || ownerId <= 0) return {}
  try {
    const raw = globalThis.sessionStorage?.getItem(draftsStorageKey(ownerId))
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const entries = Object.entries(parsed)
      .filter(([key, value]) => (key === 'draft' || /^[1-9]\d*$/.test(key))
        && typeof value === 'string' && value.length <= 16_000)
      .slice(0, 20)
    return Object.fromEntries(entries)
  } catch {
    return {}
  }
}

export function writeStoredDrafts(ownerId: number, drafts: Record<string, string>) {
  if (!Number.isSafeInteger(ownerId) || ownerId <= 0) return
  try {
    const filtered = Object.entries(drafts)
      .filter(([key, value]) => (key === 'draft' || /^[1-9]\d*$/.test(key))
        && typeof value === 'string' && value.length > 0 && value.length <= 16_000)
      .slice(0, 20)
    if (!filtered.length) globalThis.sessionStorage?.removeItem(draftsStorageKey(ownerId))
    else globalThis.sessionStorage?.setItem(draftsStorageKey(ownerId), JSON.stringify(Object.fromEntries(filtered)))
  } catch { /* Unavailable sessionStorage never breaks drafting. */ }
}

export function clearStoredDrafts(ownerId: number) {
  if (!Number.isSafeInteger(ownerId) || ownerId <= 0) return
  try { globalThis.sessionStorage?.removeItem(draftsStorageKey(ownerId)) } catch { /* ignore */ }
}
