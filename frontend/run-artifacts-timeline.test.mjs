import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, parse } from '@vue/compiler-sfc'
import { createRenderer, getCurrentInstance, h, nextTick, reactive } from 'vue'
import { vnodeNodes, vnodeText } from './tests/app-fixture.mjs'
import {
  isBusinessRefreshEvent,
  isBusinessToolEvent,
  isConversationActivityEvent,
  isConversationReasoningEvent,
  isConversationRunArtifacts,
  normalizeRunArtifacts,
  partitionTurnArtifacts,
  businessToolToActivity,
  businessRefreshToActivity,
} from './src/features/conversation/conversationArtifacts.ts'

const file = new URL('./src/features/conversation/ConversationRunArtifacts.vue', import.meta.url)
const { descriptor } = parse(await readFile(file, 'utf8'), { filename: file.pathname })
const source = compileScript(descriptor, { id: 'timeline-test', inlineTemplate: true }).content
  .replace(/^import (\w+) from ['"].+\.vue['"]\s*;?$/gm, (_, binding) => `const ${binding} = {}`)
  .replace(/^import ['"][^'"]*\.css['"]\s*;?$/gm, '')
  .replace(/from (['"])([^'"]+)\1/g, (_, quote, path) => {
    const specifier = path.startsWith('.')
      ? new URL(/\.[a-z]+$/i.test(path) ? path : `${path}.ts`, file).href : import.meta.resolve(path)
    return `from '${specifier}'`
  })
const Timeline = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source)).toString('base64')}`)).default
const elementHasClass = (node, name) => String(node.props?.class ?? '').split(/\s+/).includes(name)

async function mount(t, extra = {}) {
  t.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  globalThis.window = {
    setTimeout: globalThis.setTimeout,
    clearTimeout: globalThis.clearTimeout,
    setInterval: globalThis.setInterval,
    clearInterval: globalThis.clearInterval,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  }
  const props = reactive({
    steps: [], comparison: null, tasks: [], runStatus: 'running', hasAnswer: false,
    reduceMotion: false, initiallyExpanded: false, ...extra,
  })
  const renderer = createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  let tree
  const observedTimeline = {
    ...Timeline,
    setup(props, context) {
      const instance = getCurrentInstance()
      const render = Timeline.setup(props, context)
      return () => {
        tree = render(instance.proxy, [])
        return null
      }
    },
  }
  const app = renderer.createApp({ render: () => h(observedTimeline, props) })
  t.after(() => {
    app.unmount()
    if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow)
    else delete globalThis.window
  })
  app.mount({})
  await nextTick()
  return {
    props,
    unmount: () => app.unmount(),
    nodes: () => vnodeNodes(tree),
    text: () => vnodeText(tree),
    async tick(ms) {
      t.mock.timers.tick(ms)
      await nextTick()
    },
  }
}

const started = (step_id, task_id) => ({ step_id, status: 'started', elapsed_ms: 0, task_id })
const finished = (step_id, elapsed_ms, task_id) => ({ step_id, status: 'completed', elapsed_ms, task_id })
const findClass = (view, name) => view.nodes().find(node => elementHasClass(node, name))

function assertExpanded(view, expanded) {
  const header = findClass(view, 'timeline-header')
  const panel = findClass(view, 'timeline-panel')
  assert.equal(header?.type, 'button')
  assert.ok(panel?.props.id)
  assert.equal(header.props['aria-controls'], panel.props.id)
  assert.equal(header.props['aria-expanded'], expanded)
  assert.equal(panel.props['aria-hidden'], !expanded)
  assert.equal(Boolean(panel.props.inert), !expanded)
}

async function toggle(view) {
  findClass(view, 'timeline-header').props.onClick()
  await nextTick()
}

test('real stages open the timeline and first answer hands off after 450ms', async t => {
  const view = await mount(t)
  assert.equal(findClass(view, 'timeline-header'), undefined)
  view.props.steps = [started('retrieval')]
  await nextTick()
  assertExpanded(view, true)
  assert.match(view.text(), /检索资料/)
  view.props.steps = [finished('retrieval', 1200), started('answer_generation')]
  view.props.runStatus = 'answering'
  view.props.hasAnswer = true
  await nextTick()
  await view.tick(449)
  assertExpanded(view, true)
  await view.tick(1)
  assertExpanded(view, false)

  view.props.steps = [finished('retrieval', 1200), finished('answer_generation', 300)]
  view.props.runStatus = 'completed'
  await nextTick()
  assert.match(view.text(), /已完成\s*2\s*个步骤/)
  assert.match(view.text(), /1\.5\s*秒/)
  assert.doesNotMatch(view.text(), /已思考|模型深度思考|展开完整思考/)
})

test('a long silent generation shows observed wait, not the frozen completed-step sum', async t => {
  let now = 4000
  t.mock.method(performance, 'now', () => now)
  const view = await mount(t, {
    steps: [finished('retrieval', 17800), started('answer_generation')],
  })
  const duration = () => vnodeText(findClass(view, 'timeline-duration'))
  assert.match(duration(), /本次等待\s*0\s*秒/)
  // A throttled tab may receive only one tick in 139 seconds.
  now += 139000
  await view.tick(1000)
  assert.match(duration(), /本次等待\s*139\s*秒/)
  assert.match(view.text(), /正在生成回答/)
  view.props.runStatus = 'answering'
  view.props.hasAnswer = true
  await nextTick()
  now += 1000
  await view.tick(1000)
  assert.match(duration(), /本次用时\s*140\s*秒/)
  view.props.steps = [finished('retrieval', 17800), finished('answer_generation', 121200)]
  view.props.runStatus = 'completed'
  await nextTick()
  assert.match(duration(), /步骤累计\s*139\.0\s*秒/)
  const reads = performance.now.mock.callCount()
  await view.tick(5000)
  assert.equal(performance.now.mock.callCount(), reads)
})

test('a paused or historical trace never ticks, and rejoining measures only the new wait', async t => {
  let now = 1000
  t.mock.method(performance, 'now', () => now)
  const view = await mount(t, { steps: [finished('intent', 17800), started('retrieval')] })
  for (const state of ['disconnected', 'unknown', 'awaiting_input', 'failed', 'cancelled']) {
    view.props.runStatus = state
    await nextTick()
    assert.doesNotMatch(view.text(), /本次等待|本次用时/)
    const reads = performance.now.mock.callCount()
    now += 50000
    await view.tick(3000)
    assert.equal(performance.now.mock.callCount(), reads)
    view.props.runStatus = 'running'
    await nextTick()
    now += 2000
    await view.tick(2000)
    assert.match(view.text(), /本次等待\s*2\s*秒/)
  }
  view.props.historical = true
  await nextTick()
  assert.match(view.text(), /步骤累计\s*17\.8\s*秒/)
  const reads = performance.now.mock.callCount()
  await view.tick(5000)
  assert.equal(performance.now.mock.callCount(), reads)
})

test('manual reopen pins the panel through answer handoff and reduced motion skips the delay', async t => {
  const view = await mount(t, { steps: [started('answer_generation')], reduceMotion: true })
  assertExpanded(view, true)
  view.props.hasAnswer = true
  await nextTick()
  assertExpanded(view, false)
  await toggle(view)
  assertExpanded(view, true)
  view.props.steps = [finished('answer_generation', 1000)]
  view.props.runStatus = 'completed'
  await nextTick()
  await view.tick(450)
  assertExpanded(view, true)
})

test('explicit reasoning is a separate panel and its done event starts the 450ms handoff', async t => {
  const step = { step_id: 'answer_generation', status: 'started', elapsed_ms: 0, reasoning: '<script>实际思考</script>', reasoningStatus: 'streaming' }
  const view = await mount(t, { steps: [step] })
  assertExpanded(view, true)
  assert.match(view.text(), /正在深度思考/)
  assert.ok(view.nodes().some(node => node.props?.text === step.reasoning && node.props?.compact === true))
  view.props.steps = [{ ...step, reasoningStatus: 'done', reasoningElapsedMs: 590 }]
  await nextTick()
  await view.tick(449)
  assertExpanded(view, true)
  await view.tick(1)
  assertExpanded(view, false)
  assert.match(view.text(), /思考用时 0\.6 秒/)
})

test('a historical interrupted timeline starts collapsed and defers fetching text until expansion', async t => {
  let loads = 0
  const view = await mount(t, { steps: [{ ...started('answer_generation'), status: 'cancelled' }],
    runStatus: 'cancelled', historical: true, reasoningDeferred: true, onLoadReasoning: () => { loads += 1 } })
  assertExpanded(view, false)
  assert.equal(loads, 0)
  await toggle(view)
  assertExpanded(view, true)
  assert.equal(loads, 1)
})

test('thinking frames require exact fields and UTF-8 framing while snapshots preserve complete reasoning', () => {
  const delta = { step_id: 'answer_generation', status: 'delta', text: '😀', task_id: 4 }
  assert.equal(isConversationReasoningEvent(delta), true)
  assert.equal(isConversationReasoningEvent({ ...delta, text: '😀'.repeat(4097) }), false)
  assert.equal(isConversationReasoningEvent({ ...delta, step_id: 'intent' }), false)
  assert.equal(isConversationReasoningEvent({ ...delta, elapsed_ms: 0 }), false)
  assert.equal(isConversationReasoningEvent({ ...delta, task_id: 5 }), true)
  assert.equal(isConversationReasoningEvent({ ...delta, task_id: 32768 }), false)
  assert.equal(isConversationReasoningEvent({ step_id: 'answer_generation', status: 'done', elapsed_ms: 0 }), true)
  const step = { step_id: 'answer_generation', status: 'completed', elapsed_ms: 10,
    reasoning: '思考', reasoning_status: 'done', reasoning_elapsed_ms: 4 }
  const snapshot = { steps: [step], comparison: null, reasoning_deferred: false }
  assert.equal(isConversationRunArtifacts(snapshot), true)
  assert.equal(normalizeRunArtifacts(snapshot).steps[0].reasoningElapsedMs, 4)
  assert.equal(isConversationRunArtifacts({ ...snapshot, steps: [step, step] }), false)
  assert.equal(isConversationRunArtifacts({ ...snapshot, steps: [{ ...step, reasoning_status: 'streaming' }] }), false)
  assert.equal(isConversationRunArtifacts({ ...snapshot, reasoning_deferred: true }), false)
  assert.equal(isConversationRunArtifacts({ ...snapshot, steps: [{ ...step, reasoning: '😀'.repeat(100000) }] }), true)
  assert.equal(isConversationRunArtifacts({ ...snapshot, steps: [{ ...step, reasoning: '' }] }), false)
})

test('leaving an active conversation disposes the timer even before generation ends', async t => {
  const clock = t.mock.method(performance, 'now', () => 3000)
  const view = await mount(t, { steps: [started('answer_generation')] })
  await view.tick(1000)
  view.unmount()
  const reads = clock.mock.callCount()
  await view.tick(5000)
  assert.equal(clock.mock.callCount(), reads)
})

test('manual reopen before the first answer suppresses automatic collapse', async t => {
  const view = await mount(t, { steps: [started('answer_generation')] })
  await toggle(view)
  assertExpanded(view, false)
  await toggle(view)
  assertExpanded(view, true)
  view.props.hasAnswer = true
  await nextTick()
  await view.tick(450)
  assertExpanded(view, true)
})

test('a cancelled generation reopens the stopped stage and detaches any handoff', async t => {
  const view = await mount(t, { steps: [started('answer_generation')] })
  view.props.hasAnswer = true
  await nextTick()
  view.props.steps = [{ ...started('answer_generation'), status: 'cancelled' }]
  view.props.runStatus = 'cancelled'
  await nextTick()
  await view.tick(450)
  assertExpanded(view, true)
  assert.match(view.text(), /中止|停止|取消/)
})

test('multiple tasks group by actual title and fold completed work', async t => {
  const task = (task_id, title, status) => ({
    task_id, title, status, question: title, intent: 'retrieve',
    ...(status === 'completed' ? { answer: '实际回答', citations: [], message_id: task_id } : {}),
  })
  const view = await mount(t, {
    tasks: [task(1, '检查监视阀室', 'completed'), task(2, '核对报告', 'running')],
    steps: [finished('retrieval', 800, 1), started('retrieval', 2)],
  })
  const groupButton = title => view.nodes().find(node => node.type === 'button'
    && node.props?.['aria-expanded'] !== undefined && vnodeText(node).includes(title))
  assertExpanded(view, true)
  assert.equal(groupButton('检查监视阀室')?.props['aria-expanded'], false)
  assert.equal(groupButton('核对报告')?.props['aria-expanded'], true)
  groupButton('检查监视阀室').props.onClick()
  await nextTick()
  assert.equal(groupButton('检查监视阀室').props['aria-expanded'], true)
})

const report = (seq, extra = {}) => ({ action_id: `report:${seq}`, kind: 'narration', role: 'orchestrator',
  label: `阶段-${seq}`, status: 'completed', ...extra })

function assertInline(view) {
  assert.equal(findClass(view, 'timeline-header'), undefined)
  const shell = findClass(view, 'timeline-inline-shell')
  assert.ok(shell?.props.id)
  assert.equal(shell.props['data-expanded'], true)
  assert.equal(shell.props['aria-hidden'], undefined)
  assert.equal(Boolean(shell.props.inert), false)
  assert.ok(findClass(view, 'stream-narrator'))
}

function assertProcessCollapsed(view, collapsed) {
  const shell = findClass(view, 'run-artifacts-process-shell')
  assert.equal(findClass(view, 'run-artifacts').props['data-process-collapsed'], collapsed)
  assert.equal(shell.props['data-collapsed'], collapsed)
  assert.equal(shell.props['aria-hidden'], collapsed)
  assert.equal(Boolean(shell.props.inert), collapsed)
}

function assertGroup(view, expanded, name = 'stream-action-group') {
  const nodes = vnodeNodes(findClass(view, name))
  const button = nodes.find(node => elementHasClass(node, 'stream-action-group-toggle'))
  const panel = nodes.find(node => elementHasClass(node, 'stream-action-group-grid'))
  assert.equal(button?.type, 'button')
  assert.ok(panel?.props.id)
  assert.equal(button.props['aria-controls'], panel.props.id)
  assert.equal(button.props['aria-expanded'], expanded)
  assert.equal(panel.props['data-open'], expanded)
  assert.equal(panel.props['aria-hidden'], !expanded)
  assert.equal(Boolean(panel.props.inert), !expanded)
  return button
}

test('business only intent uses a completed MCP receipt, never a narrator, an unrelated task or mixed sources', async t => {
  const receipt = businessToolToActivity({ task_id: 1, tool: 'assets.lookup', status: 'ok' }, 5)
  const direct = { ...finished('intent', 12), result: 'direct' }
  const view = await mount(t, { steps: [direct], activities: [report(4, { role: 'mcp', task_id: 1 })] })
  assert.match(view.text(), /直接回答/)
  view.props.activities.push(receipt)
  await nextTick()
  assert.match(view.text(), /查询业务/)
  assert.doesNotMatch(view.text(), /直接回答/)
  view.props.historical = true
  view.props.steps = [{ ...direct, result: 'retrieve' }]
  await nextTick()
  assert.match(view.text(), /查询业务/)
  view.props.steps.push(finished('retrieval', 100, 1))
  await nextTick()
  assert.match(view.text(), /需要检索资料/)
  view.props.steps = [direct]
  view.props.citations = [{ version_id: 3 }]
  await nextTick()
  assert.match(view.text(), /直接回答/)
  view.props.citations = []
  view.props.steps = [{ ...direct, task_id: 2 }]
  await nextTick()
  assert.match(view.text(), /直接回答/)
  view.props.steps = [direct]
  view.props.activities = [{ ...receipt, status: 'failed' }]
  await nextTick()
  assert.match(view.text(), /直接回答/)
  view.props.activities = []
  await nextTick()
  assert.match(view.text(), /直接回答/)
})

test('each task keeps its tool events and reports in order, separate from global progress', async t => {
  const view = await mount(t, {
    tasks: [{ task_id: 1, title: '第一项', status: 'completed' }, { task_id: 2, title: '第二项', status: 'completed' }],
    activities: [report(2, { task_id: 2 }), report(3),
      businessToolToActivity({ task_id: 1, tool: 'assets.lookup', status: 'ok' }, 4),
      report(5, { task_id: 1, status: 'degraded', role: 'verify' })],
  })
  assertInline(view)
  assertGroup(view, true)
  const streams = () => view.nodes().filter(node => elementHasClass(node, 'stream-activities'))
  assert.equal(streams().length, 3)
  assert.equal(vnodeText(streams()[0]).trim(), '阶段-3')
  assert.match(vnodeText(streams()[1]), /assets\.lookup.*阶段-5/s)
  assert.doesNotMatch(vnodeText(streams()[1]), /阶段-[23]/)
  assert.equal(vnodeText(streams()[2]).trim(), '阶段-2')
  assert.match(view.text(), /业务查询 · 已完成/)
  assert.doesNotMatch(view.text(), /查资料 · 已完成/)
  assert.equal(view.nodes().filter(node => elementHasClass(node, 'stream-narrator')).length, 3)
  view.props.hasAnswer = true
  view.props.runStatus = 'completed'
  await nextTick()
  await view.tick(5000)
  assertInline(view)
  assert.match(vnodeText(findClass(view, 'ws-sr-only')), /已完成.*3 条阶段汇报/)
  assertGroup(view, false).props.onClick()
  await nextTick()
  assertGroup(view, true)
  const tasks = () => view.nodes().filter(node => elementHasClass(node, 'timeline-task-toggle'))
  tasks()[0].props.onClick()
  view.props.activities.push(report(6))
  await nextTick()
  assert.deepEqual(tasks().map(node => node.props['aria-expanded']), [false, true])
  assert.match(vnodeText(streams()[0]), /阶段-3.*阶段-6/s)
  assert.doesNotMatch(vnodeText(streams()[1]), /阶段-6/)
  assert.equal(vnodeText(streams()[2]).trim(), '阶段-2')
  tasks()[0].props.onClick()
  await nextTick()
  assert.deepEqual(tasks().map(node => node.props['aria-expanded']), [true, true])
  assertGroup(view, true)
})

test('each task title appears separately from the report and model details stay collapsed', async t => {
  const view = await mount(t, {
    activities: [report(2, { task_id: 1, label: '第 1 项，已核验 2 段可引用的原文。', role: 'document' })],
    tasks: [{ task_id: 1, title: '核对交接要求', status: 'running' }, { task_id: 2, title: '汇总', status: 'pending' }],
    steps: [{ ...started('answer_generation'), task_id: 1, reasoning: 'private', reasoningStatus: 'streaming' }],
  })
  assert.match(view.text(), /核对交接要求/)
  assert.equal(vnodeText(findClass(view, 'stream-narrator')).trim(), '已核验 2 段可引用的原文。')
  assert.doesNotMatch(view.text(), /第 1 项，/)
  assert.match(view.text(), /查资料 · 进行中/)
  const detail = view.nodes().find(node => elementHasClass(node, 'timeline-step-row'))
  assert.equal(detail.props['aria-expanded'], false)
})

test('successful single answers fold narration and retain tool activity, incomplete ones stay open', async t => {
  const receipt = businessToolToActivity({ task_id: 1, tool: 'assets.lookup', status: 'ok' }, 2)
  const view = await mount(t, { historical: true, runStatus: 'completed', hasAnswer: true, reduceMotion: true,
    processCollapsed: true,
    activities: [report(1, { task_id: 1 }), receipt, report(3, { task_id: 1, role: 'verify' }),
      report(4, { task_id: 1 })] })
  assertProcessCollapsed(view, true)
  assert.match(view.text(), /已完成 · 1 项/)
  // The turn now owns the fold. Reopening must recover all reports, in order.
  view.props.processCollapsed = false
  await nextTick()
  assertProcessCollapsed(view, false)
  assertInline(view)
  assertGroup(view, false)
  assert.match(view.text(), /assets\.lookup.*阶段-3/s)
  assert.match(view.text(), /阶段-1.*assets\.lookup.*阶段-3.*阶段-4/s)
  view.props.hasAnswer = false
  await nextTick()
  assertInline(view)
  assertProcessCollapsed(view, false)
  assert.match(view.text(), /阶段-1.*assets\.lookup.*阶段-3.*阶段-4/s)
  view.props.hasAnswer = true
  view.props.steps = [{ ...finished('web_search', 12, 1), result: 'failed' }]
  await nextTick()
  assertInline(view)
  assertGroup(view, true, 'stream-step-group')
  assert.match(view.text(), /未取得网页结果/)
  view.props.steps = [{ ...finished('web_search', 12, 1), result: 'ok' }]
  view.props.processCollapsed = true
  await nextTick()
  assertProcessCollapsed(view, true)
  // A completed section inside a longer answer still needs its own reports.
  view.props.tasks = [{ task_id: 1, title: '第一项', status: 'completed' }]
  view.props.processCollapsed = false
  await nextTick()
  assertInline(view)
  assertProcessCollapsed(view, false)
  view.props.tasks = []
  view.props.processCollapsed = true
  await nextTick()
  assertProcessCollapsed(view, true)
  view.props.activities.push(report(5, { task_id: 1, status: 'degraded' }))
  view.props.processCollapsed = false
  await nextTick()
  assertInline(view)
  assertProcessCollapsed(view, false)
  assert.match(view.text(), /阶段-1.*阶段-5/s)
})

test('a late report cancels the ordinary handoff timer and stays visible on replay', async t => {
  const view = await mount(t, { steps: [started('answer_generation')] })
  view.props.hasAnswer = true
  await nextTick()
  await view.tick(300)
  view.props.activities = [report(7)]
  await nextTick()
  await view.tick(1000)
  assertInline(view)
  assert.equal(findClass(view, 'stream-activities').props['aria-live'], 'polite')
  assertGroup(view, true, 'stream-step-group')
  for (const [status, phase, label] of [
    ['disconnected', 'paused', '已暂停，等待恢复'],
    ['awaiting_input', 'paused', '等待补充信息'],
    ['cancelled', 'cancelled', '已中止，停在当前步骤'],
    ['failed', 'failed', '未完成，停在当前步骤'],
  ]) {
    view.props.runStatus = status
    await nextTick()
    assertInline(view)
    assertProcessCollapsed(view, false)
    const badge = findClass(view, 'stream-interrupted-badge')
    assert.equal(badge.props.role, 'status')
    assert.equal(badge.props['data-state'], phase)
    assert.equal(vnodeText(badge).trim(), label)
    assert.equal(vnodeText(findClass(view, 'stream-narrator')), '阶段-7')
  }
  view.props.runStatus = 'completed'
  view.props.historical = true
  view.props.reduceMotion = true
  view.props.steps = [finished('answer_generation', 1000)]
  await nextTick()
  assertInline(view)
  assert.equal(findClass(view, 'stream-interrupted-badge'), undefined)
  assert.equal(findClass(view, 'stream-activities').props['aria-live'], 'off')
  assert.equal(vnodeText(findClass(view, 'stream-narrator')), '阶段-7')
  assertGroup(view, false, 'stream-step-group')
})

test('replay keeps public labels inline and fetches details only when a tool group opens', async t => {
  let loads = 0
  const view = await mount(t, { historical: true, runStatus: 'completed', reduceMotion: true,
    reasoningDeferred: true, onLoadReasoning: () => { loads += 1 },
    activities: [report(1, { label: '<b>进度</b>', reasoning: '私密思维' }),
      businessToolToActivity({ task_id: 1, tool: 'assets.lookup', status: 'ok' }, 2)] })
  assertInline(view)
  assert.match(view.text(), /<b>进度<\/b>/)
  assert.doesNotMatch(view.text(), /私密思维/)
  assert.equal(view.nodes().some(node => node.type === 'b'), false)
  assert.equal(loads, 0)
  assertGroup(view, false).props.onClick()
  await nextTick()
  assert.equal(loads, 1)
  assert.match(view.text(), /assets\.lookup/)
  assert.doesNotMatch(view.text(), /私密思维/)
  assert.equal(view.nodes().some(node => node.type === 'b'), false)
  assertGroup(view, true).props.onClick()
  await nextTick()
  assertGroup(view, false)
  assert.equal(loads, 1)
  assertInline(view)
  assert.equal(vnodeText(findClass(view, 'stream-narrator')), '<b>进度</b>')
})

test('history checks ownership against the available plan and accepts legacy snapshots without one', () => {
  const activities = [report(1), report(2, { task_id: 5 })]
  const snapshot = { activities, steps: [], comparison: null, reasoning_deferred: false }
  assert.equal(isConversationRunArtifacts(snapshot), true)
  assert.equal(isConversationRunArtifacts(snapshot, 4), false)
  assert.equal(isConversationRunArtifacts(snapshot, 5), true)
  const tasks = Array.from({ length: 5 }, (_, i) => ({ task_id: i + 1 }))
  const steps = [{ ...finished('retrieval', 10), task_id: 5 }]
  const trace = partitionTurnArtifacts(tasks, steps, [...activities, report(3, { task_id: 6 })])
  assert.deepEqual(trace.global, { activities: [activities[0]], steps: [] })
  assert.deepEqual(trace.sections.map(s => s.activities), [[], [], [], [], [activities[1]]])
  assert.deepEqual(trace.sections[4].steps, steps)
  assert.equal(partitionTurnArtifacts([], steps, activities).global.steps, steps)
  assert.equal(partitionTurnArtifacts(tasks.slice(0, 1), [], [report(1)]).sections.length, 0)
})

test('snapshot has independent bounded tool and stage quotas and a narrow report contract', () => {
  const tools = Array.from({ length: 40 }, (_, i) =>
    businessToolToActivity({ task_id: 1, tool: 'assets.lookup', status: 'ok' }, i + 1))
  const reports = Array.from({ length: 40 }, (_, i) => report(i + 41))
  const valid = activities => isConversationRunArtifacts({ activities, steps: [], comparison: null, reasoning_deferred: false })
  assert.equal(valid([...tools, ...reports]), true)
  assert.equal(valid([...tools, ...reports, report(81, { task_id: 1 }),
    businessToolToActivity({ task_id: 2, tool: 'assets.lookup', status: 'ok' }, 82)]), true)
  assert.equal(valid([...reports, report(81)]), false)
  assert.equal(valid([...tools, { ...tools[0], action_id: 'another' }]), false)
  assert.equal(valid([report(1), report(1)]), false)
  assert.equal(valid([report(9), report(8)]), false)
  for (const extra of [{ role: 'workbook' }, { reasoning: 'raw' }, { input_summary: 'private' },
    { status: 'started' }, { action_id: 'report:0' }, { action_id: 'report:9007199254740992' },
    { kind: 'mcp' }, { label: ' ' }]) assert.equal(valid([report(1, extra)]), false)
  for (const role of ['mcp', 'web', 'document', 'verify', 'orchestrator']) {
    assert.equal(valid([report(1, { role, status: 'degraded' })]), true)
  }
})

test('dynamic narration, parallel dispatch, nested hop activities and on-demand inspector render safely', async t => {
  const view = await mount(t, {
    activities: [
      { action_id: 'n1', kind: 'narration', role: 'orchestrator', label: '我将同时查询工单与巡检规则。', status: 'completed' },
      { action_id: 'd1', kind: 'dispatch', role: 'orchestrator', roles: ['mcp', 'document'], label: '业务 MCP、文档取证 并行开始工作', detail: '2 路并发', status: 'completed', elapsed_ms: 200 },
      {
        action_id: 'a1', kind: 'mcp', role: 'mcp', label: '调用 mcp://workorder/detail', detail: '返回关联设备 A-17', status: 'completed', elapsed_ms: 700,
        input_summary: 'ticket=W-318', output_summary: 'status=paused', reasoning: '<script>evil()</script> 局部推理说明',
      },
      { action_id: 'a2', parent_action_id: 'a1', kind: 'mcp', role: 'mcp', label: '线索二跳查询设备 A-17', detail: '逾期 4 天', status: 'degraded', elapsed_ms: 600 },
    ],
  })
  assertInline(view)
  assert.equal(view.nodes().filter(node => elementHasClass(node, 'stream-action-group')).length, 1)
  assert.match(vnodeText(assertGroup(view, true)), /调度 1 个代理.*调用 2 次业务工具.*含提示/s)
  assert.equal(findClass(view, 'stream-action-group').props['data-state'], 'degraded')
  const body = view.text()
  assert.match(body, /我将同时查询工单与巡检规则/)
  assert.match(body, /业务 MCP、文档取证 并行开始工作/)
  assert.match(body, /线索二跳查询设备 A-17/)
  assert.equal(view.nodes().some(node => node.type === 'script'), false)
  assert.ok(view.nodes().some(node => String(node.props?.class ?? '').includes('is-hop')))

  view.props.runStatus = 'completed'
  await nextTick()
  assertGroup(view, true).props.onClick()
  await nextTick()
  assertGroup(view, false).props.onClick()
  await nextTick()
  assertGroup(view, true)
  const rowButton = view.nodes().find(node => node.type === 'button' && String(node.props?.class ?? '').includes('stream-activity-row'))
  assert.equal(rowButton.props['aria-expanded'], false)
  rowButton.props.onClick()
  await nextTick()
  assert.equal(view.nodes().find(node => node.type === 'button' && String(node.props?.class ?? '').includes('stream-activity-row')).props['aria-expanded'], true)
  assert.match(view.text(), /<script>evil\(\)<\/script> 局部推理说明/)
  assert.equal(view.nodes().some(node => node.type === 'script'), false)
})

test('business_tool and business_refresh guards validate strictly and convert to activities', () => {
  assert.equal(isBusinessToolEvent({ task_id: 1, tool: 'workorder.detail', status: 'ok' }), true)
  const hop = { task_id: 5, tool: 'workorder.detail', status: 'ok', parent_sequence: 7 }
  assert.equal(isBusinessToolEvent(hop), true)
  assert.equal(isBusinessToolEvent({ ...hop, task_id: 32768 }), false)
  assert.equal(isBusinessToolEvent({ ...hop, parent_sequence: 0 }), false)
  assert.equal(businessToolToActivity(hop, 10).parent_action_id, 'bt:5:7')
  assert.equal(businessToolToActivity(hop, 7).parent_action_id, undefined)
  assert.equal(isBusinessToolEvent({ task_id: 1, tool: 'workorder.detail', status: 'ok', extra: 1 }), false)
  assert.equal(isBusinessRefreshEvent({ task_id: 2, source_task_id: 1, tool: 'workorder.detail', status: 'ok' }), true)
  assert.equal(isBusinessRefreshEvent({ task_id: 2, source_task_id: 2, tool: 'workorder.detail', status: 'ok' }), false)

  const bt = businessToolToActivity({ task_id: 1, tool: 'weather.forecast', status: 'unavailable' }, 10)
  assert.equal(bt.status, 'degraded')
  assert.equal(isConversationActivityEvent(bt), true)

  const br = businessRefreshToActivity({ task_id: 2, source_task_id: 1, tool: 'workorder.detail', status: 'ok' }, 11)
  assert.equal(br.parent_action_id, 'task:1')
  assert.equal(isConversationActivityEvent(br), true)
})

test('evidence summary pill collapses beyond 2 unique documents and previews on click', async t => {
  const previews = []
  const citations = [
    { chunk_id: 'c1', version_id: 11, document_name: '方案A.docx', source_available: true, locator: { page: 1 } },
    { chunk_id: 'c2', version_id: 11, document_name: '方案A.docx', source_available: true, locator: { page: 2 } },
    { chunk_id: 'c3', version_id: 12, document_name: '台账B.xlsx', source_available: true, locator: { sheet: 'S1' } },
    { chunk_id: 'c4', version_id: 13, document_name: '规范C.pdf', source_available: true, locator: { page: 8 } },
    { chunk_id: 'c5', version_id: 14, document_name: '未授权.pdf', locator: { page: 9 } },
  ]
  const view = await mount(t, { runStatus: 'completed', historical: true, citations, onPreview: (id, loc) => previews.push({ id, loc }) })
  assert.match(view.text(), /方案A\.docx/)
  assert.match(view.text(), /台账B\.xlsx/)
  assert.doesNotMatch(view.text(), /规范C\.pdf/)
  assert.match(view.text(), /再显示 1 份已核验来源/)

  findClass(view, 'stream-evidence-more').props.onClick()
  await nextTick()
  assert.match(view.text(), /规范C\.pdf/)
  assert.doesNotMatch(view.text(), /未授权\.pdf/)

  findClass(view, 'stream-evidence-row').props.onClick()
  assert.deepEqual(previews, [{ id: 11, loc: { page: 1 } }])
})

test('artifacts snapshot accepts optional valid activities and rejects oversized or invalid ones', () => {
  const base = { steps: [], comparison: null, reasoning_deferred: false }
  assert.equal(isConversationRunArtifacts(base), true)
  const validAct = { action_id: 'a1', kind: 'tool', role: 'document', label: '检索资料', status: 'completed', reasoning: '思路' }
  const withActivities = { ...base, activities: [validAct] }
  assert.equal(isConversationRunArtifacts(withActivities), true)
  assert.equal(normalizeRunArtifacts(withActivities).activities.length, 1)
  assert.equal(isConversationRunArtifacts({ ...base, activities: [{ ...validAct, unknown: 1 }] }), false)
  assert.equal(isConversationRunArtifacts({ ...base, activities: [validAct, validAct] }), false)
  assert.equal(isConversationRunArtifacts({ ...base, reasoning_deferred: true, activities: [validAct] }), false)
})

test('completed step reasoning defaults to collapsed until the step row is clicked', async t => {
  const step = {
    step_id: 'answer_generation',
    status: 'completed',
    elapsed_ms: 1200,
    reasoning: '先对比天气日期再核对口径',
    reasoningStatus: 'done',
    reasoningElapsedMs: 23100,
  }
  const view = await mount(t, {
    runStatus: 'completed',
    historical: true,
    steps: [finished('intent', 1500), step],
  })
  await toggle(view)
  assertExpanded(view, true)
  const stepBtn = view.nodes().find(node => node.type === 'button' && String(node.props?.class ?? '').includes('timeline-step-row'))
  assert.ok(stepBtn)
  assert.equal(stepBtn.props['aria-expanded'], false)
  const gridBefore = view.nodes().find(node => String(node.props?.class ?? '').includes('timeline-step-reasoning-grid'))
  assert.equal(gridBefore?.props?.['data-open'], false)
  assert.equal(gridBefore?.props?.['aria-hidden'], true)

  stepBtn.props.onClick()
  await nextTick()
  const stepBtnAfter = view.nodes().find(node => node.type === 'button' && String(node.props?.class ?? '').includes('timeline-step-row'))
  assert.equal(stepBtnAfter.props['aria-expanded'], true)
  const gridAfter = view.nodes().find(node => String(node.props?.class ?? '').includes('timeline-step-reasoning-grid'))
  assert.equal(gridAfter?.props?.['data-open'], true)
  assert.equal(gridAfter?.props?.['aria-hidden'], false)
})

test('evidence card safely renders http/https web citations while blocking unsafe schemes', async t => {
  const previews = []
  const citations = [
    { kind: 'file', chunk_id: 'c1', version_id: 21, document_name: '内部制度.pdf', source_available: true, locator: { page: 3 } },
    { kind: 'web', title: '示例天气预报', url: 'https://weather.example.test/forecast/', source_available: true },
    { kind: 'web', title: '恶意链接', url: 'javascript:alert(1)', source_available: true },
    { kind: 'web', title: '无权限网页', url: 'https://example.com/blocked', source_available: false },
  ]
  const view = await mount(t, {
    runStatus: 'completed',
    historical: true,
    citations,
    onPreview: (id, loc) => previews.push({ id, loc }),
  })
  assert.match(view.text(), /内部制度\.pdf/)
  assert.match(view.text(), /示例天气预报/)
  assert.doesNotMatch(view.text(), /恶意链接/)
  assert.doesNotMatch(view.text(), /无权限网页/)

  const webLink = view.nodes().find(node => node.type === 'a' && String(node.props?.class ?? '').includes('stream-evidence-web'))
  assert.ok(webLink)
  assert.equal(webLink.props.href, 'https://weather.example.test/forecast/')
  assert.equal(webLink.props.rel, 'noopener noreferrer nofollow')

  findClass(view, 'stream-evidence-row').props.onClick()
  assert.deepEqual(previews, [{ id: 21, loc: { page: 3 } }])
})
