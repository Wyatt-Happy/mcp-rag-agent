import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'
import { createSSRApp, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { ID_INJECTION_KEY, ZINDEX_INJECTION_KEY } from 'element-plus'

const standard = { standard_number: 'GB 123-2020', effective_from: '2020-01-01T00:00:00Z', effective_to: '2021-01-01T00:00:00Z', region_codes: ['CN'], purpose_codes: ['DESIGN'] }
const base = { id: 10, status: 'pending', record_revision: 1, current: false, standard, source_sha256: 'a'.repeat(64),
  reason: '<script>untrusted()</script>', decision_reason: '', revocation_reason: '' }
async function render(permissions = false) {
  const current = { ...base, status: 'approved', current: true, can_revoke: permissions, can_request_adoption: permissions }
  const fixture = { revisions: ref({ can_request: permissions, results: [{ ...base, can_approve: permissions, can_reject: permissions }, current,
    { ...base, id: 11, status: 'rejected' }, { ...base, id: 12, status: 'revoked' }], next_before: 5 }),
    adoptions: ref({ can_request: permissions, request_projects: [{ id: 8, name: '项目甲' }], results: [], next_before: null }),
    busy: ref(false), error: ref(''), saved: ref(false), open() {}, close() {}, refresh() {}, propose() {}, adopt() {}, decide() {},
    adoptionOptions: () => permissions ? [{ id: 10, standard, approved_metadata_sha256: 'a'.repeat(64) }] : [] }
  globalThis.__standardRenderFixture = fixture
  const filename = new URL('./src/features/documents/StandardGovernancePanel.vue', import.meta.url)
  const { descriptor } = parse(await readFile(filename, 'utf8'))
  const script = compileScript(descriptor, { id: 'standard-governance' })
  const stub = `data:text/javascript;base64,${Buffer.from('export function useStandardGovernance() { return globalThis.__standardRenderFixture }').toString('base64')}`
  const source = stripTypeScriptTypes(script.content).replace(/from ['"]([^'"]+)['"]/g, (_, target) =>
    `from '${target === './useStandardGovernance' ? stub : import.meta.resolve(target)}'`)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)).default
  const template = compileTemplate({ source: descriptor.template.content, filename: filename.pathname, id: 'standard-governance', ssr: true,
    ssrCssVars: [], compilerOptions: { bindingMetadata: script.bindings } })
  assert.deepEqual(template.errors, [])
  const templateSource = template.code.replace(/from ['"]([^'"]+)['"]/g, (_, target) => `from '${import.meta.resolve(target)}'`)
  component.ssrRender = (await import(`data:text/javascript;base64,${Buffer.from(templateSource).toString('base64')}`)).ssrRender
  const app = createSSRApp(component, { versionId: 4, libraryId: 2, sourceSha256: 'a'.repeat(64), getCsrf: async () => ({}) })
  app.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 }); app.provide(ZINDEX_INJECTION_KEY, { current: 0 })
  try { return await renderToString(app) } finally { delete globalThis.__standardRenderFixture }
}

test('standard panel renders statuses and frozen evidence without unauthorized controls', async () => {
  const html = await render()
  for (const text of ['待审批', '已批准', '已驳回', '已撤销', '当前证据绑定有效', 'GB 123-2020', '强制性规则尚未核验']) assert.ok(html.includes(text), text)
  assert.doesNotMatch(html, />批准<|>驳回<|>撤销批准<|提议标准元数据|申请项目采用旧版标准/)
  assert.match(html, /&lt;script&gt;/); assert.doesNotMatch(html, /<script>/)
})

test('only explicit live capabilities expose scoped proposal, adoption and decisions', async () => {
  const html = await render(true)
  for (const text of ['提议标准元数据', '申请项目采用旧版标准', '元数据依据说明', '项目采用依据', '项目甲', '批准记录 10', '撤销批准', '>批准<', '>驳回<']) assert.ok(html.includes(text), text)
  assert.match(html, /更早的标准元数据审核记录/)
})
