import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useRuntimeStatus } from './src/features/operations/useRuntimeStatus.ts'

test('a late runtime response cannot display a previous knowledge base', async () => {
  let release
  globalThis.fetch = () => new Promise(resolve => { release = resolve })
  const work = useRuntimeStatus(); work.setScope('7'); const pending = work.refresh()
  work.setScope('8'); release({ ok: true, json: async () => ({ knowledge_base_id: 7, groups: { parsing: {} } }) })
  await pending; assert.equal(work.snapshot.value, null)
})
test('failed runtime queries clear stale state and report unavailable rather than healthy', async () => {
  const work = useRuntimeStatus(); work.setScope('7')
  work.snapshot.value = { groups: { parsing: { counts: { failed: 9 } } } }
  globalThis.fetch = async () => ({ ok: false, status: 503 })
  await work.refresh(); assert.equal(work.snapshot.value, null); assert.match(work.error.value, /不可用/)
})
