import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, parse } from '@vue/compiler-sfc'
import { createRenderer, h, nextTick, reactive } from 'vue'
import { parseWorkspaceRoute, formatWorkspaceRoute, canAccessWorkspaceRoute } from './src/features/workspace/useWorkspaceRouter.ts'

async function compileSetup(relative) {
  const url = new URL(relative, import.meta.url)
  const { descriptor } = parse(await readFile(url, 'utf8'), { filename: url.pathname })
  let source = compileScript(descriptor, { id: 'enhancements-test', inlineTemplate: true }).content
  for (const match of [...source.matchAll(/from ['"]([^'"]+)['"]/g)]) {
    const spec = match[1]
    const target = spec.startsWith('.')
      ? (spec.endsWith('.vue')
        ? `data:text/javascript;base64,${Buffer.from('export default { props: ["name", "text", "preview"], render() { return null } }').toString('base64')}`
        : new URL(/\.[a-z]+$/i.test(spec) ? spec : `${spec}.ts`, url).href)
      : import.meta.resolve(spec)
    source = source.replaceAll(`from '${spec}'`, `from '${target}'`).replaceAll(`from "${spec}"`, `from "${target}"`)
  }
  return (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source)).toString('base64')}`)).default
}

const makeNode = tag => ({
  tag, props: {}, children: [], text: '',
  addEventListener() {}, removeEventListener() {},
  closest: () => null, contains: () => false, focus() {}, scrollIntoView() {}, querySelector: () => null,
})
const renderer = createRenderer({
  createElement: makeNode,
  createText: text => ({ tag: '#text', props: {}, children: [], text }),
  createComment: () => makeNode('#comment'),
  setText: (n, t) => { n.text = t },
  setElementText: (n, t) => { n.children = [{ tag: '#text', props: {}, children: [], text: t }] },
  insert: (el, p) => { p.children.push(el) },
  remove: (el) => {},
  parentNode: () => null,
  nextSibling: () => null,
  patchProp: (el, k, _p, n) => { el.props[k] = n },
})
const allNodes = root => [root, ...root.children.flatMap(allNodes)]
const nodeText = root => (root.text || '') + root.children.map(nodeText).join('')

test('workspace router parses, formats and enforces admin guard cleanly', () => {
  assert.deepEqual(parseWorkspaceRoute('/'), { kind: 'chat', conversationId: null })
  assert.deepEqual(parseWorkspaceRoute('/chat/501/'), { kind: 'chat', conversationId: 501 })
  assert.deepEqual(parseWorkspaceRoute('/files'), { kind: 'section', section: 'files' })
  assert.deepEqual(parseWorkspaceRoute('/manage/models'), { kind: 'manage', page: 'models' })
  assert.equal(parseWorkspaceRoute('/manage/invalid-page'), null)
  assert.equal(parseWorkspaceRoute('/chat/0'), null)

  assert.equal(formatWorkspaceRoute({ kind: 'chat', conversationId: 501 }), '/chat/501')
  assert.equal(formatWorkspaceRoute({ kind: 'section', section: 'groups' }), '/groups')
  assert.equal(formatWorkspaceRoute({ kind: 'manage', page: 'logs' }), '/manage/logs')

  assert.equal(canAccessWorkspaceRoute({ kind: 'manage', page: 'models' }, 'user'), false)
  assert.equal(canAccessWorkspaceRoute({ kind: 'manage', page: 'models' }, 'admin'), true)
  assert.equal(canAccessWorkspaceRoute({ kind: 'section', section: 'files' }, 'user'), true)
})

test('AnswerContent renders code block header with language badge and copy button', async t => {
  const prevNav = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  const copied = []
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: { clipboard: { writeText: async text => { copied.push(text) } } },
  })
  t.after(() => { if (prevNav) Object.defineProperty(globalThis, 'navigator', prevNav); else delete globalThis.navigator })

  const AnswerContent = await compileSetup('./src/features/conversation/AnswerContent.vue')
  const state = reactive({ text: '示例：\n```python\nprint("ok")\n```', citationNode: m => m })
  const root = makeNode('root')
  const app = renderer.createApp({ setup: () => () => h(AnswerContent, state) })
  app.mount(root)
  await nextTick()

  const lang = allNodes(root).find(n => String(n.props?.class || '').includes('answer-code-lang'))
  assert.equal(nodeText(lang), 'python')
  const copyBtn = allNodes(root).find(n => String(n.props?.class || '').includes('answer-code-copy'))
  assert.ok(copyBtn)
  await copyBtn.props.onClick()
  await nextTick()
  assert.deepEqual(copied, ['print("ok")'])
  assert.equal(nodeText(copyBtn), '已复制')
  app.unmount()
})

test('DocumentPreviewPanel supports PDF zoom steps and resets zoom when switching file', async t => {
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document')
  globalThis.window = Object.assign(new EventTarget(), { innerWidth: 1280 })
  globalThis.document = Object.assign(new EventTarget(), { activeElement: null })
  t.after(() => {
    if (prevWin) Object.defineProperty(globalThis, 'window', prevWin); else delete globalThis.window
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc); else delete globalThis.document
  })

  const Panel = await compileSetup('./src/features/documents/DocumentPreviewPanel.vue')
  const state = reactive({
    embedded: true,
    loading: false,
    imageLoading: false,
    error: '',
    preview: {
      id: 1, version: 1, name: 'test.pdf', snapshot_sha256: 'a'.repeat(64),
      currentPage: 1, page_count: 5, imageUrl: '/api/page/1.png', pages: [],
    },
  })
  const root = makeNode('root')
  const app = renderer.createApp({ setup: () => () => h(Panel, state) })
  app.mount(root)
  await nextTick()

  const zoomIn = () => allNodes(root).find(n => n.props?.['aria-label'] === '放大图像')
  const zoomReset = () => allNodes(root).find(n => n.props?.['aria-label'] === '重置缩放')
  assert.equal(nodeText(zoomReset()), '100%')
  zoomIn().props.onClick()
  await nextTick()
  assert.equal(nodeText(zoomReset()), '125%')
  zoomIn().props.onClick()
  await nextTick()
  assert.equal(nodeText(zoomReset()), '150%')

  state.preview = { ...state.preview, snapshot_sha256: 'b'.repeat(64) }
  await nextTick()
  assert.equal(nodeText(zoomReset()), '100%')
  app.unmount()
})
