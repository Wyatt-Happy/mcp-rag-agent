import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { stripTypeScriptTypes } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { useDocumentPreview } from './src/features/documents/useDocumentPreview.ts'

const hash = 'a'.repeat(64)
const snapshot = 'b'.repeat(64)
async function loadPanel(url) {
  const { descriptor } = parse(await readFile(url, 'utf8'))
  const script = compileScript(descriptor, { id: 'pdf-preview-panel' })
  const template = compileTemplate({ source: descriptor.template.content, filename: url.pathname,
    id: 'pdf-preview-panel', ssr: true, ssrCssVars: [], compilerOptions: { bindingMetadata: script.bindings } })
  assert.deepEqual(template.errors, [])
  let code = stripTypeScriptTypes(script.content).replace('export default', 'const __component =') + '\n' + template.code
    + '\n__component.ssrRender = ssrRender; export default __component'
  for (const target of new Set([...code.matchAll(/from ['"]([^'"]+)['"]/g)].map(match => match[1]))) {
    const resolved = target.endsWith('.vue') ? await loadPanel(new URL(target, url))
      : target.startsWith('.') ? new URL(/\.[a-z]+$/i.test(target) ? target : `${target}.ts`, url).href : import.meta.resolve(target)
    code = code.replaceAll(`from '${target}'`, `from '${resolved}'`).replaceAll(`from "${target}"`, `from '${resolved}'`)
  }
  return `data:text/javascript;base64,${Buffer.from(code).toString('base64')}`
}
test('evidence carries its frozen binding and unavailable evidence clears the old preview', async () => {
  const calls = []
  globalThis.fetch = async url => { calls.push(url); return url.includes('representation=image') ? png() : json() }
  const preview = useDocumentPreview()
  await preview.open(9, { page: 1, preview_binding: {
    artifact_id: 12, generation: 2, source_sha256: hash, knowledge_base_id: 7 } }, 7)
  assert.equal(new URL(calls[0], 'http://localhost').searchParams.get('artifact_id'), '12')
  assert.ok(preview.data.value)
  calls.length = 0
  await preview.open(9, { page: 1, preview_binding: null }, 7)
  assert.equal(preview.data.value, null)
  assert.equal(calls.length, 0)
  assert.match(preview.error.value, /解析记录/)
})
const region = { figure_id: '9:pdf:p1:image:1', version_id: 9, page: 1, bbox: [.1, .2, .4, .5],
  source_spans: [{ page: 1, bbox: [.1, .2, .4, .5] }], content_kind: 'embedded_image', quality_status: 'unreviewed' }
function payload(overrides = {}) {
  return { id: 9, knowledge_base_id: 7, source_sha256: hash, name: 'sample.pdf', version: 1,
    preview_available: true, content_type: 'application/pdf', artifact: { id: 12, generation: 2, parser_version: 'pdf/v1' },
    snapshot_sha256: snapshot, image_regions_version: 'pdf-embedded-image-regions/v1',
    page_count: 2, pages: [{ page: 1, image_regions: [region] }], focus: null, ...overrides }
}
function png(value = snapshot) {
  return { ok: true, headers: new Headers({ 'Content-Type': 'image/png', 'X-MCP-Preview-Snapshot': value }),
    blob: async () => new Blob(['synthetic PNG'], { type: 'image/png' }) }
}
function json(body = payload()) { return { ok: true, json: async () => body } }

test('historical page locators without artifact binding never resolve against the latest parse', async () => {
  for (const locator of [{ page: 1 }, { page: 1, bbox: [.1, .2, .4, .5] },
    { page: 1, source_spans: [{ page: 1, bbox: [.1, .2, .4, .5] }] }]) {
    const calls = []
    globalThis.fetch = async url => { calls.push(url); return url.includes('representation=image') ? png() : json() }
    const preview = useDocumentPreview()
    await preview.open(9, {}, 7)
    assert.ok(preview.data.value)
    calls.length = 0
    await preview.open(9, locator, 7)
    assert.equal(preview.data.value, null)
    assert.equal(calls.length, 0)
    assert.match(preview.error.value, /重新检索/)
  }
})

