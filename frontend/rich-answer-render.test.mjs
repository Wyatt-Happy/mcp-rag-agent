import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, parse } from '@vue/compiler-sfc'
import { createRenderer, createSSRApp, h, nextTick, reactive } from 'vue'
import { renderToString } from 'vue/server-renderer'

const modules = new Map()
async function load(path) {
  const url = new URL(path, import.meta.url)
  if (modules.has(url.href)) return modules.get(url.href)
  const { descriptor } = parse(await readFile(url, 'utf8'), { filename: url.pathname })
  let code = compileScript(descriptor, { id: 'answer-review', inlineTemplate: true }).content
  for (const match of [...code.matchAll(/from ['"]([^'"]+)['"]/g)]) {
    const source = match[1]
    const resolved = source.endsWith('.vue') ? await load(new URL(source, url).href)
      : source.startsWith('.') ? new URL(/\.[a-z]+$/i.test(source) ? source : `${source}.ts`, url).href : import.meta.resolve(source)
    code = code.replaceAll(`from '${source}'`, `from '${resolved}'`).replaceAll(`from "${source}"`, `from '${resolved}'`)
  }
  const module = `data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(code)).toString('base64')}`
  modules.set(url.href, module)
  return module
}
async function component(name) { return (await import(await load(`./src/features/conversation/${name}.vue`))).default }
async function render(name, props) { return renderToString(createSSRApp({ render: () => h(name, props) })) }
const citation = { number: 1, version_id: 17, source_available: true, source_chunk_id: 'c17', locator: { section: 'S' } }
const props = text => ({ text, active: false, contextKey: 'r8:t1', historical: true, citations: [citation] })
test('stream completion and reopened history render the same rich content and native citation button', async () => {
  const Stream = await component('StreamedAnswerText'), Answer = await component('InlineCitedAnswer')
  const text = '## 摘要\n\n**重点**[1]\n\n| 文件 | 结论 |\n| --- | --- |\n| 资料 | 支持【1】 |'
  const stream = await render(Stream, props(text)), history = await render(Answer, props(text))
  for (const html of [stream, history]) {
    assert.match(html, /<h2>摘要<\/h2>/); assert.match(html, /<table>/); assert.match(html, /<strong>重点<\/strong>/)
    assert.equal((html.match(/aria-label="查看来源 1"/g) || []).length, 2)
    assert.doesNotMatch(html, /citation-file|href="#citation/)
  }
  const inner = html => {
    const start = html.indexOf('<div class="answer-content">'); let depth = 0
    for (const match of html.slice(start).matchAll(/<div\b[^>]*>|<\/div>/g)) {
      depth += match[0].startsWith('</') ? -1 : 1
      if (!depth) return html.slice(start, start + match.index + match[0].length)
    }
    assert.fail('Balanced rich answer root required')
  }
  assert.equal(inner(stream), inner(history), 'Stream and history share exact rich content')
})
test('rendered hostile HTML URLs and unfinished markup remain inert text', async () => {
  const Stream = await component('StreamedAnswerText')
  const html = await render(Stream, props('<script>bad()</script>\n<img src=x onerror=evil()>\n[打开](javascript:evil())\n![图片](https://outside.invalid/a)\n未完 **中文 [99]'))
  assert.doesNotMatch(html, /<(script|img)\b|href="javascript:|src="https:/)
  assert.match(html, /&lt;script&gt;/); assert.match(html, /未完 \*\*中文 \[99\]/)
})

test('new answers and reopened history render complete formulas with source buttons', async () => {
  const Stream = await component('StreamedAnswerText'), Answer = await component('InlineCitedAnswer')
  const text = '安全压力 $P_s$：\n\n$$P_s=\\frac{P_f}{SF}$$\n\n[1]\n\n$$SF=\\begin{cases}1.39&\\text{立即响应}\\\\1&\\text{计划响应}\\end{cases}$$'
  for (const html of [await render(Stream, props(text)), await render(Answer, props(text))]) {
    assert.match(html, /class="katex/)
    assert.match(html, /<mfrac>/)
    assert.match(html, /立即响应/)
    assert.match(html, /aria-label="查看来源 1"/)
  }
})

test('untrusted and incomplete formula input stays safe and readable', async () => {
  const Answer = await component('InlineCitedAnswer')
  const html = await render(Answer, props('$$\\href{javascript:alert(1)}{x}$$\n\n$\\includegraphics{https://outside.invalid/a}$\n\n未完 $P=\\frac{a}'))
  assert.doesNotMatch(html, /<a\b|<img\b|href="javascript:|src="https:/)
  assert.match(html, /未完/)
  assert.match(html, /P=\\frac/)
})

test('formula budget covers the whole answer and retained tail stays inert', async () => {
  const Answer = await component('InlineCitedAnswer')
  const text = Array.from({ length: 160 }, (_, index) => `$x_{${index}}$`).join(' ') + ' LAST_TEXT [1]'
  const html = await render(Answer, props(text))
  assert.equal((html.match(/class="katex"/g) || []).length, 128)
  assert.match(html, /LAST_TEXT/)
  assert.match(html, /\$x_\{159\}\$/)
  assert.equal((html.match(/aria-label="查看来源 1"/g) || []).length, 1)
})

test('complete math owns citation-like brackets and malformed math safely exposes source', async () => {
  const Answer = await component('InlineCitedAnswer')
  const html = await render(Answer, props('$x=[1]$ [1]\n\n$$\\frac{1}{} + \\unknowncommand$$'))
  assert.equal((html.match(/aria-label="查看来源 1"/g) || []).length, 1)
  assert.match(html, /暂未排版/)
  assert.doesNotMatch(html, /<script\b|<a\b|<img\b/)
})

test('paced paragraph and list tails remain inside one Markdown flow before and after settling', async t => {
  const saved = Object.fromEntries(['window', 'document', 'requestAnimationFrame', 'cancelAnimationFrame'].map(key => [key, globalThis[key]]))
  const frames = new Map(); let sequence = 0, now = 1000
  globalThis.window = { matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) }
  globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} }
  globalThis.requestAnimationFrame = fn => { frames.set(++sequence, fn); return sequence }
  globalThis.cancelAnimationFrame = id => frames.delete(id)
  const node = (tag, text = '') => ({ tag, text, children: [], parent: null, props: {} })
  const renderer = createRenderer({
    createElement: tag => node(tag), createText: text => node('#text', text), createComment: () => node('#comment'),
    setText: (n, text) => { n.text = text }, setElementText: (n, text) => { n.text = text; n.children = [] },
    patchProp: (n, key, old, value) => { n.props[key] = value },
    insert(n, parent, anchor) { if (n.parent) n.parent.children.splice(n.parent.children.indexOf(n), 1); n.parent = parent; const i = parent.children.indexOf(anchor); parent.children.splice(i < 0 ? parent.children.length : i, 0, n) },
    remove(n) { n.parent?.children.splice(n.parent.children.indexOf(n), 1); n.parent = null },
    parentNode: n => n.parent, nextSibling: n => n.parent?.children[n.parent.children.indexOf(n) + 1] || null,
  })
  const all = n => [n, ...n.children.flatMap(all)]
  const text = n => n.text + n.children.map(text).join('')
  const state = reactive({ ...props('开头'), active: true }), Stream = await component('StreamedAnswerText')
  const root = node('root'), app = renderer.createApp({ render: () => h(Stream, state) })
  app.mount(root)
  t.after(() => { app.unmount(); Object.assign(globalThis, saved) })
  async function frame() {
    now += 100; const pending = [...frames.values()]; frames.clear()
    pending.forEach(fn => fn(now)); await nextTick()
    const content = all(root).find(n => n.props.class === 'answer-content')
    assert.equal(text(root), text(content), 'Every visible character must already belong to the rich-content block')
    assert.equal(all(root).filter(n => n.props.class === 'streamed-answer-grapheme').length, 0)
  }
  for (const suffix of ['后续[1]', '\n\n第二段追加', '\n\n- 第一项后续', '\n- 第二项']) {
    state.text += suffix; await nextTick()
    for (let i = 0; i < 35 && frames.size; i++) await frame()
    assert.equal(frames.size, 0, 'Finite catch-up must settle')
  }
  assert.deepEqual(all(root).filter(n => n.tag === 'p').map(text), ['开头后续[1]', '第二段追加'])
  assert.deepEqual(all(root).filter(n => n.tag === 'li').map(text), ['第一项后续', '第二项'])
  assert.equal(all(root).filter(n => n.tag === 'button').length, 1)
  const before = text(root); state.active = false; await nextTick(); await frame(); assert.equal(text(root), before)
  state.reduceMotion = true; state.text += '立即'; await nextTick(); assert.ok(text(root).endsWith('立即'))
  state.contextKey = 'new:task'; state.text = '新任务'; await nextTick(); assert.equal(text(root), '新任务')
})
