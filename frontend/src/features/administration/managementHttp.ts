export type ManagementProps = { ownerId: number; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }
export function exact(value: unknown, keys: string[]): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key))
}
export function integer(value: unknown, minimum = 1): value is number { return Number.isSafeInteger(value) && Number(value) >= minimum }
export function nullableDate(value: unknown): value is string | null {
  return value === null || typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value))
}
export async function managementRequest(url: string, current: () => boolean, expired: () => void,
    options: RequestInit = {}, statuses = [200]): Promise<unknown> {
  const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(60_000), ...options })
  if (!current()) throw new Error('操作已取消')
  if (response.status === 401) expired()
  if (!statuses.includes(response.status)) {
    const failure = new Error(response.status === 409 ? '状态已变化，请重新读取后确认；不会自动重试'
      : response.status === 401 ? '登录已失效' : [403, 404].includes(response.status) ? '当前无权访问或目标不可用' : '操作未确认，请重新读取状态')
    failure.name = `ManagementHTTP${response.status}`; throw failure
  }
  const data: unknown = response.status === 204 ? null : await response.json()
  if (!current()) throw new Error('操作已取消')
  return data
}
export function message(error: unknown) { return error instanceof Error ? error.message : '操作未确认，请重试读取' }
export function validManagementReason(value: string) {
  const reason = value.trim()
  return !!reason && Array.from(reason).length <= 500 && !reason.includes('\0')
}
export type ManagedUser = { id: number; username: string; display_name: string; active: boolean; deleted: boolean; revision: number | null; role: 'user' | 'admin'; can_create_group: boolean }
export function isManagedUser(value: unknown): value is ManagedUser {
  return exact(value, ['id', 'username', 'display_name', 'active', 'deleted', 'revision', 'role', 'can_create_group']) && integer(value.id)
    && typeof value.username === 'string' && typeof value.display_name === 'string' && typeof value.active === 'boolean'
    && typeof value.deleted === 'boolean' && (value.revision === null || integer(value.revision)) && ['user', 'admin'].includes(String(value.role))
    && typeof value.can_create_group === 'boolean'
}
export type ManagedGroup = { id: number; name: string; creator_id: number | null; creator_name: string | null; is_system: boolean; active: boolean; sharing_clearance: number; revision: number }
export function isManagedGroup(value: unknown): value is ManagedGroup {
  return exact(value, ['id', 'name', 'creator_id', 'creator_name', 'is_system', 'active', 'sharing_clearance', 'revision']) && integer(value.id)
    && typeof value.name === 'string' && (value.creator_id === null || integer(value.creator_id))
    && (value.creator_name === null ? value.creator_id === null : typeof value.creator_name === 'string') && typeof value.is_system === 'boolean'
    && typeof value.active === 'boolean' && integer(value.sharing_clearance, 0) && value.sharing_clearance <= 3 && integer(value.revision)
}
