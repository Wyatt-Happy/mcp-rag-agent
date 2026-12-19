import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useDocumentPreview } from './src/features/documents/useDocumentPreview.ts'

const source = 'a'.repeat(64)
const snapshot = 'b'.repeat(64)
const binding = { artifact_id: 12, generation: 2, source_sha256: source, knowledge_base_id: 7 }

function metadata(pageCount) {
  return { id: 9, knowledge_base_id: 7, source_sha256: source, name: 'large.pdf', version: 1,
    content_type: 'application/pdf', preview_available: true, artifact: { id: 12, generation: 2 },
    snapshot_sha256: snapshot, image_regions_version: null, page_count: pageCount,
    pages: [{ page: pageCount }], focus: null }
}

test('709-page and 1000-page PDFs preview their last original page with the frozen binding', async () => {
  for (const pageCount of [709, 1000]) {
    const calls = []
    globalThis.fetch = async (url, options) => {
      calls.push({ url, options })
      return url.includes('representation=image')
        ? { ok: true, headers: new Headers({ 'Content-Type': 'image/png', 'X-MCP-Preview-Snapshot': snapshot }),
            blob: async () => new Blob(['synthetic image'], { type: 'image/png' }) }
        : { ok: true, json: async () => metadata(pageCount) }
    }
    const preview = useDocumentPreview()
    await preview.open(9, { ...binding, page: pageCount }, 7)
    assert.equal(preview.error.value, '')
    assert.equal(preview.data.value?.currentPage, pageCount)
    assert.ok(preview.data.value?.imageUrl)
    assert.equal(calls.length, 2)
    const params = new URL(calls[1].url, 'http://localhost').searchParams
    for (const [name, value] of Object.entries({ ...binding, page: pageCount, snapshot_sha256: snapshot })) {
      assert.equal(params.get(name), String(value))
    }
    assert.equal(calls[1].options.credentials, 'same-origin')
    assert.equal(calls[1].options.cache, 'no-store')
    preview.close()
  }
})

test('PDFs over 1000 pages or with invalid counts remain rejected before any page-image request', async () => {
  for (const pageCount of [1001, 2000, 0, 709.5, NaN, Infinity]) {
    const calls = []
    globalThis.fetch = async url => { calls.push(url); return { ok: true, json: async () => metadata(pageCount) } }
    const preview = useDocumentPreview()
    await preview.open(9, {}, 7)
    assert.equal(preview.data.value, null)
    assert.match(preview.error.value, /PDF解析记录不可用/)
    assert.equal(calls.length, 1)
    preview.close()
  }
})
