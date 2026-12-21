import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, parse } from '@vue/compiler-sfc'
import { createRenderer, h, markRaw, nextTick, reactive, ref } from 'vue'

const modules = new Map()
async function load(url) {
  if (modules.has(url.href)) return modules.get(url.href)
  const { descriptor } = parse(await readFile(url, 'utf8'), { filename: url.pathname })
  let source = compileScript(descriptor, { id: 'motion-test', inlineTemplate: true }).content
  for (const match of [...source.matchAll(/from ['"]([^'"]+)['"]/g)]) {
    const spec = match[1]
    const target = spec.endsWith('.vue') ? await load(new URL(spec, url))
      : spec.startsWith('.') ? new URL(/\.[a-z]+$/i.test(spec) ? spec : `${spec}.ts`, url).href : import.meta.resolve(spec)
    source = source.replaceAll(`from '${spec}'`, `from '${target}'`).replaceAll(`from "${spec}"`, `from '${target}'`)
  }
  const result = `data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source)).toString('base64')}`
  modules.set(url.href, result)
  return result
}
const all = node => [node, ...node.children.flatMap(all)]
const text = node => node.text + node.children.map(text).join('')
const animated = root => all(root).filter(node => node.props.class === 'answer-reveal-char')
const source = { number: 1, version_id: 17, source_available: true, source_chunk_id: 'c17', locator: {} }
async function mount(t, extra = {}, name = 'StreamedAnswerText') {
  const saved = Object.fromEntries(['window', 'document', 'requestAnimationFrame', 'cancelAnimationFrame'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]))
  const frames = new Map(), media = Object.assign(new EventTarget(), { matches: false }); let sequence = 0, now = 1000
  globalThis.window = { matchMedia: () => media }
  globalThis.document = Object.assign(new EventTarget(), { visibilityState: 'visible' })
  globalThis.requestAnimationFrame = callback => { frames.set(++sequence, callback); return sequence }
  globalThis.cancelAnimationFrame = id => frames.delete(id)
  const node = (tag, value = '') => ({ tag, text: value, children: [], parent: null, props: {} })
  const renderer = createRenderer({
    createElement: tag => node(tag), createText: value => node('#text', value), createComment: () => node('#comment'),
    setText: (n, value) => { n.text = value }, setElementText: (n, value) => { n.text = value; n.children = [] },
    patchProp: (n, key, previous, value) => { n.props[key] = value },
    insert(n, parent, anchor) { if (n.parent) n.parent.children.splice(n.parent.children.indexOf(n), 1); n.parent = parent; const i = parent.children.indexOf(anchor); parent.children.splice(i < 0 ? parent.children.length : i, 0, n) },
    remove(n) { n.parent?.children.splice(n.parent.children.indexOf(n), 1); n.parent = null },
    parentNode: n => n.parent, nextSibling: n => n.parent?.children[n.parent.children.indexOf(n) + 1] || null,
  })
  const Stream = (await import(await load(new URL(`./src/features/conversation/${name}.vue`, import.meta.url)))).default
  const state = reactive({ text: '', active: true, historical: false, contextKey: 'run1:task1', citations: [source], ...extra })
  if (name === 'LiveAnswerText') delete state.text
  const root = node('root'), events = [], app = renderer.createApp({ render: () => h(Stream, { ...state, onCitation: value => events.push(value) }) })
  app.mount(root); await nextTick()
  let alive = true
  const unmount = () => { if (alive) { app.unmount(); alive = false } }
  t.after(() => { unmount(); for (const [key, value] of Object.entries(saved)) if (value) Object.defineProperty(globalThis, key, value); else delete globalThis[key] })
  const frame = async (ms = 30) => { now += ms; const callbacks = [...frames.values()]; frames.clear(); callbacks.forEach(callback => callback(now)); await nextTick() }
  const drain = async (max = 80) => { for (let i = 0; i < max && frames.size; i++) await frame(); assert.equal(frames.size, 0, 'Animation and queue must drain within a finite number of frames') }
  return { root, state, frames, media, events, frame, drain, unmount }
}

test('live first mounted batch is queued and blur spans exist only in the same Markdown tree', async t => {
  const content = '这是第一批中文回答，不能先突现整段再开始动画。'.repeat(4)
  const host = await mount(t, { text: content })
  assert.notEqual(text(host.root), content, 'Initial non-empty live packet must not bypass pacing')
  for (let i = 0; i < 3; i++) await host.frame()
  assert.ok(text(host.root).length > 0 && text(host.root).length < content.length)
  assert.ok(animated(host.root).length > 0, 'Actual rendered text must carry the Gaussian animation class')
  assert.ok(animated(host.root).length <= 12, 'Only a bounded current tail owns animation nodes')
  const contentRoot = all(host.root).find(node => node.props.class === 'answer-content')
  assert.equal(text(host.root), text(contentRoot))
  assert.equal(all(host.root).filter(node => node.props.class === 'answer-content').length, 1)
  await host.drain(); assert.equal(text(host.root), content); assert.equal(animated(host.root).length, 0)
})