test('visible CropBox preview accepts its declared frame and refuses mixed render contracts', async () => {
  for (const changed of [false, true]) {
    const calls = []
    globalThis.fetch = async url => {
      calls.push(url)
      return url.includes('representation=image') ? png() : json(payload({
        image_regions_version: 'pdf-embedded-image-regions/v2', coordinate_space: 'rotated_cropbox/v1',
        render_version: changed ? 'pypdfium2-media-box-v1' : 'pypdfium2-visible-cropbox-v1' }))
    }
    const preview = useDocumentPreview()
    await preview.open(9, {}, 7)
    if (changed) { assert.equal(preview.data.value, null); assert.equal(calls.length, 1) }
    else { assert.ok(preview.data.value?.imageUrl); assert.equal(calls.length, 2) }
    preview.close()
  }
})

test('explicit preview binds metadata and PNG to the same version, artifact and snapshot', async () => {
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options })
    return url.includes('representation=image') ? png() : json()
  }
  const preview = useDocumentPreview()
  await preview.open(9, { artifact_id: 12, generation: 2, source_sha256: hash, knowledge_base_id: 7, page: 1 }, 7)
  assert.equal(preview.data.value.artifact.id, 12)
  assert.ok(preview.data.value.imageUrl.startsWith('blob:'))
  const params = new URL(calls[1].url, 'http://localhost').searchParams
  for (const [name, value] of Object.entries({ artifact_id: '12', generation: '2', source_sha256: hash,
    knowledge_base_id: '7', snapshot_sha256: snapshot, page: '1' })) assert.equal(params.get(name), value)
  assert.equal(calls[1].options.credentials, 'same-origin')
  assert.equal(calls[1].options.cache, 'no-store')
  preview.close()
})

test('mismatched metadata, workspace or PNG snapshot never becomes visible', async () => {
  for (const changes of [{ id: 10 }, { knowledge_base_id: 8 }, { source_sha256: 'c'.repeat(64) },
    { artifact: { id: 13, generation: 2 } }, { artifact: { id: 12, generation: 3 } }, { png: true }]) {
    globalThis.fetch = async url => url.includes('representation=image') ? png('c'.repeat(64)) : json(payload(changes))
    const preview = useDocumentPreview()
    await preview.open(9, { artifact_id: 12, generation: 2, source_sha256: hash, knowledge_base_id: 7, page: 1 }, 7)
    assert.equal(preview.data.value, null)
    assert.ok(preview.error.value)
  }
})

test('closing or switching context aborts PNG fetch and rejects late responses', async () => {
  let resolve; let signal
  globalThis.fetch = async (url, options) => {
    if (!url.includes('representation=image')) return json()
    signal = options.signal
    return new Promise(done => { resolve = done })
  }
  const preview = useDocumentPreview()
  const pending = preview.open(9, {}, 7)
  while (!resolve) await new Promise(done => setImmediate(done))
  preview.close()
  assert.equal(signal.aborted, true)
  resolve(png())
  await pending
  assert.equal(preview.data.value, null)
  assert.equal(preview.loading.value, false)
})

test('region selection and page navigation retain the exact source and publication snapshot', async () => {
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    if (url.includes('representation=image')) return png()
    const params = new URL(url, 'http://localhost').searchParams
    const page = Number(params.get('page') || 1)
    return json(payload({ pages: [{ page, image_regions: page === 1 ? [region] : [] }],
      focus: params.has('bbox') ? { page, bbox: [.1, .2, .4, .5] } : null }))
  }
  const preview = useDocumentPreview()
  await preview.open(9, {}, 7)
  await preview.locateRegion({ ...region, figure_id: '9:pdf:p1:image:999' })
  assert.equal(calls.length, 2)
  await preview.locateRegion(region)
  assert.deepEqual(preview.data.value.focus.bbox, region.bbox)
  let params = new URL(calls.at(-2), 'http://localhost').searchParams
  assert.equal(params.get('snapshot_sha256'), snapshot)
  assert.equal(params.get('artifact_id'), '12')
  assert.equal(params.get('bbox'), '0.1,0.2,0.4,0.5')
  await preview.changePage(1)
  assert.equal(preview.data.value.currentPage, 2)
  params = new URL(calls.at(-2), 'http://localhost').searchParams
  assert.equal(params.get('generation'), '2')
  assert.equal(params.get('snapshot_sha256'), snapshot)
  preview.close()
})

