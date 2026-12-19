import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'

const settle = async () => { for (let i = 0; i < 6; i++) await new Promise(setImmediate) }
function nodes(value) {
  if (Array.isArray(value)) return value.flatMap(nodes)
  if (!value || typeof value !== 'object') return []
  return [value, ...nodes(Array.isArray(value.children) ? value.children : value.children?.default?.() || [])]
}
const text = value => Array.isArray(value) ? value.map(text).join(' ') : typeof value === 'string' ? value
  : value && typeof value === 'object' ? typeof value.children === 'string' ? value.children : text(value.children || []) : ''

test('file rows preserve source and preview access and expose a revision-safe QA action', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const saved = ['window', 'document', 'fetch'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)])
  let host, exposed, drawn, sourceLabel = '', previewed
  t.after(() => { host?.unmount(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  globalThis.window = new EventTarget(); globalThis.document = Object.assign(new EventTarget(), { activeElement: null })
  const row = { id: 11, name: 'source.pdf', knowledge_base_id: 7, excluded: false, removed: false, personal_revision: 0,
    origin: { kind: 'upload', name: '' }, sources: { uploaded_by_me: true, groups: [{ id: 81, name: '甲项目组' }, { id: 82, name: '乙项目组' }], assigned_to_me: false },
    can_delete_private_original: false, document_revision: 3,
    versions: [{ id: 51, version: 1, status: 'searchable', size: 3, sha256: 'f'.repeat(64) }] }
  const writes = []
  globalThis.fetch = async (url, options = {}) => {
    if (url.endsWith('/11/conversation-preference/')) {
      if (options.method !== 'PUT') return { status: 200, json: async () => ({ document_id: 11, excluded: true, revision: 4 }) }
      const value = JSON.parse(options.body)
      writes.push(value)
      if (writes.length === 1) return { status: 409 }
      return { status: 200, json: async () => ({ document_id: 11, excluded: value.excluded, revision: value.expected_revision + 1 }) }
    }
    return { status: 200, json: async () => ({ results: [row], limit: 50, offset: 0, has_next: false }) }
  }
  const url = process.env.FILE_SOURCES_BASE ? new URL(process.env.FILE_SOURCES_BASE) : new URL('./src/features/documents/FileWorkspace.vue', import.meta.url)
  const { descriptor } = parse(await readFile(url, 'utf8'))
  let code = compileScript(descriptor, { id: 'file-source-behavior', inlineTemplate: true }).content
    .replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = { name: '${binding}' }`)
    .replace(/from (['"])([^'"]+)\1/g, (_, quote, specifier) => `from '${specifier.startsWith('.') ? new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, url).href : import.meta.resolve(specifier)}'`)
  const component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(code)).toString('base64')}`)).default
  const SlotReader = { props: ['layout'], setup(props) { return () => { props.layout.children.preview(); return null } } }
  const wrapped = { ...component, setup(props, context) { const instance = Vue.getCurrentInstance(); const render = component.setup(props, { ...context, expose(value) { exposed = value } }); return () => { drawn = render(instance.proxy, []); return Vue.h(SlotReader, { layout: drawn.children[0] }) } } }
  const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  host = renderer.createApp({ render: () => Vue.h(wrapped, { ownerId: 71, getCsrf: async () => ({}), onPreview: (...args) => { previewed = args } }, { preview(details) { sourceLabel = details.sourceLabel; return [] } }) })
  host.mount({}); await settle()
  const tree = () => drawn
  assert.match(nodes(tree()).map(text).join(' '), /本人上传 · 项目组：甲项目组、乙项目组/)
  const preview = nodes(tree()).find(node => node.type === 'button' && node.props?.['aria-label'] === '查看文件：source.pdf')
  assert.ok(preview); await preview.props.onClick(); await settle()
  assert.equal(sourceLabel, '本人上传 · 项目组：甲项目组、乙项目组')
  assert.deepEqual(previewed, [51, 7])
  assert.equal(nodes(tree()).some(node => node.props?.['aria-label'] === '删除：source.pdf'), false, 'Shared sources do not confer private deletion')
  assert.equal(nodes(tree()).filter(node => node.type === 'button' && /^(查看文件|预览)：/.test(node.props?.['aria-label'] || '')).length, 1)
  const table = () => nodes(tree()).find(node => node.type === 'table')
  const toggle = label => nodes(table()).find(node => node.type === 'button' && node.props?.['aria-label'] === `${label}：source.pdf`)
  await toggle('停用问答').props.onClick(); await settle()
  assert.deepEqual(writes, [{ excluded: true, expected_revision: 0 }], 'Conflict refresh never repeats the write')
  assert.match(nodes(tree()).map(text).join(' '), /文件状态已变化/)
  assert.ok(toggle('启用问答'), 'The row reflects the server revision after conflict')
  await toggle('启用问答').props.onClick(); await settle()
  assert.deepEqual(writes, [{ excluded: true, expected_revision: 0 }, { excluded: false, expected_revision: 4 }])
  assert.ok(toggle('停用问答'))
  const toast = () => nodes(tree()).find(node => node.props?.class === 'file-notice-pill')
  assert.match(text(toast()), /已解除本人问答停用/)
  assert.equal(nodes(table()).includes(toast()), false, 'The toast belongs outside the table')
  t.mock.timers.tick(2400); await settle()
  assert.equal(toast(), undefined)
  const uploadProgress = nodes(tree()).find(node => node.type?.name === 'UploadProcessingProgress')
  assert.ok(uploadProgress, 'Progress count is available before switching to the progress panel')
  uploadProgress.props.onActiveCount(3, true); await settle()
  const progressTab = nodes(tree()).find(node => node.props?.id === 'workspace-progress-tab')
  assert.match(text(progressTab), /3\+/)
  uploadProgress.props.onActiveCount(0, false); await settle()
  assert.doesNotMatch(text(nodes(tree()).find(node => node.props?.id === 'workspace-progress-tab')), /\d/)
  row.sources.groups = [{ id: 81, name: '甲项目组' }, { id: 81, name: 'duplicate' }]
  await exposed.refresh(); await settle()
  assert.match(nodes(tree()).map(text).join(' '), /文件目录响应无效/, 'Malformed source projection fails closed')
})
