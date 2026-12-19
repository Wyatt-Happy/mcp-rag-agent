import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useDocumentPreview } from './src/features/documents/useDocumentPreview.ts'

const source = 'a'.repeat(64), snapshot = 'b'.repeat(64)
const binding = { artifact_id: 20, generation: 1, source_sha256: source, knowledge_base_id: 2 }
function metadata(changes = {}) {
  return { id: 12, knowledge_base_id: 2, source_sha256: source, name: 'official-source.pdf', version: 1,
    content_type: 'application/pdf', preview_available: true,
    artifact: { id: 20, generation: 1, parser_version: 'mineru-official-sdk/v1' }, snapshot_sha256: snapshot,
    image_regions_version: null, coordinate_space: 'rotated_cropbox/v1',
    render_version: 'pypdfium2-visible-cropbox-v1', page_count: 198,
    pages: [{ page: 7, width: 500, height: 700, rotation: 0, coordinate_origin: [0, 0],
      frame: { media_box_pdf: [0, 0, 600, 800], crop_box_pdf: [50, 50, 550, 750],
        visible_box_pdf: [50, 50, 550, 750], rotation: 0, width: 500, height: 700,
        pdf_to_page: [1, 0, 0, -1, -50, 750], page_to_pdf: [1, 0, 0, -1, 50, 750],
        parser_box: [50, 50, 550, 750] } }],
    focus: { page: 7, bbox: [.1, .2, .7, .8] }, ...changes }
}
function server(payload, imageSnapshot = snapshot) {
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options })
    return url.includes('representation=image')
      ? { ok: true, headers: new Headers({ 'Content-Type': 'image/png', 'X-MCP-Preview-Snapshot': imageSnapshot }),
          blob: async () => new Blob(['synthetic PNG'], { type: 'image/png' }) }
      : { ok: true, json: async () => payload }
  }
  return calls
}

test('official visible-frame preview without optional image regions keeps frozen citation and PNG binding', async () => {
  const calls = server(metadata()), preview = useDocumentPreview()
  await preview.open(12, { preview_binding: binding, page: 7, bbox: [.1, .2, .7, .8] }, 2)
  assert.equal(preview.error.value, '')
  assert.ok(preview.data.value?.imageUrl)
  assert.equal(preview.data.value.image_regions_version, null)
  assert.equal(preview.data.value.currentPage, 7)
  assert.deepEqual(preview.data.value.focus, { page: 7, bbox: [.1, .2, .7, .8] })
  assert.equal(calls.length, 2)
  const params = new URL(calls[1].url, 'http://localhost').searchParams
  for (const [key, value] of Object.entries({ ...binding, snapshot_sha256: snapshot, page: 7 })) {
    assert.equal(params.get(key), String(value))
  }
  assert.equal(calls[1].options.cache, 'no-store')
  preview.close()
})

test('geometry and optional image-schema combinations remain strict before raster requests', async () => {
  for (const changes of [
    { coordinate_space: 'unknown-frame/v1' },
    { coordinate_space: null },
    { render_version: 'pypdfium2-media-box-v1' },
    { render_version: undefined },
    { image_regions_version: 'pdf-embedded-image-regions/v1' },
    { image_regions_version: 'pdf-embedded-image-regions/v2', coordinate_space: null, render_version: 'pypdfium2-media-box-v1' },
    { image_regions_version: 'unknown/v9' },
  ]) {
    const calls = server(metadata(changes)), preview = useDocumentPreview()
    await preview.open(12, { preview_binding: binding, page: 7 }, 2)
    assert.equal(preview.data.value, null, JSON.stringify(changes))
    assert.equal(calls.length, 1)
    assert.ok(preview.error.value)
    preview.close()
  }
})

test('official no-regions geometry never relaxes artifact, source, focus, or PNG snapshot checks', async () => {
  for (const changes of [
    { source_sha256: 'c'.repeat(64) },
    { artifact: { id: 21, generation: 1 } },
    { focus: { page: 7, bbox: [.1, .2, .9, .8] } },
    { coordinate_space: 'rotated_cropbox/v1', render_version: 'pypdfium2-visible-cropbox-v1', png: true },
  ]) {
    const calls = server(metadata(changes), changes.png ? 'c'.repeat(64) : snapshot)
    const preview = useDocumentPreview()
    await preview.open(12, { preview_binding: binding, page: 7, bbox: [.1, .2, .7, .8] }, 2)
    assert.equal(preview.data.value, null)
    assert.equal(calls.length, changes.png ? 2 : 1)
    assert.ok(preview.error.value)
    preview.close()
  }
})
