import { exact, integer, nullableDate } from './managementHttp'

export type BackupState = {
  revision: number; enabled: boolean; state: 'disabled' | 'stopping' | 'not_ready' | 'scheduled' | 'running' | 'succeeded' | 'failed'
  configuration: { profile_id: string; target_root: string }
  profiles: { id: string; label: string }[]
  source: { source_id: string | null; database_engine: string; paths: { kind: string; path: string; status: string }[]; baseline_bytes: number; ready: boolean; code: string }
  probe: null | { status: 'passed' | 'failed'; checked_at: string; configuration_sha256: string; checks: { name: string; status: string; code: string }[]; code: string }
  schedule: { interval_seconds: 18000; next_due_at: string | null; current_attempt_id: string | null; last_local_at: string | null; last_remote_at: string | null; last_remote_recovery_point_at: string | null; recovery_point_age_seconds: number | null; last_failure_code: string }
  readiness: { ready: boolean; code: string; limitations: string[] }
}
export const backupStateLabels: Record<BackupState['state'], string> = {
  disabled: '已关闭', stopping: '关闭中，当前作业收束中', not_ready: '待就绪', scheduled: '待执行', running: '执行中', succeeded: '最近作业成功', failed: '失败 / 待同步',
}
export const backupCheckLabels: Record<string, string> = {
  source: '源数据与运行资产', connection: '服务器连接', authentication: '认证', host_identity: '主机身份',
  destination: '目标目录', read_write: '读写与探测文件清理', space: '可用空间', atomic_commit: '原子提交能力', sealing: '本地加密封存',
}
export const backupPathLabels: Record<string, string> = {
  database: '数据库', originals: '原始文件', local_backup: '本地封存目录', asset: '恢复资产', runtime_manifest: '运行恢复清单',
}
const codes: Record<string, string> = {
  available: '可用', passed: '通过', disabled: '已关闭', unconfigured: '尚未配置', backup_not_ready: '备份材料或封存链尚未就绪',
  source_missing: '必要源位置缺失', source_unavailable: '无法确认源数据完整性', source_incomplete: '恢复资产不齐全',
  connection_failed: '无法连接服务器', authentication_failed: '认证失败', host_identity_mismatch: '主机身份不匹配',
  target_missing: '目标目录不存在', destination_missing: '目标目录不存在', target_not_directory: '目标不是目录',
  target_not_writable: '目标目录不可写', target_outside_allowed_root: '目标超出允许根目录',
  insufficient_space: '可用空间不足', space_unknown: '无法确认可用空间', probe_cleanup_failed: '探测文件清理失败',
  configuration_changed: '配置已变化，请重新读取', captured_not_ready: '源端快照已捕获，尚未完成封存',
  source_not_configured: '尚未配置来源身份', database_backup_not_assembled: '当前数据库备份链尚未接齐',
  source_path_missing: '必要源位置缺失或不可读', source_path_forbidden: '源位置与封存目录不符合隔离要求',
  source_inventory_limit: '源资料数量超过本次备份上限', source_probe_budget_exceeded: '源材料完整性检测超时',
  runtime_manifest_missing: '缺少运行恢复清单', runtime_manifest_invalid: '运行恢复清单无效或已变化',
  recovery_assets_incomplete: '恢复资产不齐全', recovery_materials_incomplete: '缺少独立恢复材料引用',
  recovery_materials_not_independent: '解密材料必须独立保存', sealing_key_unavailable: '本地封存密钥不可用',
  target_not_configured: '尚未配置接收目标', target_profile_invalid: '受控服务器配置无效',
  transport_configuration_invalid: '连接身份配置无效', transport_configuration_changed: '连接身份配置已变化',
  transport_configuration_unavailable: '无法读取连接身份配置', host_identity_not_pinned: '尚未固定受信主机身份',
  ssh_runtime_unavailable: '源端受控连接程序不可用', remote_runtime_unavailable: '接收端运行环境不可用',
  connection_timeout: '连接或检测超时', connection_unavailable: '服务器连接不可用', transport_response_invalid: '连接回执无效',
  target_directory_missing: '目标目录不存在', target_path_forbidden: '目标路径不符合受控目录要求',
  target_space_insufficient: '目标可用空间不足', target_probe_invalid: '目标探测请求无效',
  target_probe_readback_failed: '探测文件回读不一致', target_probe_changed: '探测文件在检测中发生变化',
  target_probe_failed: '目标存储检测失败', target_probe_cleanup_failed: '探测文件清理失败',
  probe_required: '须重新检测当前配置', not_checked: '前置条件未通过，尚未检查',
  restore_not_verified: '恢复演练尚未验证', backup_cancelled: '备份已取消或正在收束',
}
export function backupCodeLabel(code: string) { return code ? codes[code] || '未通过或尚未就绪，请核对受控运维记录' : '暂无' }
export function normalizeBackupTarget(value: string): string | null {
  const path = value.trim().replace(/\/+$/, '')
  return path.length <= 1024 && /^\/(?:[^/]+\/)*[^/]+$/.test(path) && !/[\\\u0000-\u001f\u007f]/.test(path)
    && !path.split('/').some(part => part === '.' || part === '..') ? path : null
}
const member = (value: unknown, values: string[]) => typeof value === 'string' && values.includes(value)
const text = (value: unknown): value is string => typeof value === 'string' && value.length <= 4096
export function isBackupState(value: unknown): value is BackupState {
  if (!exact(value, ['revision', 'enabled', 'state', 'configuration', 'profiles', 'source', 'probe', 'schedule', 'readiness'])
      || !integer(value.revision) || typeof value.enabled !== 'boolean' || !member(value.state, Object.keys(backupStateLabels))) return false
  const configuration = value.configuration, source = value.source, probe = value.probe, schedule = value.schedule, readiness = value.readiness
  if (!exact(configuration, ['profile_id', 'target_root']) || !text(configuration.profile_id) || !text(configuration.target_root)
      || configuration.target_root !== '' && normalizeBackupTarget(configuration.target_root) !== configuration.target_root
      || !Array.isArray(value.profiles) || value.profiles.length > 20
      || !value.profiles.every(profile => exact(profile, ['id', 'label']) && text(profile.id) && !!profile.id && text(profile.label))
      || new Set(value.profiles.map(profile => profile.id)).size !== value.profiles.length) return false
  if (!exact(source, ['source_id', 'database_engine', 'paths', 'baseline_bytes', 'ready', 'code'])
      || !(source.source_id === null || text(source.source_id)) || !text(source.database_engine) || !integer(source.baseline_bytes, 0)
      || typeof source.ready !== 'boolean' || !text(source.code) || !Array.isArray(source.paths) || source.paths.length > 100004
      || !source.paths.every(path => exact(path, ['kind', 'path', 'status']) && member(path.kind, Object.keys(backupPathLabels))
        && text(path.path) && member(path.status, ['available', 'missing', 'unavailable']))) return false
  if (probe !== null && (!exact(probe, ['status', 'checked_at', 'configuration_sha256', 'checks', 'code'])
      || !member(probe.status, ['passed', 'failed']) || !nullableDate(probe.checked_at) || probe.checked_at === null
      || typeof probe.configuration_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(probe.configuration_sha256) || !text(probe.code)
      || !Array.isArray(probe.checks) || probe.checks.length > 20 || !probe.checks.every(check => exact(check, ['name', 'status', 'code'])
        && member(check.name, Object.keys(backupCheckLabels)) && member(check.status, ['passed', 'failed', 'blocked']) && text(check.code))
      || new Set(probe.checks.map(check => check.name)).size !== probe.checks.length
      || probe.status === 'passed' && (probe.code !== 'available' || probe.checks.length !== Object.keys(backupCheckLabels).length
        || probe.checks.some(check => check.status !== 'passed' || check.code !== 'available')))) return false
  if (!exact(schedule, ['interval_seconds', 'next_due_at', 'current_attempt_id', 'last_local_at', 'last_remote_at', 'last_remote_recovery_point_at', 'recovery_point_age_seconds', 'last_failure_code'])
      || schedule.interval_seconds !== 18000 || !nullableDate(schedule.next_due_at) || !nullableDate(schedule.last_local_at)
      || !nullableDate(schedule.last_remote_at) || !nullableDate(schedule.last_remote_recovery_point_at)
      || !(schedule.current_attempt_id === null || typeof schedule.current_attempt_id === 'string' && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(schedule.current_attempt_id))
      || !(schedule.recovery_point_age_seconds === null || integer(schedule.recovery_point_age_seconds, 0)) || !text(schedule.last_failure_code)) return false
  return exact(readiness, ['ready', 'code', 'limitations']) && typeof readiness.ready === 'boolean' && text(readiness.code)
    && Array.isArray(readiness.limitations) && readiness.limitations.length <= 100 && readiness.limitations.every(text)
}
