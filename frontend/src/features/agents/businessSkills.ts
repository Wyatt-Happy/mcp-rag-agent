import { exact, integer } from '../administration/managementHttp'
import { isGroupPage, type GroupPage } from '../documents/groupWorkspaceTypes'

export type SkillTaskKind = 'qa' | 'compare'
export type ManagedBusinessSkill = { id: number; name: string; task_kind: SkillTaskKind; revision: number; enabled: boolean; published_version: number | null }
export type BusinessSkillDetail = ManagedBusinessSkill & { draft_text: string }
export const skillTaskLabels: Record<SkillTaskKind, string> = { qa: '问答', compare: '资料比较' }

export function normalizeBusinessText(value: string) { return value.replace(/\r\n?/g, '\n') }
export function businessTextLength(value: string) { return Array.from(value).length }
export function validBusinessText(value: unknown, maximum: number, minimum = 0): value is string {
  return typeof value === 'string' && !value.includes('\0') && !value.includes('\r')
    && businessTextLength(value) >= minimum && businessTextLength(value) <= maximum
}
function validName(value: unknown): value is string {
  return typeof value === 'string' && value.trim() === value && validBusinessText(value, 100, 1)
}
function managedFields(value: Record<string, unknown>): boolean {
  return integer(value.id) && validName(value.name) && (value.task_kind === 'qa' || value.task_kind === 'compare')
    && integer(value.revision) && typeof value.enabled === 'boolean'
    && (value.published_version === null || integer(value.published_version))
    && (!value.enabled || value.published_version !== null)
}
export function isManagedBusinessSkill(value: unknown): value is ManagedBusinessSkill {
  return exact(value, ['id', 'name', 'task_kind', 'revision', 'enabled', 'published_version']) && managedFields(value)
}
export function isBusinessSkillDetail(value: unknown): value is BusinessSkillDetail {
  return exact(value, ['id', 'name', 'task_kind', 'revision', 'enabled', 'draft_text', 'published_version'])
    && managedFields(value) && validBusinessText(value.draft_text, 8000, 1)
}
export function isBusinessSkillPage<T extends { id: number }>(value: unknown, offset: number, guard: (row: unknown) => row is T): value is GroupPage<T> {
  return isGroupPage(value, 30, offset, guard)
    && value.results.every((row, index, rows) => index === 0 || row.id > rows[index - 1]!.id)
}
