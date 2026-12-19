import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'

const file = number => ({ number, version_id: 51, source_available: true, source_chunk_id: 'chunk-51',
  locator: { page: 2, preview_binding: { artifact_id: 9, generation: 3, knowledge_base_id: 7, source_sha256: 'a'.repeat(64) } } })
let component
async function load() {
  if (!component) {
    const { descriptor } = parse(await readFile(new URL('./src/features/conversation/InlineCitedAnswer.vue', import.meta.url), 'utf8'))
    const child = parse(await readFile(new URL('./src/features/conversation/AnswerContent.vue', import.meta.url), 'utf8')).descriptor
    const childCode = compileScript(child, { id: 'answer-content' }).content.replaceAll("from 'vue'", `from '${import.meta.resolve('vue')}'`)
      .replace("from '../../mathText'", `from '${new URL('./src/mathText.ts', import.meta.url).href}'`)
    const childUrl = `data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(childCode)).toString('base64')}`
    const code = compileScript(descriptor, { id: 'inline-citations', inlineTemplate: true }).content
      .replaceAll('from "vue"', `from '${import.meta.resolve('vue')}'`).replaceAll("from 'vue'", `from '${import.meta.resolve('vue')}'`)
      .replace("from './AnswerContent.vue'", `from '${childUrl}'`)
    component = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(code)).toString('base64')}`)).default
  }
  return component
}
class Element extends EventTarget {
  constructor(tag, text = '') { super(); this.tag = tag; this.text = text; this.children = []; this.props = {}; this.parent = null }
}
function all(node, tag) { return [node, ...node.children.flatMap(child => all(child, tag))].filter(child => !tag || child.tag === tag) }
function text(node) { return node.text + node.children.map(text).join('') }
async function mounted(t, props, second) {
  const subject = await load(), state = Vue.reactive(props), other = second && Vue.reactive(second), events = []
  const renderer = Vue.createRenderer({
    createElement: tag => new Element(tag), createText: value => new Element('#text', value), createComment: () => new Element('#comment'),
    setText: (node, value) => { node.text = value }, setElementText: (node, value) => { node.text = value; node.children = [] },
    patchProp(node, key, previous, value) { if (key.startsWith('on')) { if (previous) node.removeEventListener(key.slice(2).toLowerCase(), previous); if (value) node.addEventListener(key.slice(2).toLowerCase(), value) }; node.props[key] = value },
    insert(node, parent, anchor) { if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node), 1); node.parent = parent; const index = parent.children.indexOf(anchor); parent.children.splice(index < 0 ? parent.children.length : index, 0, node) },
    remove(node) { node.parent?.children.splice(node.parent.children.indexOf(node), 1); node.parent = null },
    parentNode: node => node.parent, nextSibling: node => node.parent?.children[node.parent.children.indexOf(node) + 1] || null,
  })
  const root = new Element('root')
  const app = renderer.createApp({ render: () => Vue.h('main', [Vue.h(subject, { ...state, onCitation: value => events.push({ scope: state.contextKey, value }) }),
    ...(other ? [Vue.h(subject, { ...other, onCitation: value => events.push({ scope: other.contextKey, value }) })] : [])]) })
  app.mount(root); t.after(() => app.unmount()); await Vue.nextTick()
  return { root, state, other, events, click: node => node.dispatchEvent(new Event('click', { cancelable: true })) }
}

test('compiled Vue answer renders safe paragraphs and links only closed bound markers with native keyboard buttons', async t => {
  const host = await mounted(t, { text: '<script>bad()</script> 首段[1]，重复【1】\n第二段 [9] [2', citations: [file(1)], contextKey: 'run1:task1' })
  assert.equal(all(host.root, 'p').length, 1, 'Consecutive text lines form one paragraph with preserved line break')
  assert.equal(all(host.root, 'script').length, 0)
  assert.match(text(host.root), /<script>bad\(\)<\/script>/)
  const buttons = all(host.root, 'button')
  assert.equal(buttons.length, 2)
  for (const button of buttons) {
    assert.equal(button.props.type, 'button', 'Native button supplies Enter/Space activation without a fake link role')
    assert.equal(button.props['aria-label'], '查看来源 1')
    host.click(button)
  }
  assert.equal(host.events.length, 2)
  assert.strictEqual(host.events[0].value, host.events[1].value)
  assert.ok(Object.isFrozen(host.events[0].value.locator.preview_binding))
  assert.throws(() => { host.events[0].value.locator.page = 99 }, TypeError)
  host.state.text += ']'
  await Vue.nextTick()
  assert.equal(all(host.root, 'button').length, 2, 'Closing an unknown marker does not fabricate a citation')
})

test('two task scopes each keep [1] bound to their own version and page, including repeated markers', async t => {
  const first = file(1), second = { ...file(1), version_id: 77, locator: { ...file(1).locator, page: 12 } }
  const host = await mounted(t, { text: '任务甲[1] 【1】', citations: [first], contextKey: 'r1:t1' },
    { text: '任务乙[1]', citations: [second], contextKey: 'r1:t2' })
  for (const button of all(host.root, 'button')) host.click(button)
  assert.deepEqual(host.events.map(event => [event.scope, event.value.version_id, event.value.locator.page]),
    [['r1:t1', 51, 2], ['r1:t1', 51, 2], ['r1:t2', 77, 12]])
  assert.strictEqual(host.events[0].value, host.events[1].value)
})

test('revoked/unbound/ambiguous references are plain text and late handlers cannot cross a changed scope', async t => {
  const host = await mounted(t, { text: '[1] [2] [3] [4]', citations: [file(1), { ...file(2), source_available: false },
    { ...file(3), locator: {}, source_chunk_id: '' }, { ...file(4), source_available: undefined }], contextKey: 'r1:t1' })
  assert.equal(all(host.root, 'button').length, 1)
  const stale = all(host.root, 'button')[0]
  host.state.citations = [{ ...file(1), source_available: false }]
  await Vue.nextTick(); host.click(stale)
  assert.equal(host.events.length, 0)
  assert.equal(all(host.root, 'button').length, 0)
  host.state.contextKey = 'r2:t1'
  host.state.citations = [{ ...file(1), version_id: 88 }]
  await Vue.nextTick(); host.click(stale)
  assert.equal(host.events.length, 0)
  host.click(all(host.root, 'button')[0])
  assert.equal(host.events[0].value.version_id, 88)
  host.state.citations = [{ ...file(1), version_id: 99 }]
  await Vue.nextTick()
  assert.equal(all(host.root, 'button').length, 0, 'Same scope and number cannot silently change binding')
  host.state.citations = []; await Vue.nextTick()
  host.state.citations = [{ ...file(1), version_id: 88 }]; await Vue.nextTick()
  assert.equal(all(host.root, 'button').length, 0, 'Ambiguity remains fail-closed for the task lifetime')
})

test('live partial marker becomes a link only when closed; historical and live share the same immutable binding', async t => {
  const host = await mounted(t, { text: '流式[', citations: [file(1)], historical: false, contextKey: 'r1:t1' })
  assert.equal(all(host.root, 'button').length, 0)
  host.state.text = '流式[1'; await Vue.nextTick()
  assert.equal(all(host.root, 'button').length, 0)
  host.state.text = '流式[1]'; await Vue.nextTick()
  host.click(all(host.root, 'button')[0])
  const bound = host.events[0].value
  host.state.historical = true; await Vue.nextTick()
  host.click(all(host.root, 'button')[0])
  assert.strictEqual(host.events[1].value, bound)
  host.state.contextKey = 'r1:t2'
  host.state.citations = [file(1), { ...file(1), locator: { ...file(1).locator, page: 3 } }]
  await Vue.nextTick()
  assert.equal(all(host.root, 'button').length, 0)
})

test('web markers use only safe URLs and never emit a file-preview event', async t => {
  const host = await mounted(t, { text: '[1] [2] 【3】', citations: [
    { number: 1, kind: 'web', title: 'Web', url: 'https://example.com/page' },
    { number: 2, kind: 'web', title: 'Unsafe', url: 'javascript:alert(1)' },
    { number: 3, kind: 'web', title: 'Credentials', url: 'https://secret@example.com/' }], contextKey: 'web' })
  assert.equal(all(host.root, 'button').length, 0)
  const links = all(host.root, 'a')
  assert.equal(links.length, 1)
  assert.equal(links[0].props.href, 'https://example.com/page')
  assert.equal(links[0].props.rel, 'noopener noreferrer nofollow')
  assert.equal(host.click(links[0]), true)
  assert.equal(host.events.length, 0)
  host.state.contextKey = 'new-web'; host.state.citations = []; await Vue.nextTick()
  assert.equal(host.click(links[0]), false, 'Old detached web handlers prevent stale navigation')
})

test('context and citations update coherently regardless of parent prop insertion order', async t => {
  const host = await mounted(t, { contextKey: 'run1:task1', text: '[1]', citations: [file(1)] })
  const old = all(host.root, 'button')[0]
  host.state.contextKey = 'run2:task1'
  host.state.citations = [{ ...file(1), version_id: 88 }]
  await Vue.nextTick()
  host.click(old)
  assert.equal(host.events.length, 0)
  assert.equal(all(host.root, 'button').length, 1)
  host.click(all(host.root, 'button')[0])
  assert.equal(host.events[0].value.version_id, 88)
})


test('rich answer preserves bound citations in headings lists tables and inert hostile markup across history reopen', async t => {
  const source = file(1)
  const markdown = '## 标题[1]\n\n**重点【1】**与*说明*\n\n- 条目[1]\n\n| 来源 | 结论 |\n| --- | --- |\n| [1] | 支持 |\n\n<script>alert(1)</script> <img src=x onerror=evil()> [链接](javascript:evil())'
  const host = await mounted(t, { text: markdown, citations: [source], historical: false, contextKey: 'run:task' })
  for (const tag of ['h2', 'strong', 'em', 'ul', 'table']) assert.equal(all(host.root, tag).length, 1)
  assert.equal(all(host.root, 'script').length, 0); assert.equal(all(host.root, 'img').length, 0); assert.equal(all(host.root, 'a').length, 0)
  const buttons = all(host.root, 'button'); assert.equal(buttons.length, 4)
  buttons.forEach(host.click); assert.equal(host.events.length, 4)
  assert.ok(host.events.every(event => event.value.version_id === 51 && event.value.locator.page === 2))
  host.state.text = ''; host.state.contextKey = 'other'; host.state.citations = []; await Vue.nextTick()
  host.state.text = markdown; host.state.contextKey = 'run:task:history'; host.state.citations = [source]; host.state.historical = true; await Vue.nextTick()
  assert.equal(all(host.root, 'table').length, 1); host.click(all(host.root, 'button')[0]); assert.equal(host.events.at(-1).value.version_id, 51)
  host.state.text = '**x**'.repeat(30000) + '完整末尾'; await Vue.nextTick()
  assert.match(text(host.root), /完整末尾/); assert.equal(all(host.root, 'strong').length, 0)
})
