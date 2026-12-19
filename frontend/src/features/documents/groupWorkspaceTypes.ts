export type GroupMember = { user_id: number; display_name: string; is_creator: boolean; allowed_actions: string[] }
export type MemberRemovalFile = { id: number; document_id: number; version_id: number; name: string; revision: number }
export type MemberRemovalPage = { group_id: number; group_revision: number; member: { user_id: number; display_name: string; revision: number }; results: MemberRemovalFile[]; total: number; limit: number; offset: number; has_next: boolean }
export type GroupFileRow = { id: number; document_id: number; version_id: number; name: string; status: string; hidden: boolean; admin_disabled: boolean; revision: number; administrative_control_revision: number; allowed_actions: string[]; shared_by: string; shared_at: string; excluded?: boolean; removed?: boolean; personal_revision?: number }
export type GroupPage<T> = { results: T[]; limit: number; offset: number; has_next: boolean }
function exact(value: unknown, keys: string[]): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === keys.length && keys.every(key => Object.prototype.hasOwnProperty.call(value, key))
}
function integer(value: unknown, minimum = 1): value is number { return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum }
export function isGroupMember(value: unknown): value is GroupMember {
  return exact(value, ['user_id', 'display_name', 'is_creator', 'allowed_actions']) && integer(value.user_id) && typeof value.display_name === 'string' && !!value.display_name.trim() && typeof value.is_creator === 'boolean'
    && Array.isArray(value.allowed_actions) && value.allowed_actions.length <= 1 && value.allowed_actions.every(action => action === 'remove_member')
    && (!value.is_creator || value.allowed_actions.length === 0)
}
export function isMemberRemovalPage(value: unknown, groupId: number, userId: number, offset: number): value is MemberRemovalPage {
  if (!exact(value, ['group_id', 'group_revision', 'member', 'results', 'total', 'limit', 'offset', 'has_next'])
    || value.group_id !== groupId || !integer(value.group_revision) || !exact(value.member, ['user_id', 'display_name', 'revision'])
    || value.member.user_id !== userId || typeof value.member.display_name !== 'string' || !integer(value.member.revision)
    || !integer(value.total, 0) || value.limit !== 100 || value.offset !== offset || typeof value.has_next !== 'boolean'
    || !Array.isArray(value.results) || value.results.length > 100 || value.total < offset + value.results.length
    || value.has_next !== (value.total > offset + value.results.length)) return false
  return value.results.every((file, index, rows) => exact(file, ['id', 'document_id', 'version_id', 'name', 'revision'])
    && integer(file.id) && integer(file.document_id) && integer(file.version_id) && integer(file.revision) && typeof file.name === 'string'
    && (index === 0 || file.id > rows[index - 1].id))
}
export function isMemberRemovalResult(value: unknown, groupId: number, userId: number, rows: MemberRemovalFile[]): boolean {
  return exact(value, ['group_id', 'group_revision', 'user_id', 'membership_revision', 'removed_file_ids', 'removed_file_count', 'removed_files'])
    && value.group_id === groupId && value.user_id === userId && integer(value.group_revision) && integer(value.membership_revision)
    && value.removed_file_count === rows.length && Array.isArray(value.removed_file_ids) && value.removed_file_ids.length === rows.length
    && value.removed_file_ids.every((id, index) => id === rows[index]?.id)
    && Array.isArray(value.removed_files) && value.removed_files.length === rows.length
    && value.removed_files.every((file, index) => exact(file, ['id', 'revision']) && file.id === rows[index]?.id && integer(file.revision) && file.revision > rows[index]!.revision)
}
export function isGroupFile(value: unknown, personal: boolean): value is GroupFileRow {
  return exact(value, ['id', 'document_id', 'version_id', 'name', 'status', 'hidden', 'admin_disabled', 'revision', 'administrative_control_revision', 'allowed_actions', 'shared_by', 'shared_at', ...(personal ? ['excluded', 'removed', 'personal_revision'] : [])])
    && integer(value.id) && integer(value.document_id) && integer(value.version_id) && integer(value.revision) && integer(value.administrative_control_revision, 0)
    && typeof value.name === 'string' && typeof value.status === 'string' && typeof value.hidden === 'boolean'
    && typeof value.shared_by === 'string' && typeof value.shared_at === 'string' && typeof value.admin_disabled === 'boolean'
    && Array.isArray(value.allowed_actions) && new Set(value.allowed_actions).size === value.allowed_actions.length
    && value.allowed_actions.every(action => typeof action === 'string' && ['set_visibility', 'remove', 'set_administrative_control'].includes(action))
    && (!personal || typeof value.excluded === 'boolean' && typeof value.removed === 'boolean' && integer(value.personal_revision, 0) && value.allowed_actions.length === 0)
}
export function isGroupPage<T>(value: unknown, limit: number, offset: number, guard: (row: unknown) => row is T): value is GroupPage<T> {
  return exact(value, ['results', 'limit', 'offset', 'has_next']) && value.limit === limit && value.offset === offset && typeof value.has_next === 'boolean'
    && Array.isArray(value.results) && value.results.length <= limit && (!value.has_next || value.results.length === limit) && value.results.every(guard)
}
