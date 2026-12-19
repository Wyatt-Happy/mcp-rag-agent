import { test } from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'vite'

test('production app has a compiled render function instead of a runtime template', async () => {
  const result = await build({ logLevel: 'silent', build: { write: false, minify: false } })
  const code = result.output.filter(item => item.type === 'chunk').map(item => item.code).join('\n')
  assert.ok(code.includes('MCP RAG Agent'))
  assert.ok(code.includes('智能知识工作台'))
  assert.doesNotMatch(code, /template:\s*[`"']<main>/)
  assert.match(code, /function _sfc_render\(/)
  for (const label of ['工作区', '检索问答', '文件与版本', '上传任务', '知识库权限', '实体与别名', '审核队列', '运行状态']) {
    assert.ok(code.includes(label), `missing ${label}`)
  }
})
