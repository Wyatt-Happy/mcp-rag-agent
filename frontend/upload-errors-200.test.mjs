import { test } from 'node:test'
import assert from 'node:assert/strict'
import { uploadFailureReason } from './src/features/uploads/uploadErrors.ts'
import { parseTaskErrorMessage } from './src/features/uploads/parseTaskMessages.ts'

test('official failures identify their stage without exposing provider data', () => {
  assert.match(uploadFailureReason('mineru_page_limit'), /官方.*页数.*限制/)
  assert.match(uploadFailureReason('mineru_parse_failed'), /官方.*解析.*失败/)
  assert.match(uploadFailureReason('mineru_submission_unknown'), /提交结果待核对.*避免重复提交/)
  assert.match(uploadFailureReason('mineru_local_preflight_failed'), /预处理.*未提交/)
  assert.equal(uploadFailureReason('upstream https://private.example/?token=secret'), '')
  assert.equal(uploadFailureReason('__proto__'), '')
})

test('legacy Word failures show fixed conversion messages in processing and task progress', () => {
  const cases = {
    doc_converter_unavailable: /Word.*转换服务.*不可用/,
    doc_conversion_failed: /Word.*转换失败/,
    doc_conversion_timeout: /Word.*转换超时/,
    invalid_doc_package: /Word.*格式.*校验/,
    doc_conversion_result_invalid: /Word.*转换结果.*校验/,
  }
  for (const [code, message] of Object.entries(cases)) {
    assert.match(uploadFailureReason(code), message)
    assert.equal(parseTaskErrorMessage(code), uploadFailureReason(code))
  }
})