test('actual LiveAnswerText holder keeps restored prefix static and animates later ref updates', async t => {
  const stream = markRaw({ text: ref('恢复前缀'), initialVisibleChars: ref(4) })
  const host = await mount(t, { stream }, 'LiveAnswerText')
  assert.equal(text(host.root), '恢复前缀'); assert.equal(host.frames.size, 0)
  stream.text.value += '新追加文字'; await nextTick()
  for (let i = 0; i < 3; i++) await host.frame()
  assert.ok(animated(host.root).length > 0)
  await host.drain(); assert.equal(text(host.root), stream.text.value)
})

test('append animates only the new graphemes and final completion drains without terminal hold', async t => {
  const host = await mount(t, { text: '已显示前缀', initialVisibleChars: 6 })
  assert.equal(text(host.root), '已显示前缀')
  host.state.text += '新来的尾部文字'; await nextTick()
  for (let i = 0; i < 3; i++) await host.frame()
  assert.ok(animated(host.root).length > 0)
  assert.ok(animated(host.root).every(node => !/[已显前缀]/.test(text(node))))
  host.state.text += '终态整段'.repeat(60); host.state.active = false; await nextTick()
  await host.drain(24)
  assert.equal(text(host.root), host.state.text); assert.equal(animated(host.root).length, 0)
})

test('history stays static', async t => {
  const history = await mount(t, { text: '历史完整回答[1]', active: false, historical: true })
  assert.equal(text(history.root), history.state.text); assert.equal(history.frames.size, 0)
})

test('a single large answer packet settles without exceeding the JavaScript argument stack', async t => {
  const host = await mount(t)
  host.state.text = '文'.repeat(130000) + '末尾[1]'
  await nextTick()
  host.state.active = false
  await nextTick()
  await host.drain(24)
  assert.ok(text(host.root) === host.state.text)
  assert.equal(all(host.root).filter(node => node.tag === 'button').length, 1)
})

test('reopened active snapshots and scope replacement stay static and clean old RAF', async t => {
  const host = await mount(t, { text: '恢复已有前缀', initialVisibleChars: 6 })
  assert.equal(text(host.root), host.state.text); assert.equal(animated(host.root).length, 0)
  host.state.text += '新文字'; await nextTick(); await host.frame(90)
  host.state.contextKey = 'run2:task1'; host.state.text = '第二个上下文'; await nextTick()
  assert.equal(text(host.root), '第二个上下文'); assert.equal(animated(host.root).length, 0); assert.equal(host.frames.size, 0)
})

test('math citations tables code and emoji keep their safe complete rendered structures', async t => {
  const input = '## 摘要\n\n👨‍👩‍👧‍👦 é 压力 $P_s=\\frac{P_f}{SF}$ [1]\n\n| 文件 | 结论 |\n| --- | --- |\n| 甲 | 支持[1] |\n\n```js\nconst x = "[1]"\n```'
  const host = await mount(t, { text: input })
  for (let i = 0; i < 10; i++) {
    await host.frame()
    for (const node of animated(host.root)) assert.notEqual(text(node), '\u200d', 'Emoji joins cannot be independently animated')
    for (const table of all(host.root).filter(node => node.tag === 'table' || node.tag === 'code')) assert.equal(animated(table).length, 0)
  }
  await host.drain()
  assert.equal(all(host.root).filter(node => node.tag === 'table').length, 1)
  assert.equal(all(host.root).filter(node => node.tag === 'code').length, 1)
  assert.ok(all(host.root).some(node => String(node.props.class).includes('math-formula')))
  const buttons = all(host.root).filter(node => node.tag === 'button')
  const citationButtons = buttons.filter(node => !String(node.props?.class || '').includes('answer-code-copy'))
  assert.equal(citationButtons.length, 2)
  assert.equal(buttons.filter(node => String(node.props?.class || '').includes('answer-code-copy')).length, 1)
  citationButtons[0].props.onClick(); assert.equal(host.events[0].version_id, 17)
  host.state.contextKey = 'run2'; host.state.text = '不同来源[1]'; host.state.citations = [{ ...source, version_id: 18 }]; await nextTick()
  citationButtons[0].props.onClick(); assert.equal(host.events.length, 1, 'Stale citation handlers cannot cross scope')
})

test('reduced motion background and unmount cancel pending text work without dropping content', async t => {
  const host = await mount(t, { text: '尚未完全显现'.repeat(30) })
  assert.ok(host.frames.size)
  host.state.reduceMotion = true; await nextTick()
  assert.equal(text(host.root), host.state.text); assert.equal(host.frames.size, 0); assert.equal(animated(host.root).length, 0)
  host.state.reduceMotion = false; host.state.text += '追加'; await nextTick()
  document.visibilityState = 'hidden'; document.dispatchEvent(new Event('visibilitychange')); await nextTick()
  assert.equal(text(host.root), host.state.text); assert.equal(host.frames.size, 0)
  document.visibilityState = 'visible'; host.state.text += '卸载前'; await nextTick(); assert.ok(host.frames.size)
  host.unmount(); assert.equal(host.frames.size, 0)
})

test('CSS motion is a short Gaussian reveal and reduced-motion fallback is explicit', async () => {
  const source = await readFile(new URL('./src/features/conversation/AnswerContent.vue', import.meta.url), 'utf8')
  assert.match(source, /blur\(6px\)/); assert.match(source, /blur\(0(?:px)?\)/)
  assert.match(source, /90ms/); assert.match(source, /cubic-bezier\(\.215,\s*\.61,\s*\.355,\s*1\)/)
  assert.match(source, /prefers-reduced-motion/)
})
