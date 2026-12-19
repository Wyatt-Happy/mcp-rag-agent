import { legacyWordFailureReasons } from './uploadErrors.ts'

const parseErrors: Record<string, string> = {
  ...legacyWordFailureReasons,
  worker_timeout: '解析工作进程长时间未回报，结果尚未发布。运行状态和配额核对完成前不能重新解析，请刷新任务或联系管理员。',
  parse_supervision_unknown: '尚未确认原解析进程已完全停止，执行记录和配额继续保留，请联系管理员核对。',
  disk_space_busy: '存储正在处理其他写入，本次解析未完成，请稍后手动重试。',
  disk_space_exhausted: '解析所需的磁盘空间不足，本次结果未发布，原文已保留，请联系运维后重试。',
  disk_space_limit: '解析写入量超过任务上限，本次结果未发布，请联系管理员核对。',
  disk_space_unavailable: '无法确认写入空间或存储保护状态，本次解析未完成，请联系运维。',
  disk_space_write_failed: '解析结果写入失败，本次结果未发布，请联系运维核对存储状态。',
  mineru_policy_denied: '该知识库的 MinerU 外发审批不满足要求，请由安全管理员核对用途、范围和保留策略；本次解析已停止。',
  mineru_scope_denied: '当前知识库不在允许使用 MinerU 的范围内，请联系管理员核对；本次解析已停止。',
  mineru_not_configured: 'MinerU 服务尚未配置，请联系管理员；本次解析未开始。',
  mineru_configuration_invalid: 'MinerU 服务配置无效，请联系管理员核对；本次解析未开始。',
  mineru_auth_failed: 'MinerU 服务认证失败，请联系管理员核对服务凭证。',
  mineru_file_page_limit: '文件页数超过 MinerU 单文件限额，请核对文件或联系管理员。',
  mineru_daily_page_limit: 'MinerU 当日页数预算不足，请稍后重试或联系管理员。',
  mineru_rate_limited: 'MinerU 服务暂时限流，请稍后重试。',
  mineru_timeout: 'MinerU 处理超时，请刷新任务后核对；重试会先检查原批次。',
  mineru_submission_unknown: 'MinerU 提交结果尚未确认，请联系管理员核对原批次，不要重复上传。',
  mineru_network_error: 'MinerU 网络连接失败，请刷新任务后核对原批次。',
  mineru_result_invalid: 'MinerU 返回结果未通过结构检查，本次解析未发布，请联系管理员核对。',
  mineru_cancelled: 'MinerU 处理已取消，本次解析未发布。',
  parser_engine_unavailable: '所选解析器当前不可用，本次解析未完成，请联系管理员核对。',
}
const parseFlags: Record<string, string> = {
  reading_order_unverified: 'PDF 阅读顺序尚未核验，请核对原页并重新处理；仅批准审核不能发布。',
  feedback_reprocess_requires_review: '反馈重处理完成，请核对问题是否解决后再批准发布。',
  mineru_review_required: 'MinerU 解析结果需要人工复核，请核对原页、文字和数值后再决定是否发布。',
  mineru_table_review_required: '表格结构、合并单元格、关键数值和单位需要人工核对；单元格坐标尚不可用。',
  mineru_structural_block_exceeds_chunk_size: '表格、公式等结构块超过切块预算，保留完整内容待审核。',
  mineru_page_coverage_incomplete: '页面覆盖不完整，可能缺少内容；请核对全部原页，不能直接发布。',
  incomplete_pages: '解析页面不完整，请核对缺失页面并重新处理。',
  mineru_unsupported_content: '文件包含尚未支持的内容类型，请人工核对解析覆盖范围。',
  visual_review_required: '图片或图注需要人工核对，提取描述不能替代原图证据。',
  formula_value_missing: '公式缓存值缺失，系统未执行或补算公式，请核对原表。',
  formula_value_unverified: '公式缓存值可能陈旧，请核对原表。',
  hidden_content: '文件包含隐藏内容，请核对其适用范围。',
  empty_content: '尚未取得有效内容，请核对文件和解析覆盖范围。',
}

export function parseTaskErrorMessage(code: string) {
  return Object.hasOwn(parseErrors, code) ? parseErrors[code] : '解析未完成，请重新加载任务或联系管理员核对。'
}

export function parseQualityFlagMessage(flag: unknown) {
  return typeof flag === 'string' && /^[a-z0-9_]{1,80}$/.test(flag)
    ? Object.hasOwn(parseFlags, flag) ? parseFlags[flag] : `待核对质量标记：${flag}` : '解析质量需要人工核对。'
}
