import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { useDocumentStructure } from './src/features/documents/useDocumentStructure.ts'

const hash = 'a'.repeat(64)
const section = { title: '总则', anchor_chunk_id: 10, depth: 1 }
const parent = { chunk_id: 'evidence:20', label: '父块 2', has_children: true, content_kind: 'parent' }

test('details drawer mounts the structure workbench with the selected artifact scope', async () => {
  const source = await readFile(new URL('./src/features/documents/DocumentDetailsDrawer.vue', import.meta.url), 'utf8')
  assert.match(source, /import DocumentStructurePanel from '\.\/DocumentStructurePanel\.vue'/)
  assert.match(source, /<DocumentStructurePanel v-if="data\.artifact"[\s\S]*:version-id="data\.version\.id"/)
  for (const prop of [':library-id="data.version.knowledge_base_id"', ':artifact-id="data.artifact.id"',
    ':generation="data.artifact.generation"', ':source-sha256="data.version.sha256"']) assert.ok(source.includes(prop))
  assert.match(source, /@chunk="locateStructureChunk"/)
  assert.match(source, /function locateStructureChunk\(reference: string\) \{ void goToChunk\(reference\) \}/)
})

function payload(overrides = {}) {
  return { version_id: 9, knowledge_base_id: 7, version_sha256: hash,
    artifact: { id: 12, generation: 2 }, path: [], node_chunk_id: null, depth: 0,
    parent_chunk_id: null, sections: [section], chunks: [parent],
    sections_offset: 0, chunks_offset: 0, sections_has_next: true, chunks_has_next: true,
    ...overrides }
}
function reply(value) { return { ok: true, json: async () => value } }

test('structure opens explicitly and pins scope, artifact, source and real section anchor', async () => {
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    const params = new URL(url, 'http://localhost').searchParams
    const node = params.get('node_chunk_id')
    return reply(node ? payload({ path: ['总则'], node_chunk_id: 10, depth: 1, sections: [], chunks: [],
      sections_has_next: false, chunks_has_next: false }) : payload())
  }
  const structure = useDocumentStructure()
  assert.equal(calls.length, 0)
  await structure.open(9, 7, 12, 2, hash)
  assert.ok(structure.data.value, 'authorized structure is loaded on explicit open')
  assert.equal(structure.data.value.sections[0].title, '总则')
  await structure.enterSection(section)
  const params = new URL(calls.at(-1), 'http://localhost').searchParams
  assert.equal(params.get('knowledge_base_id'), '7')
  assert.equal(params.get('artifact_id'), '12')
  assert.equal(params.get('node_chunk_id'), '10')
  assert.equal(params.get('depth'), '1')
  assert.deepEqual(structure.data.value.path, ['总则'])
  await structure.back()
  assert.deepEqual(structure.data.value.path, [])
  structure.close()
  assert.equal(structure.data.value, null)
  assert.deepEqual(structure.trail.value, [])
})

test('parent expansion and each pager retain the current node scope', async () => {
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    const params = new URL(url, 'http://localhost').searchParams
    return reply(params.has('parent_chunk_id') ? payload({ sections: [], parent_chunk_id: 'evidence:20',
      chunks: [{ chunk_id: 'evidence:21', label: '证据块 3', has_children: false, content_kind: 'child' }],
      chunks_offset: Number(params.get('chunks_offset')), sections_offset: Number(params.get('sections_offset')) }) : payload())
  }
  const structure = useDocumentStructure()
  await structure.open(9, 7, 12, 2, hash)
  await structure.changePage('sections', -1)
  await structure.enterSection({ ...section, anchor_chunk_id: 99 })
  assert.equal(calls.length, 1)
  await structure.enterParent(parent)
  await structure.changePage('chunks', 1)
  const params = new URL(calls.at(-1), 'http://localhost').searchParams
  assert.equal(params.get('parent_chunk_id'), '20')
  assert.equal(params.get('chunks_offset'), '20')
  assert.equal(params.get('artifact_id'), '12')
  assert.equal(structure.data.value.chunks_offset, 20)
})

test('late response after close, cancel or switching source cannot repopulate structure', async () => {
  const pending = []
  globalThis.fetch = (url, options) => new Promise(resolve => pending.push({ url, options, resolve }))
  const structure = useDocumentStructure()
  const old = structure.open(9, 7, 12, 2, hash)
  const current = structure.open(10, 8, 13, 3, hash)
  assert.equal(pending[0].options.signal.aborted, true)
  pending[1].resolve(reply(payload({ version_id: 10, knowledge_base_id: 8, artifact: { id: 13, generation: 3 } })))
  await current
  pending[0].resolve(reply(payload())); await old
  assert.equal(structure.data.value.version_id, 10)
  const cancelled = structure.open(9, 7, 12, 2, hash)
  structure.cancel()
  assert.equal(pending[2].options.signal.aborted, true)
  assert.equal(structure.loading.value, false)
  pending[2].resolve(reply(payload())); await cancelled
  assert.equal(structure.data.value, null)
  assert.match(structure.error.value, /取消/)
  const closed = structure.open(9, 7, 12, 2, hash)
  structure.close()
  pending[3].resolve(reply(payload())); await closed
  assert.equal(structure.data.value, null)
  assert.equal(structure.error.value, '')
})

test('denied, altered source, generation, path or oversized pages clear old navigation', async () => {
  for (const change of [null, { knowledge_base_id: 8 }, { version_sha256: 'b'.repeat(64) },
      { artifact: { id: 12, generation: 3 } }, { path: ['unrequested'] },
      { sections: Array(21).fill(section) }, { chunks: [{ ...parent, chunk_id: 'evidence:0' }] }]) {
    const structure = useDocumentStructure()
    globalThis.fetch = async () => reply(payload())
    await structure.open(9, 7, 12, 2, hash)
    globalThis.fetch = async () => change ? reply(payload(change)) : { ok: false }
    await structure.refresh()
    assert.equal(structure.data.value, null)
    assert.deepEqual(structure.trail.value, [])
    assert.equal(structure.unavailable.value, true)
    assert.ok(structure.error.value)
  }
})

test('invalid initial identities and source fingerprint do not send a request', async () => {
  let calls = 0
  globalThis.fetch = async () => { calls += 1; return reply(payload()) }
  const structure = useDocumentStructure()
  for (const context of [[0, 7, 12, 2, hash], [9, 7, 12, 0, hash], [9, 7, 12, 2, 'bad']]) {
    await structure.open(...context)
    assert.equal(structure.data.value, null)
    assert.ok(structure.error.value)
  }
  assert.equal(calls, 0)
})
