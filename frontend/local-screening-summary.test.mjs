import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'
import { createSSRApp, shallowReactive } from 'vue'
import { renderToString } from 'vue/server-renderer'

async function component() {
  const filename = new URL('./src/features/documents/LocalScreeningSummary.vue', import.meta.url)
  const { descriptor } = parse(await readFile(filename, 'utf8'))
  const script = compileScript(descriptor, { id: 'local-screening' })
  const source = script.content.replace(/from ['"]([^'"]+)['"]/g, (_, target) => `from '${import.meta.resolve(target)}'`)
  const result = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source)).toString('base64')}`)).default
  const template = compileTemplate({ source: descriptor.template.content, filename: filename.pathname, id: 'local-screening',
    ssr: true, ssrCssVars: [], compilerOptions: { bindingMetadata: script.bindings } })
  assert.deepEqual(template.errors, [])
  const templateSource = template.code.replace(/from ['"]([^'"]+)['"]/g, (_, target) => `from '${import.meta.resolve(target)}'`)
  result.ssrRender = (await import(`data:text/javascript;base64,${Buffer.from(templateSource).toString('base64')}`)).ssrRender
  return result
}
const entity = { chunk_id: 'evidence:2', name: '投影仪', entity_type: 'equipment', identifier: 'C-01',
  evidence_quote: '设备 C-01', confidence: 0.8, source_locator: { page: 2 }, source_spans: [] }
const summary = (changes = {}) => ({ state: 'completed', source: { version_id: 4, parse_artifact_id: 6, parse_generation: 2,
  source_sha256: 'a'.repeat(64), api_key: 'must-never-show' }, coverage: { selected_chunk_ids: [2], total_chunks: 3, truncated: true },
  model: { name: 'private-qwen', endpoint: 'http://private-model', credential: 'never-render' },
  classification: { category: 'project', confidence: 0.91 }, entities: [entity], ...changes })
async function render(value) { return renderToString(createSSRApp(await component(), { summary: value })) }

test('classification, partial coverage and entity evidence render as unapproved suggestions', async () => {
  const html = await render(summary())
  for (const text of ['项目资料', '91.0%', '1 / 3', '只覆盖部分证据', '待人工核验', '投影仪', 'C-01', '设备 C-01', '第 2 页', 'private-qwen', '文件版本 4', '解析结果 6', '解析代次 2']) assert.ok(html.includes(text), text)
  assert.doesNotMatch(html, /must-never-show|private-model|never-render|api_key|endpoint/)
})

test('deferred and missing summary never claim completed classification or display secret reason', async () => {
  assert.equal((await render(null)).includes('本地模型初筛建议'), false)
  const html = await render(summary({ state: 'deferred', reason: 'internal-token-secret' }))
  assert.match(html, /已延期/)
  assert.doesNotMatch(html, /类别建议|设备 C-01|internal-token-secret/)
})

test('model strings use text escaping; invalid confidence is unknown and complete coverage has no warning', async () => {
  const html = await render(summary({ classification: { category: 'unknown', confidence: Infinity },
    coverage: { selected_chunk_ids: [2], total_chunks: 1, truncated: false }, entities: [{ ...entity,
      name: '<img src=x onerror=alert(1)>', evidence_quote: '<script>steal()</script>', confidence: -1 }] }))
  assert.match(html, /尚不能确定/); assert.match(html, /置信度.*未提供/)
  assert.match(html, /&lt;script&gt;/); assert.doesNotMatch(html, /<script>|<img|只覆盖部分证据/)
})

test('preview emits only an actual current candidate immutable version and locator', async () => {
  const compiled = await component(), events = [], props = shallowReactive({ summary: summary() })
  const setup = compiled.setup(props, { expose() {}, emit: (...args) => events.push(args) })
  setup.preview(entity)
  assert.deepEqual(events, [['preview', 4, { page: 2 }]])
  setup.preview({ ...entity }); assert.equal(events.length, 1)
  props.summary = summary({ state: 'deferred' }); setup.preview(entity); assert.equal(events.length, 1)
  props.summary = summary({ source: { version_id: 0 } }); setup.preview(entity); assert.equal(events.length, 1)
})
