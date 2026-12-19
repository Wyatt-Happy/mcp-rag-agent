import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useKnowledgeGraph } from './src/features/knowledgeGraph/useKnowledgeGraph.ts'
import { seedPoint, settleLayout, stepLayout } from './src/features/knowledgeGraph/forceLayout.ts'

const box = { width: 960, height: 640 }
const evidence = { version_id: 1, document_id: 1, locator: { section: '1' } }
const digest = character => character.repeat(64)
function graph(ids, edges = [], fingerprint = digest('a')) {
  return { nodes: ids.map(id => ({ id, type: 'term', name: `n${id}`, aliases: [{ id: id * 10, name: `n${id}`, evidence }] })),
    edges: edges.map(([a, b], index) => ({ id: index + 1, subject_id: a, predicate: 'references', object_id: b, evidence })),
    truncated: false, fingerprint }
}
const reply = body => ({ ok: true, status: 200, json: async () => body })

test('unchanged fingerprint keeps the picture; changes keep old positions and mark new nodes', async () => {
  const work = useKnowledgeGraph(box)
  globalThis.fetch = async () => reply(graph([1, 2], [[1, 2]]))
  assert.equal(await work.refresh(), true)
  const before = { ...work.points.get(1) }
  assert.equal(await work.refresh(), false)
  globalThis.fetch = async () => reply(graph([1, 2, 3], [[1, 2], [2, 3]], digest('b')))
  assert.equal(await work.refresh(), true)
  assert.deepEqual({ x: work.points.get(1).x, y: work.points.get(1).y }, { x: before.x, y: before.y })
  assert.deepEqual([...work.entering.value], [3])
  globalThis.fetch = async () => reply(graph([1], [], digest('c')))
  await work.refresh()
  assert.deepEqual([...work.points.keys()], [1])
})

test('a late response from before a reset cannot overwrite the new owner', async () => {
  let release
  globalThis.fetch = () => new Promise(resolve => { release = resolve })
  const work = useKnowledgeGraph(box)
  const pending = work.refresh(); work.reset()
  release(reply(graph([7])))
  assert.equal(await pending, false)
  assert.equal(work.graph.value, null)
})

test('malformed or unauthorised responses never show a graph', async () => {
  const work = useKnowledgeGraph(box)
  globalThis.fetch = async () => reply({ nodes: [], edges: [] })
  await work.refresh(); assert.equal(work.state.value, 'malformed'); assert.equal(work.graph.value, null)
  globalThis.fetch = async () => ({ ok: false, status: 401, json: async () => ({}) })
  await work.refresh(); assert.equal(work.state.value, 'expired')
})

test('force layout separates nodes, pulls linked ones together and settles', () => {
  const points = new Map([1, 2, 3, 4, 5].map(id => [id, seedPoint(id, box)]))
  const links = [[1, 2], [3, 4]]
  settleLayout(points, links, box)
  const distance = (a, b) => Math.hypot(points.get(a).x - points.get(b).x, points.get(a).y - points.get(b).y)
  assert.ok(distance(1, 2) < distance(1, 3) && distance(3, 4) < distance(2, 5))
  assert.ok(Math.min(distance(1, 5), distance(1, 3)) > 40)
  assert.ok(stepLayout(points, links, box) < 1)
  for (const point of points.values()) assert.ok(point.x >= 30 && point.x <= 930 && point.y >= 30 && point.y <= 610)
})
