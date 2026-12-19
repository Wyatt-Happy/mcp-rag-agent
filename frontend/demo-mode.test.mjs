import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { DEMO_DOCUMENTS, DEMO_GRAPH, DEMO_GROUPS, DEMO_MODELS, INITIAL_DEMO_CONVERSATIONS } from './src/demo/demoFixtures.ts'
import { isPersonalGraph } from './src/features/knowledgeGraph/workspaceGraph.ts'
import { isWorkspaceGroupCandidate } from './src/features/conversation/projectScopes.ts'
import { isConversationRunArtifacts } from './src/features/conversation/conversationArtifacts.ts'
import { SYMBOL_OUTLINES, SYMBOL_STROKES } from './src/ui/brandSymbol.ts'

const root = fileURLToPath(new URL('.', import.meta.url))

test('Star-Orbit Crystal Core emblem has paired outlines and meteor strokes', () => {
  assert.equal(SYMBOL_OUTLINES.length, 3)
  assert.equal(SYMBOL_STROKES.length, 3)
  for (const d of SYMBOL_OUTLINES) {
    assert.ok(d.startsWith('M') && d.endsWith('Z') && d.length > 40)
  }
  for (const stroke of SYMBOL_STROKES) {
    assert.ok(stroke.d.startsWith('M') && stroke.w > 0)
  }
})

test('Demo knowledge graph, groups, documents, models and artifacts pass strict frontend guards', () => {
  assert.equal(isPersonalGraph(DEMO_GRAPH), true)
  assert.ok(DEMO_GRAPH.nodes.length >= 20)
  assert.ok(DEMO_GRAPH.edges.length >= 30)
  for (const group of DEMO_GROUPS) {
    assert.equal(isWorkspaceGroupCandidate(group), true)
  }
  assert.ok(DEMO_DOCUMENTS.length >= 6)
  for (const doc of DEMO_DOCUMENTS) {
    assert.match(doc.sha256, /^[a-f0-9]{64}$/)
    assert.match(doc.snapshot_sha256, /^[a-f0-9]{64}$/)
  }
  assert.ok(DEMO_MODELS.length >= 3)
  for (const conv of INITIAL_DEMO_CONVERSATIONS) {
    for (const turn of conv.turns) {
      assert.equal(isConversationRunArtifacts(turn.artifacts), true)
    }
  }
})

test('The app has a local favicon and loads fixtures only in a dedicated demo build', async () => {
  const html = await readFile(join(root, 'index.html'), 'utf8')
  assert.match(html, /<title>MCP RAG Agent<\/title>/)
  assert.match(html, /href="\/favicon\.svg"/)
  const entry = await readFile(join(root, 'src/main.ts'), 'utf8')
  assert.match(entry, /if \(import\.meta\.env\.MODE === 'demo'\) \{\s*const .* = await import\('\.\/demo\/installDemoMode'\)/)
  assert.doesNotMatch(entry, /location\.(hash|search)/)
})