test('denied PNG clears metadata and previous object URLs are released', async () => {
  const preview = useDocumentPreview()
  globalThis.fetch = async url => url.includes('representation=image') ? png() : json()
  await preview.open(9, {}, 7)
  const previous = preview.data.value.imageUrl
  const revoke = URL.revokeObjectURL
  const revoked = []
  URL.revokeObjectURL = value => { revoked.push(value); revoke(value) }
  try {
    globalThis.fetch = async url => url.includes('representation=image') ? { ok: false, status: 404 } : json()
    await preview.open(9, {}, 7)
    assert.equal(preview.data.value, null)
    assert.deepEqual(revoked, [previous])
    assert.match(preview.error.value, /权限/)
  } finally { URL.revokeObjectURL = revoke }
})

test('ordinary text preview retains its existing text and requires no raster request', async () => {
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    return json({ id: 9, knowledge_base_id: 7, source_sha256: hash, name: 'notes.txt', version: 1,
      content_type: 'text/plain', preview_available: true, text: '原文文本', truncated: false })
  }
  const preview = useDocumentPreview()
  await preview.open(9, {}, 7)
  assert.equal(preview.data.value.text, '原文文本')
  assert.equal(calls.length, 1)
  preview.close()
})

test('legacy PDF remains readable without invented image counts and unknown image schema is rejected', async () => {
  const preview = useDocumentPreview()
  globalThis.fetch = async url => url.includes('representation=image') ? png()
    : json(payload({ image_regions_version: null, pages: [{ page: 1 }] }))
  await preview.open(9, {}, 7)
  assert.ok(preview.data.value.imageUrl)
  assert.equal(preview.data.value.image_regions_version, null)
  preview.close()
  const calls = []
  globalThis.fetch = async url => { calls.push(url); return json(payload({ image_regions_version: 'unrecognized/v1', pages: [{ page: 1 }] })) }
  await preview.open(9, {}, 7)
  assert.equal(preview.data.value, null)
  assert.equal(calls.length, 1)
  assert.match(preview.error.value, /记录版本/)
})

test('malformed or oversized native image locations fail closed without raster request', async () => {
  for (const regions of [[{ ...region, bbox: [0, 0, 2, 1] }], [{ ...region, version_id: 8 }], Array(1001).fill(region)]) {
    const calls = []
    globalThis.fetch = async url => { calls.push(url); return json(payload({ pages: [{ page: 1, image_regions: regions }] })) }
    const preview = useDocumentPreview()
    await preview.open(9, {}, 7)
    assert.equal(preview.data.value, null)
    assert.equal(calls.length, 1)
    assert.ok(preview.error.value)
  }
})

