import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, parse } from '@vue/compiler-sfc'
import { createRenderer, createSSRApp, h, nextTick } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { uploadFailureReason } from './src/features/uploads/uploadErrors.ts'
import { mergeUploadProgressRow, validUploadProgress } from './src/features/uploads/uploadProgress.ts'

async function load(url) {
  const { descriptor } = parse(await readFile(url, 'utf8'))
  let code = compileScript(descriptor, { id: 'upload-status', inlineTemplate: true }).content
  for (const match of [...code.matchAll(/from ['"]([^'"]+)['"]/g)]) {
    const source = match[1]
    const resolved = source.endsWith('.vue') ? await load(new URL(source, url))
      : source.startsWith('.') ? new URL(/\.[a-z]+$/i.test(source) ? source : `${source}.ts`, url).href : import.meta.resolve(source)
    code = code.replaceAll(`from '${source}'`, `from '${resolved}'`).replaceAll(`from "${source}"`, `from '${resolved}'`)
  }
  return `data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(code)).toString('base64')}`
}

test('upload reasons distinguish file defects and service failure without echoing unknown data', () => {
  assert.match(uploadFailureReason('pdf_encrypted'), /密码/)
  assert.match(uploadFailureReason('pdf_risk_inspection_incomplete'), /引用.*不完整/)
  assert.equal(uploadFailureReason('malware_scanner_unavailable'), '')
  assert.equal(uploadFailureReason('malware_detected'), '')
  assert.equal(uploadFailureReason('security_not_cleared'), '')
  assert.match(uploadFailureReason('mineru_part_submission_unknown'), /避免重复提交/)
  assert.match(uploadFailureReason('disk_space_busy'), /正在写入资料或索引.*继续上传/)
  assert.equal(uploadFailureReason('/private/path?token=secret'), '')
  assert.equal(uploadFailureReason('__proto__'), '')
})

