/** Keep a failed governance transaction distinct from completed isolation. */
export async function accessFailureMessage(response: Response, fallback: string): Promise<string> {
  if (response.status !== 503) return fallback
  try {
    const payload = await response.json()
    if (payload?.code === 'authorization_anchor_stale') {
      return '可信授权审计锚点已过期，本次操作未提交。请联系运维更新锚点。'
    }
    if (payload?.code === 'authorization_anchor_unavailable') {
      return '可信授权审计锚点暂不可用，本次操作未提交。请联系运维检查。'
    }
    if (payload?.code === 'authorization_anchor_manual_recovery_required') {
      return '授权审计核验失败，本次操作未提交。需要人工恢复，尚未确认运维隔离完成。'
    }
    if (payload?.code === 'authorization_audit_integrity_failed') {
      return '授权审计异常，本次操作（含撤权）未提交。请联系运维执行安全隔离；目前尚未确认隔离完成。'
    }
  } catch { /* A proxy may return HTML; preserve the ordinary failure message. */ }
  return fallback
}