test('real details drawer forwards exact PDF context but keeps ordinary TXT preview unbound', async () => {
  const { descriptor } = parse(await readFile(new URL('./src/features/documents/DocumentDetailsDrawer.vue', import.meta.url), 'utf8'))
  const script = compileScript(descriptor, { id: 'preview-details-test' }).content
    .replace(/^import ['"][^'"]+['"]$/gm, '')
    .replace(/^import (\w+) from ['"].+\.vue['"]$/gm, 'const $1 = {}')
    .replace(/from ['"](vue|element-plus|@element-plus\/icons-vue)['"]/g, (_, name) => `from '${import.meta.resolve(name)}'`)
    .replace("from './useDocumentContent'", `from '${new URL('./src/features/documents/useDocumentContent.ts', import.meta.url).href}'`)
    .replace("from '../uploads/parseTaskMessages'", `from '${new URL('./src/features/uploads/parseTaskMessages.ts', import.meta.url).href}'`)
  const drawer = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(script)).toString('base64')}`)).default
  for (const name of ['source.pdf', 'notes.txt']) {
    const calls = []; const events = []
    globalThis.fetch = async url => {
      calls.push(url)
      if (url.includes('/content/')) return json({ version: { id: 9, knowledge_base_id: 7, sha256: hash, name },
        artifact: { id: 12, generation: 2 }, results: [] })
      return json({ id: 9, knowledge_base_id: 7, source_sha256: hash, name, version: 1,
        content_type: 'text/plain', preview_available: true, text: '普通原文' })
    }
    const instance = drawer.setup({ versionId: 9, libraryId: 7, artifactId: 12, getCsrf: async () => ({}) },
      { expose() {}, emit: (...args) => events.push(args) })
    await new Promise(done => setImmediate(done))
    instance.previewContent(name.endsWith('.pdf') ? { page: 1, bbox: region.bbox } : { section: 'body' })
    const event = events.find(item => item[0] === 'preview')
    assert.equal(event[1], 9)
    if (name.endsWith('.pdf')) {
      assert.deepEqual(event[2], { page: 1, bbox: region.bbox, artifact_id: 12, generation: 2,
        source_sha256: hash, knowledge_base_id: 7 })
    } else {
      assert.deepEqual(event[2], { section: 'body' })
      const preview = useDocumentPreview()
      await preview.open(event[1], event[2], 7)
      assert.equal(preview.data.value.text, '普通原文')
      assert.equal(new URL(calls.at(-1), 'http://localhost').searchParams.has('artifact_id'), false)
      preview.close()
    }
    instance.close()
  }
})

test('compiled preview panel renders bounded accessible region controls and original-page highlight', async () => {
  const filename = new URL('./src/features/documents/DocumentPreviewPanel.vue', import.meta.url)
  const component = (await import(await loadPanel(filename))).default
  const pageRegions = Array.from({ length: 45 }, (_, index) => ({ ...region, figure_id: `9:pdf:p1:image:${index + 1}` }))
  const content = payload({ name: '<script>untrusted()</script>', currentPage: 1, imageUrl: 'blob:synthetic',
    pages: [{ page: 1, image_regions: pageRegions }], focus: { page: 1, bbox: region.bbox } })
  const html = await renderToString(createSSRApp(component, { preview: content, loading: false, error: '' }))
  assert.match(html, /class="preview-toolbar"/)
  assert.match(html, /class="file-name-label"/)
  assert.match(html, /aria-label="上一页"/)
  assert.match(html, /aria-label="下一页"/)
  assert.match(html, /aria-label="关闭原文预览"/)
  assert.match(html, /第 1 页 · 已高亮/)
  assert.equal((html.match(/aria-label="定位第 1 页图像区域 /g) || []).length, 20)
  assert.match(html, /下一组区域/)
  assert.match(html, /内容尚未审核/)
  assert.match(html, /系统未生成图片摘要/)
  assert.match(html, /class="pdf-highlight"/)
  assert.match(html, /left:10%;top:20%/)
  assert.match(html, /&lt;script&gt;/)
  assert.doesNotMatch(html, /<script>/)
  const pending = await renderToString(createSSRApp(component, { preview: null, loading: true, error: '' }))
  assert.match(pending, /role="status"/)
  const denied = await renderToString(createSSRApp(component, { preview: null, loading: false, error: '访问已撤销' }))
  assert.match(denied, /role="alert"/)
  assert.doesNotMatch(denied, /pdf-page|图像区域 1/)
  const legacy = await renderToString(createSSRApp(component, { preview: { ...content,
    image_regions_version: null, pages: [{ page: 1 }] }, loading: false, error: '', embedded: true }))
  assert.doesNotMatch(legacy, /未记录图像区域|0 处原文图像|本页图像区域|下一组区域|关闭原文预览/)
})

test('goToPage jumps directly to any valid page with full snapshot binding and rejects invalid targets', async () => {
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    if (url.includes('representation=image')) return png()
    const params = new URL(url, 'http://localhost').searchParams
    const page = Number(params.get('page') || 1)
    return json(payload({ page_count: 198, image_regions_version: null, pages: [{ page }] }))
  }
  const preview = useDocumentPreview()
  await preview.open(9, {}, 7)
  assert.equal(preview.data.value?.currentPage, 1)

  for (const invalid of [0, -1, 199, 1.5, NaN, 1]) {
    const before = calls.length
    await preview.goToPage(invalid)
    assert.equal(calls.length, before)
  }

  await preview.goToPage(120)
  assert.equal(preview.data.value?.currentPage, 120)
  const imageParams = new URL(calls.at(-1), 'http://localhost').searchParams
  assert.equal(imageParams.get('page'), '120')
  assert.equal(imageParams.get('snapshot_sha256'), snapshot)
  assert.equal(imageParams.get('artifact_id'), '12')
  assert.equal(imageParams.get('generation'), '2')

  globalThis.fetch = async url => url.includes('representation=image') ? { ok: false, status: 403 }
    : json(payload({ page_count: 198, image_regions_version: null, pages: [{ page: 50 }] }))
  await preview.goToPage(50)
  assert.equal(preview.data.value, null)
  assert.match(preview.error.value, /权限/)
  preview.close()
})

test('preview panel renders page jump controls, scrubber and 20-segment lazy batching', async () => {
  const filename = new URL('./src/features/documents/DocumentPreviewPanel.vue', import.meta.url)
  const component = (await import(await loadPanel(filename))).default

  const pdfHtml = await renderToString(createSSRApp(component, {
    preview: payload({ name: '规范.pdf', page_count: 198, currentPage: 5, imageUrl: 'blob:p5', image_regions_version: null, pages: [{ page: 5 }] }),
    loading: false,
    imageLoading: false,
    error: '',
  }))
  assert.match(pdfHtml, /aria-label="输入页码跳转"/)
  assert.match(pdfHtml, /aria-label="拖动滑块快速翻页"/)
  assert.match(pdfHtml, /\/ 198/)

  const segments = Array.from({ length: 50 }, (_, index) => ({ chunk: `c-${index + 1}`, text: `第 ${index + 1} 段唯一内容标识` }))
  const docHtml = await renderToString(createSSRApp(component, {
    preview: {
      id: 10, knowledge_base_id: 7, source_sha256: hash, name: '巡护方案.docx', version: 1,
      content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
      preview_available: true, segments, text: segments.map(s => s.text).join('\n\n'),
    },
    loading: false,
    error: '',
  }))
  assert.equal((docHtml.match(/class="preview-segment"/g) || []).length, 20)
  assert.match(docHtml, /第 20 段唯一内容标识/)
  assert.doesNotMatch(docHtml, /第 21 段唯一内容标识/)
  assert.match(docHtml, /已显示 20 \/ 共 50 段 · 继续加载下 20 段/)
})

test('cited legacy Word preview marks converted text under its original name and source', async () => {
  const calls = []
  const body = { id: 10, knowledge_base_id: 7, source_sha256: hash, name: '巡护方案.doc', version: 1,
    content_type: 'application/msword', preview_available: true, focus_chunk: 'office-2',
    segments: [{ chunk: 'office-1', text: '巡护说明' }, { chunk: 'office-2', text: '工作压力 3.25 MPa' }] }
  globalThis.fetch = async url => { calls.push(url); return json(body) }
  const preview = useDocumentPreview()
  await preview.open(10, { source_chunk_id: 'office-2' }, 7)
  assert.equal(calls.length, 1)
  assert.equal(new URL(calls[0], 'http://localhost').searchParams.get('chunk'), 'office-2')
  assert.equal(preview.data.value?.source_sha256, hash)
  const componentUrl = new URL('./src/features/documents/DocumentPreviewPanel.vue', import.meta.url)
  const component = (await import(await loadPanel(componentUrl))).default
  const html = await renderToString(createSSRApp(component, {
    preview: preview.data.value, loading: false, imageLoading: false, error: '',
  }))
  assert.match(html, /巡护方案\.doc/)
  assert.match(html, /preview-segment-focus[^>]*>[\s\S]*?工作压力 3\.25 MPa/)
  assert.doesNotMatch(html, /PDF 页导航/)
  preview.close()
})

test('file name label does not stretch start segment away from end segment in wide rows', async () => {
  const [labelSource, workspaceSource] = await Promise.all([
    readFile(new URL('./src/features/documents/FileNameLabel.vue', import.meta.url), 'utf8'),
    readFile(new URL('./src/features/documents/FileWorkspace.vue', import.meta.url), 'utf8'),
  ])
  assert.match(labelSource, /\.file-name-start\s*\{[^}]*flex:\s*0 1 auto;[^}]*white-space:\s*pre;/)
  assert.doesNotMatch(labelSource, /\.file-name-start\s*\{[^}]*flex:\s*1 1 auto;/)
  assert.match(workspaceSource, /\.ws-file-copy :deep\(\.file-name-end\)\s*\{[^}]*flex:\s*0 0 auto;[^}]*white-space:\s*pre;/)
})
