import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { ID_INJECTION_KEY, ZINDEX_INJECTION_KEY } from 'element-plus'

async function renderWorkbench(tasks = []) {
  const filename = new URL('./src/features/uploads/UploadWorkbench.vue', import.meta.url)
  const { descriptor } = parse(await readFile(filename, 'utf8'))
  const script = compileScript(descriptor, { id: 'upload-workbench' })
  const source = script.content.replace(/^import (\w+) from ['"].+\.vue['"]$/gm, 'const $1 = { render: () => null }')
    .replace(/^import ['"][^'"]*css['"]\s*$/gm, '')
    .replace(/from ['"]([^'"]+)['"]/g, (_, target) => {
      const resolved = target.startsWith('.') ? new URL(target.endsWith('.ts') ? target : `${target}.ts`, filename).href : import.meta.resolve(target)
      return `from '${resolved}'`
    })
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source)).toString('base64')}`)).default
  const template = compileTemplate({ source: descriptor.template.content, filename: filename.pathname,
    id: 'upload-workbench', ssr: true, ssrCssVars: [], compilerOptions: { bindingMetadata: script.bindings } })
  assert.deepEqual(template.errors, [])
  const templateSource = template.code.replace(/from ['"]([^'"]+)['"]/g, (_, target) => `from '${import.meta.resolve(target)}'`)
  component.ssrRender = (await import(`data:text/javascript;base64,${Buffer.from(templateSource).toString('base64')}`)).ssrRender
  const app = createSSRApp(component, { libraryId: '', ownerId: 0, tasks,
    loading: false, error: '', pending: null, getCsrf: async () => ({}) })
  app.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
  app.provide(ZINDEX_INJECTION_KEY, { current: 0 })
  return renderToString(app)
}

test('upload workbench exposes the explicit PDF choice and explains frozen existing uploads', async () => {
  const html = await renderWorkbench()
  assert.match(html, /aria-label="PDF 解析方式"/)
  assert.match(html, /value="native"/)
  assert.match(html, /value="mineru"/)
  assert.match(html, /已有上传.*配置/)
})

test('queued resource holds show fixed waiting feedback without deployment details', async () => {
  for (const reason of ['resource_pressure_paused', 'resource_pressure_unavailable', 'UNTRUSTED <script>']) {
    const html = await renderWorkbench([{ id: 91, version_id: 92, document_name: 'synthetic.txt',
      status: 'queued', version_status: 'received', actions: [], error_code: '', pause_reason: reason }])
    assert.match(html, /role="status"/)
    assert.match(html, reason === 'resource_pressure_paused' ? /等待运维恢复/ : /容量状态暂不可用/)
    assert.doesNotMatch(html, /UNTRUSTED/)
  }
})

test('MinerU policy and table review messages are readable while publication remains server controlled', async () => {
  const html = await renderWorkbench([{ id: 1, version_id: 2, document_name: 'synthetic.pdf',
    status: 'failed', version_status: 'failed', actions: [], error_code: 'mineru_policy_denied',
    artifact: { id: 3, quality_status: 'review', quality_flags: ['mineru_review_required', 'mineru_table_review_required',
      'mineru_page_coverage_incomplete'], review_notes: '' } },
  { id: 4, version_id: 5, document_name: 'scope.pdf', status: 'failed', version_status: 'failed',
    actions: [], error_code: 'mineru_scope_denied', artifact: null }])
  assert.match(html, /外发审批/)
  assert.match(html, /知识库.*允许/)
  assert.match(html, /表格.*人工核对/)
  assert.match(html, /页面.*完整/)
  assert.doesNotMatch(html, /发布至检索/)
  assert.doesNotMatch(html, /审核通过/)
})