test('live indexing keeps polling and a missing page stays an explicit failure', async t => {
  const Progress = (await import(await load(new URL('./src/features/uploads/UploadProcessingProgress.vue', import.meta.url)))).default
  const saved = new Map(['window', 'document', 'fetch'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]))
  let app, draw, exposed, response
  const activity = []
  t.after(() => { app?.unmount(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const timers = new Map(); let sequence = 0
  globalThis.document = Object.assign(new EventTarget(), { visibilityState: 'visible' })
  globalThis.window = Object.assign(new EventTarget(), {
    setTimeout(callback, delay) { const id = ++sequence; timers.set(id, { callback, delay }); return id },
    clearTimeout(id) { timers.delete(id) },
  })
  const row = { id: 1, upload_id: 'upload-1', name: 'source.pdf', revision: 1, status: 'finished', routing_status: 'assigned',
    version_id: 8, version_generation: 1, received_bytes: 1024, total_bytes: 1024, received_percent: 100, progress_percent: 82,
    stage: 'indexing', terminal: false, qa_ready: false, reason_code: '', retry_action: 'none',
    chunk_count: 2001, updated_at: '2026-11-03T00:00:00Z', failed_pages: [] }
  response = { owner_id: 7, results: [row], poll_required: true, has_next: false, next_before: null }
  let release, blocked = true, status = 200
  globalThis.fetch = async () => {
    if (blocked) await new Promise(resolve => { release = resolve })
    return { ok: status === 200, status, json: async () => response }
  }
  const renderer = createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const Harness = { ...Progress, setup(values, context) { draw = Progress.setup(values, { ...context, expose(value) { exposed = value } }); return () => null } }
  app = renderer.createApp({ render: () => h(Harness, { ownerId: 7, onActiveCount: (...value) => activity.push(value) }) }); app.mount({})
  const html = () => renderToString(createSSRApp({ render: () => draw({}, []) }))
  assert.match(await html(), /正在确认处理状态/, 'First load has no snapshot and must show its loading indicator')
  blocked = false; release()
  for (let i = 0; i < 3; i++) await new Promise(setImmediate)
  assert.match(await html(), /source\.pdf/)
  assert.match(await html(), /value="82" max="100"/, 'The primary bar uses the real pipeline projection, not completed reception')
  assert.match(await html(), /处理 82%/)
  const progressHtml = await html()
  assert.match(progressHtml, /进度包含接收、解析与索引；可问答时才完成/)
  assert.match(progressHtml, /文件接收.*内容解析.*发布与索引.*可问答/)
  assert.doesNotMatch(progressHtml, /安全检查/)
  assert.deepEqual(activity.at(-1), [1, false], 'Report the newest authorized page’s real active count')
  assert.equal([...timers.values()].filter(timer => timer.delay === 4000).length, 1)
  blocked = true
  const refreshing = exposed.refresh()
  await nextTick()
  const whileRefreshing = await html()
  assert.doesNotMatch(whileRefreshing, /正在确认处理状态/, 'Refreshing an existing snapshot must not reinsert the initial loading pulse')
  assert.match(whileRefreshing, /source\.pdf/)
  assert.match(whileRefreshing, /处理 82%/, 'Background refresh retains real task progress rather than fabricating completion')
  blocked = false; release(); await refreshing
  status = 503; await exposed.refresh()
  assert.match(await html(), /处理状态未确认/)
  assert.match(await html(), /source\.pdf/, 'A transient transport error preserves the last confirmed snapshot with an explicit error')
  status = 200; await exposed.refresh()
  // Automatic reads back off when the server projection did not change.
  for (const delay of [8000, 16000, 30000]) {
    const [id, timer] = [...timers.entries()][0]
    timers.delete(id); timer.callback()
    for (let i = 0; i < 3; i++) await new Promise(setImmediate)
    assert.deepEqual([...timers.values()].map(timer => timer.delay), [delay])
  }
  await exposed.refresh()
  assert.deepEqual([...timers.values()].map(timer => timer.delay), [4000], 'Manual refresh resets the waiting interval')
  document.visibilityState = 'hidden'; document.dispatchEvent(new Event('visibilitychange'))
  assert.equal(timers.size, 0)
  document.visibilityState = 'visible'; document.dispatchEvent(new Event('visibilitychange'))
  for (let i = 0; i < 3; i++) await new Promise(setImmediate)
  assert.deepEqual([...timers.values()].map(timer => timer.delay), [4000])
  response = { ...response, results: [{ ...row, stage: 'qa_ready', terminal: true, qa_ready: true, progress_percent: 100, reason_code: '' }], poll_required: false }
  await exposed.refresh(); await nextTick()
  assert.doesNotMatch(await html(), /source\.pdf/, 'Completed files leave the processing list without deleting their records')
  assert.equal(timers.size, 0)
  // A focus read after Redis expiry is a technical recheck, not new work.
  const readinessRow = { ...row, processing_complete: true, reason_code: 'index_verifying' }
  response = { ...response, results: [readinessRow], poll_required: false }
  window.dispatchEvent(new Event('focus'))
  for (let i = 0; i < 3; i++) await new Promise(setImmediate)
  assert.doesNotMatch(await html(), /source\.pdf/, 'A completed publication stays outside processing when its readiness cache expires')
  assert.deepEqual(activity.at(-1), [0, false], 'Readiness cache rechecks do not increase the badge')
  assert.equal(timers.size, 0, 'Completed technical rechecks do not create a polling loop')
  assert.doesNotMatch(await html(), /正在确认处理状态|处理 100%/)
  assert.equal(validUploadProgress(readinessRow), true)
  assert.equal(validUploadProgress({ ...readinessRow, reason_code: 'index_pending' }), false)
  assert.equal(validUploadProgress({ ...readinessRow, stage: 'queued' }), false)
  response = { ...response, results: [{ ...row, version_generation: 2, processing_complete: false, stage: 'queued',
    reason_code: '', progress_percent: 30 }], poll_required: true }
  await exposed.refresh()
  assert.match(await html(), /source\.pdf/, 'A real new task is visible and resumes polling')
  assert.deepEqual([...timers.values()].map(timer => timer.delay), [4000])
  row.version_generation = 2
  response = { ...response, results: [{ ...row, stage: 'failed', terminal: true, progress_percent: 70, reason_code: 'mineru_page_coverage_incomplete',
    retry_action: 'contact_administrator', failed_pages: [89] }], poll_required: false }
  await exposed.refresh(); await nextTick()
  assert.doesNotMatch(await html(), /source\.pdf/, 'Terminal failures leave the active filter')
  exposed.setFilterView('all'); await nextTick()
  const failure = await html()
  assert.match(failure, /解析结果存在缺页/)
  assert.match(failure, /未完成物理页：89/)
  assert.deepEqual(activity.at(-1), [0, false], 'Failed work remains visible without counting as active')
  assert.doesNotMatch(failure, /等待自动发布|选择文件重新上传/)
  assert.equal(timers.size, 0)
  status = 403; await exposed.refresh()
  assert.doesNotMatch(await html(), /source\.pdf/, 'Authorization failure still clears the old snapshot')
})

test('graph sync polls only active work, backs off, and refreshes once when the page returns', async t => {
  const GraphSync = (await import(await load(new URL('./src/features/knowledgeGraph/GraphSyncAdministration.vue', import.meta.url)))).default
  const saved = new Map(['window', 'document', 'fetch'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]))
  let app, draw, calls = 0, active = false, release, windowOpen = false
  t.after(() => { app?.unmount(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const timers = new Map(); let sequence = 0
  globalThis.document = Object.assign(new EventTarget(), { visibilityState: 'visible' })
  globalThis.window = Object.assign(new EventTarget(), {
    setTimeout(callback, delay) { const id = ++sequence; timers.set(id, { callback, delay }); return id },
    clearTimeout(id) { timers.delete(id) },
  })
  const response = () => ({ model: { profile_id: 1, model: 'graph' }, nightly_enabled: true, machine_ready: true,
    schedule: '22:00–06:00 Asia/Shanghai', window_open: windowOpen, pending_versions: 0,
    recent: [{ id: 1, document_name: 'source.pdf', status: active ? 'running' : 'paused',
      error: active ? '' : 'quiet_window_closed' }], linking: [] })
  globalThis.fetch = async url => {
    calls++
    if (url.endsWith('/run/')) { active = true; return { status: 202, json: async () => ({ status: 'queued' }) } }
    if (release) await new Promise(resolve => { release = resolve })
    return { status: 200, json: async () => response() }
  }
  const renderer = createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const Harness = { ...GraphSync, setup(values, context) { draw = GraphSync.setup(values, context); return () => null } }
  app = renderer.createApp({ render: () => h(Harness, { getCsrf: async () => ({}) }) }); app.mount({})
  const settle = async () => { for (let i = 0; i < 3; i++) await new Promise(setImmediate) }
  const button = label => {
    const visit = node => node && typeof node === 'object' && (node.type === 'button' && (node.props?.['aria-label'] === label || node.children?.includes?.(label))
      ? node : Array.isArray(node.children) ? node.children.map(visit).find(Boolean) : undefined)
    return visit(draw({}, []))
  }
  await settle()
  assert.equal(timers.size, 0, 'An idle page does not poll')
  assert.equal(button('立即运行').props.disabled, true)
  const visible = node => typeof node === 'string' ? node : Array.isArray(node) ? node.map(visible).join('') : node ? visible(node.children) : ''
  const idle = visible(draw({}, []))
  assert.match(idle, /已暂停/)
  assert.match(idle, /22:00/)
  assert.doesNotMatch(idle, /立即抽取图谱|quiet_window_closed|02:17/)
  windowOpen = true
  await button('刷新').props.onClick(); await settle()
  assert.equal(button('立即运行').props.disabled, false)
  await button('立即运行').props.onClick(); await settle()
  assert.deepEqual([...timers.values()].map(timer => timer.delay), [4000])
  const [id, timer] = [...timers.entries()][0]; timers.delete(id); timer.callback(); await settle()
  assert.deepEqual([...timers.values()].map(timer => timer.delay), [8000])
  document.visibilityState = 'hidden'; document.dispatchEvent(new Event('visibilitychange'))
  assert.equal(timers.size, 0)
  release = true
  document.visibilityState = 'visible'; document.dispatchEvent(new Event('visibilitychange')); await settle()
  const before = calls; window.dispatchEvent(new Event('focus')); await settle()
  assert.equal(calls, before, 'Focus and visibility share the in-flight read')
  const resolve = release; release = null; resolve(); await settle()
  assert.deepEqual([...timers.values()].map(timer => timer.delay), [4000])
  active = false; await button('刷新').props.onClick(); await settle()
  assert.equal(timers.size, 0, 'Completion is rendered and polling stops')
})

test('processing shows live Milvus steps and retries, hides completed uploads, and isolates owner switches', async t => {
  const Progress = (await import(await load(new URL('./src/features/uploads/UploadProcessingProgress.vue', import.meta.url)))).default
  const saved = new Map(['window', 'document', 'fetch'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]))
  let app, draw, exposed, response
  const ownerRef = (await import('vue')).ref(7)
  const activity = []
  t.after(() => { app?.unmount(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key] } })
  const timers = new Map(); let sequence = 0
  globalThis.document = Object.assign(new EventTarget(), { visibilityState: 'visible' })
  globalThis.window = Object.assign(new EventTarget(), {
    setTimeout(callback, delay) { const id = ++sequence; timers.set(id, { callback, delay }); return id },
    clearTimeout(id) { timers.delete(id) },
  })

  const baseRow = {
    id: 51, upload_id: '00000000-0000-4000-8000-000000000051', name: '运行资料.pdf', revision: 3,
    status: 'finished', routing_status: 'assigned', version_id: 19, version_generation: 1,
    received_bytes: 1048576, total_bytes: 1048576, received_percent: 100, progress_percent: 70,
    stage: 'indexing', terminal: false, qa_ready: false, processing_complete: false,
    reason_code: '', retry_action: 'none', chunk_count: 240, failed_pages: [],
    updated_at: '2026-12-09T10:00:00+08:00',
    index_attempt: 1,
    nodes: [
      { key: 'embedding', status: 'completed', started_at: '2026-12-09T10:00:12+08:00', finished_at: '2026-12-09T10:00:39+08:00', completed_units: 240, total_units: 240, reason_code: null },
      { key: 'index_write', status: 'running', started_at: '2026-12-09T10:00:39+08:00', finished_at: null, completed_units: null, total_units: 240, reason_code: null },
      { key: 'index_verify', status: 'pending', started_at: null, finished_at: null, completed_units: null, total_units: null, reason_code: null },
    ],
  }

  // Strict schema validation on nodes & index_attempt
  assert.equal(validUploadProgress(baseRow), true)
  assert.equal(validUploadProgress({ ...baseRow, nodes: baseRow.nodes.slice(0, 2) }), false, 'Missing node key must fail validation')
  assert.equal(validUploadProgress({ ...baseRow, nodes: [baseRow.nodes[0], baseRow.nodes[0], baseRow.nodes[2]] }), false, 'Duplicate node key must fail validation')
  assert.equal(validUploadProgress({ ...baseRow, index_attempt: -1 }), false)
  assert.equal(validUploadProgress({ ...baseRow, index_attempt: null }), true)
  // Stale lower index_attempt is ignored, while revocation back to null is accepted
  assert.equal(mergeUploadProgressRow({ ...baseRow, index_attempt: 2 }, { ...baseRow, index_attempt: 1 }).index_attempt, 2)
  assert.equal(mergeUploadProgressRow({ ...baseRow, index_attempt: 2, qa_ready: true, stage: 'qa_ready', progress_percent: 100 }, { ...baseRow, index_attempt: null, qa_ready: false, stage: 'index_pending', reason_code: 'readiness_changed' }).index_attempt, null)

  // Case 1: Refresh while writing to Milvus (completed_units is null -> honest "处理中", no "去问答")
  response = { owner_id: 7, results: [baseRow], poll_required: true, index_poll_required: true, has_next: false, next_before: null }
  let pendingFetch = null
  globalThis.fetch = async () => {
    if (pendingFetch) return pendingFetch()
    return { ok: true, status: 200, json: async () => response }
  }
  const renderer = createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const Harness = { ...Progress, setup(values, context) { draw = Progress.setup(values, { ...context, expose(value) { exposed = value } }); return () => null } }
  app = renderer.createApp({ render: () => h(Harness, { ownerId: ownerRef.value, onActiveCount: (...value) => activity.push(value) }) }); app.mount({})
  const settle = async () => { for (let i = 0; i < 4; i++) await new Promise(setImmediate) }
  const html = () => renderToString(createSSRApp({ render: () => draw({}, []) }))
  await settle()

  const writingHtml = await html()
  assert.match(writingHtml, /文件接收.*归属与排队.*内容解析.*发布与索引.*可问答/)
  assert.match(writingHtml, /生成向量.*已备齐向量的切块 240 \/ 240/)
  assert.match(writingHtml, /耗时 27 秒/)
  assert.match(writingHtml, /写入 Milvus[\s\S]*处理中/)
  assert.match(writingHtml, /计划写入 240 条/)
  assert.doesNotMatch(writingHtml, /去问答/, 'QA button must stay hidden when qa_ready is false')
  assert.doesNotMatch(writingHtml, /null|NaN/)

  // Case 2: Write failed & backend scheduled retry, then new attempt replaces nodes
  const retryRow = {
    ...baseRow, stage: 'index_pending', reason_code: 'publication_retry_pending', index_attempt: 1,
    nodes: [
      baseRow.nodes[0],
      { key: 'index_write', status: 'failed', started_at: '2026-12-09T10:00:39+08:00', finished_at: '2026-12-09T10:01:02+08:00', completed_units: 0, total_units: 240, reason_code: 'publication_retry_pending' },
      baseRow.nodes[2],
    ],
  }
  response = { owner_id: 7, results: [retryRow], poll_required: true, index_poll_required: false, has_next: false, next_before: null }
  await exposed.refresh(); await settle()
  const retryHtml = await html()
  assert.match(retryHtml, /等待自动重试/)
  assert.match(retryHtml, /生成向量[\s\S]*已完成/)
  assert.match(retryHtml, /写入 Milvus[\s\S]*失败/)

  const attempt2Row = {
    ...baseRow, index_attempt: 2,
    nodes: [
      { key: 'embedding', status: 'completed', started_at: '2026-12-09T10:02:00+08:00', finished_at: '2026-12-09T10:02:01+08:00', completed_units: 240, total_units: 240, reason_code: null },
      { key: 'index_write', status: 'completed', started_at: '2026-12-09T10:02:01+08:00', finished_at: '2026-12-09T10:02:06+08:00', completed_units: 240, total_units: 240, reason_code: null },
      { key: 'index_verify', status: 'running', started_at: '2026-12-09T10:02:06+08:00', finished_at: null, completed_units: 120, total_units: 240, reason_code: null },
    ],
  }
  // The publication worker can still be verifying its real index write.
  response = { ...response, results: [attempt2Row], index_poll_required: true }
  await exposed.refresh(); await settle()
  const verifyingHtml = await html()
  assert.match(verifyingHtml, /运行资料\.pdf/)
  assert.match(verifyingHtml, /复核索引[\s\S]*处理中/)
  assert.match(verifyingHtml, /第 2 次尝试/)
  assert.match(verifyingHtml, /已核验 120 \/ 240/)
  assert.doesNotMatch(verifyingHtml, /去问答/)
  assert.deepEqual(activity.at(-1), [1, false])

  const historyReadyRow = {
    ...attempt2Row, stage: 'qa_ready', terminal: true, qa_ready: true, processing_complete: true,
    progress_percent: 100, reason_code: '',
    nodes: [
      { key: 'embedding', status: 'completed', started_at: null, finished_at: null, completed_units: null, total_units: null, reason_code: null },
      { key: 'index_write', status: 'skipped', started_at: null, finished_at: null, completed_units: null, total_units: null, reason_code: null },
      { key: 'index_verify', status: 'completed', started_at: null, finished_at: null, completed_units: null, total_units: null, reason_code: null },
    ],
  }
  const completedPublication = {
    ...attempt2Row, processing_complete: true, reason_code: 'index_verifying', progress_percent: 84,
  }
  const coldRefresh = { ...completedPublication, processing_complete: false, progress_percent: 70, index_attempt: null }
  const revokedRow = {
    ...baseRow, stage: 'index_pending', reason_code: 'readiness_changed', index_attempt: null,
    nodes: baseRow.nodes.map(({ key }) => ({
      key, status: 'pending', started_at: null, finished_at: null,
      completed_units: null, total_units: null, reason_code: null,
    })),
  }
  for (const row of [completedPublication, historyReadyRow, coldRefresh, revokedRow]) {
    response = { ...response, results: [row], poll_required: false, index_poll_required: row.reason_code === 'index_verifying' }
    await exposed.refresh(); await settle()
    for (const view of ['active', 'all']) {
      exposed.setFilterView(view); await nextTick()
      assert.doesNotMatch(await html(), /运行资料\.pdf/, `${row.reason_code || row.stage} stays out of ${view} processing`)
    }
    assert.deepEqual(activity.at(-1), [0, false])
  }

  // Case 6: Account switch clears previous owner's rows and drops late responses from previous owner
  const newTask = { ...baseRow, version_generation: 2 }
  response = { ...response, results: [newTask], poll_required: true }
  await exposed.refresh(); await settle()
  assert.match(await html(), /运行资料\.pdf/, 'A new task is visible even after earlier completion')
  let releaseOld
  pendingFetch = () => new Promise(resolve => { releaseOld = resolve })
  const oldRefresh = exposed.refresh()
  ownerRef.value = 9
  response = { owner_id: 9, results: [], poll_required: false, has_next: false, next_before: null }
  pendingFetch = null
  await nextTick(); await settle()
  releaseOld({ ok: true, status: 200, json: async () => ({ owner_id: 7, results: [baseRow], poll_required: false, has_next: false, next_before: null }) })
  await oldRefresh; await settle()
  const switchedHtml = await html()
  assert.doesNotMatch(switchedHtml, /运行资料\.pdf/, 'Switching account clears old progress and rejects stale owner response')
})
