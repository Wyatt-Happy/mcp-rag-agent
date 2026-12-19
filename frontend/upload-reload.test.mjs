import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useUploadQueue } from './src/features/uploads/useUploadQueue.ts'

const partSize = 1024 * 1024
const csrf = async () => ({ 'X-CSRFToken': 'reload-csrf' })
function reloadServer() {
  const stored = new Map(); const sessions = new Map(); const calls = []; const tokens = new Map()
  const storage = { getItem: key => stored.get(key) ?? null,
    setItem: (key, value) => stored.set(key, value), removeItem: key => stored.delete(key) }
  let lost = ''; let denied = false
  globalThis.sessionStorage = storage
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, ...options })
    if (denied) return { ok: false, status: 404 }
    if (url === '/api/documents/upload-sessions/') {
      const data = JSON.parse(options.body); const key = options.headers['Idempotency-Key']
      const id = tokens.get(key) || sessions.size + 1
      tokens.set(key, id)
      if (!sessions.has(id)) sessions.set(id, { ...data, id, owner_id: Number(options.headers['X-Upload-Owner']), received_size: 0, status: 'uploading' })
      if (lost === 'create') { lost = ''; throw new Error('lost create') }
      return { ok: true, json: async () => ({ id }) }
    }
    const id = Number(url.match(/upload-sessions\/(\d+)\//)?.[1]); const session = sessions.get(id)
    if (!session || Number(options.headers['X-Upload-Owner']) !== session.owner_id) return { ok: false, status: 404 }
    if (options.method === 'PATCH') {
      assert.equal(Number(options.headers['Upload-Offset']), session.received_size)
      session.received_size += options.body.size
      if (lost === 'part') { lost = ''; throw new Error('lost part') }
    }
    if (options.method === 'POST') {
      session.status = 'finished'; session.completed_version_id = 100 + id
      if (lost === 'finish') { lost = ''; throw new Error('lost finish') }
    }
    if (options.method === 'DELETE' && session.status !== 'finished') session.status = 'cancelled'
    return { ok: true, json: async () => options.method === 'POST' ? { id: session.completed_version_id } : { ...session } }
  }
  return { stored, storage, sessions, calls, lose: value => { lost = value }, revoke: () => { denied = true } }
}
async function openQueue(owner = 1, library = 7, completed = () => {}) {
  const queue = useUploadQueue(csrf, completed)
  await queue.openScope(owner, library)
  return queue
}

test('reload reselects the original file and recovers the server confirmed lost part', async () => {
  const server = reloadServer(); server.lose('part')
  const file = new File(['a'.repeat(partSize) + 'tail'], 'original.txt')
  const first = await openQueue(); await first.addFiles([file], 7); await first.suspend()
  const recovered = await openQueue(); const entry = recovered.entries.value[0]
  assert.equal(entry.state, 'awaiting_file'); assert.equal(entry.received, partSize)
  await recovered.reattach(entry.id, file)
  assert.equal(entry.state, 'received'); assert.equal(server.sessions.size, 1)
  assert.deepEqual(server.calls.filter(call => call.method === 'PATCH').map(call => Number(call.headers['Upload-Offset'])), [0, partSize])
})

test('same name and size with a changed unuploaded tail never resumes', async () => {
  const server = reloadServer(); server.lose('part')
  const first = await openQueue()
  await first.addFiles([new File(['a'.repeat(partSize) + 'tail'], 'original.txt')], 7)
  const recovered = await openQueue(); const before = server.calls.filter(call => call.method === 'PATCH').length
  await recovered.reattach(recovered.entries.value[0].id, new File(['a'.repeat(partSize) + 'evil'], 'original.txt'))
  assert.equal(recovered.entries.value[0].state, 'awaiting_file')
  assert.match(recovered.entries.value[0].error, /不一致|不匹配/)
  assert.equal(server.calls.filter(call => call.method === 'PATCH').length, before)
})

test('lost creation response survives reload using the exact original token', async () => {
  const server = reloadServer(); server.lose('create'); const file = new File(['source'], 'source.txt')
  const first = await openQueue(); await first.addFiles([file], 7)
  const recovered = await openQueue(); await recovered.reattach(recovered.entries.value[0].id, file)
  const creates = server.calls.filter(call => call.url === '/api/documents/upload-sessions/')
  assert.equal(creates[0].headers['Idempotency-Key'], creates[1].headers['Idempotency-Key'])
  assert.equal(server.sessions.size, 1); assert.equal(recovered.entries.value[0].state, 'received')
})

test('lost final response recovers the committed version without original File or duplicate finalize', async () => {
  const server = reloadServer(); server.lose('finish'); const completed = []
  const first = await openQueue(); await first.addFiles([new File(['source'], 'source.txt')], 7)
  const recovered = await openQueue(1, 7, entry => completed.push(entry.versionId))
  assert.equal(recovered.entries.value[0].state, 'received'); assert.deepEqual(completed, [101])
  assert.equal(server.calls.filter(call => call.method === 'POST' && call.url !== '/api/documents/upload-sessions/').length, 1)
})

test('records are isolated by current server user and selected knowledge base', async () => {
  const server = reloadServer(); server.lose('part')
  const first = await openQueue(); await first.addFiles([new File(['source'], 'private.txt')], 7)
  const before = server.calls.length
  assert.equal((await openQueue(2, 7)).entries.value.length, 0)
  assert.equal((await openQueue(1, 8)).entries.value.length, 0)
  assert.equal(server.calls.length, before)
})

test('revocation prevents restored names from being shown or new bytes sent', async () => {
  const server = reloadServer(); server.lose('part')
  const first = await openQueue(); await first.addFiles([new File(['source'], 'private.txt')], 7)
  server.revoke(); const before = server.calls.filter(call => call.method === 'PATCH').length
  const recovered = await openQueue()
  assert.equal(recovered.entries.value.length, 0)
  assert.equal(server.calls.filter(call => call.method === 'PATCH').length, before)
})

test('legacy source without server fingerprint cannot be restored safely', async () => {
  const server = reloadServer(); server.lose('part')
  const first = await openQueue(); await first.addFiles([new File(['source'], 'source.txt')], 7)
  server.sessions.get(1).source_fingerprint = ''
  const recovered = await openQueue()
  assert.equal(recovered.entries.value.length, 0)
  assert.match(recovered.persistenceError.value, /指纹|旧会话/)
})

test('storage failure is visible while the current in-memory upload can complete', async () => {
  reloadServer(); globalThis.sessionStorage.setItem = () => { throw new Error('storage full') }
  const queue = await openQueue(); await queue.addFiles([new File(['source'], 'source.txt')], 7)
  assert.equal(queue.entries.value[0].state, 'received')
  assert.match(queue.persistenceError.value, /保存|刷新/)
})

test('suspend preserves a server session and switching libraries does not cancel it', async () => {
  const server = reloadServer(); server.lose('part')
  const queue = await openQueue(); await queue.addFiles([new File(['source'], 'source.txt')], 7)
  await queue.openScope(1, 8)
  assert.equal(queue.entries.value.length, 0); assert.equal(server.sessions.get(1).status, 'uploading')
  assert.equal(server.calls.filter(call => call.method === 'DELETE').length, 0)
  await queue.openScope(1, 7); assert.equal(queue.entries.value[0].state, 'awaiting_file')
})

test('fingerprinting reads bounded slices instead of the full source buffer', async () => {
  reloadServer(); const file = new File(['a'.repeat(partSize + 1)], 'bounded.txt')
  file.arrayBuffer = () => { throw new Error('whole file read') }
  const originalSlice = file.slice.bind(file); const sizes = []
  file.slice = (start, end) => { sizes.push(end - start); return originalSlice(start, end) }
  const queue = await openQueue(); await queue.addFiles([file], 7)
  assert.equal(queue.entries.value[0].state, 'received'); assert.ok(sizes.every(size => size <= partSize))
  assert.match(queue.entries.value[0].fingerprint, /^sha256-parts-v1:[a-f0-9]{64}$/)
})

test('a late old-library creation response cannot update the new scope or notify it', async () => {
  const server = reloadServer(); const originalFetch = globalThis.fetch; let release
  globalThis.fetch = (url, options) => url === '/api/documents/upload-sessions/'
    ? new Promise(resolve => { release = () => originalFetch(url, options).then(resolve) }) : originalFetch(url, options)
  const completed = []; const queue = await openQueue(1, 7, entry => completed.push(entry))
  const pending = queue.addFiles([new File(['source'], 'source.txt')], 7)
  while (!release) await new Promise(resolve => setImmediate(resolve))
  await queue.openScope(1, 8); release(); await pending
  assert.equal(queue.entries.value.length, 0); assert.equal(completed.length, 0)
  assert.equal(server.calls.filter(call => call.method === 'PATCH').length, 0)
  await queue.openScope(1, 7); assert.equal(queue.entries.value[0].state, 'awaiting_file')
})

test('a locally cancelled queued file is not recreated after refresh', async () => {
  const server = reloadServer()
  globalThis.sessionStorage.setItem('mcp-rag:uploads:v1:1:7', JSON.stringify({
    schema: 1, ownerId: 1, libraryId: 7,
    entries: [{ id: 'cancelled-local', name: 'cancel-before-create.txt', size: 6,
      ownerId: 1, libraryId: 7, contentType: 'text/plain',
      fingerprint: 'sha256-parts-v1:' + '0'.repeat(64), received: 0,
      sessionId: null, state: 'cancelled', error: '', versionId: null }],
  }))
  const callsBeforeReload = server.calls.length
  const recovered = await openQueue()
  assert.equal(recovered.entries.value.length, 0)
  assert.equal(server.calls.length, callsBeforeReload)
  assert.equal(server.sessions.size, 0)
})

test('MinerU choice survives reload and reattachment without reverting to the current selector', async () => {
  const server = reloadServer(); server.lose('part')
  const file = new File(['%PDF synthetic source'], 'synthetic.pdf')
  const first = await openQueue(); await first.addFiles([file], 7, undefined, 'mineru')
  const recovered = await openQueue(); const entry = recovered.entries.value[0]
  assert.deepEqual(entry.processOverrides, { parser_engine: 'mineru', fallback_parser: '' })
  await recovered.reattach(entry.id, file)
  assert.equal(entry.state, 'received')
  const finalized = server.calls.find(call => call.method === 'POST' && call.url !== '/api/documents/upload-sessions/')
  assert.deepEqual(JSON.parse(finalized.body).process_overrides, entry.processOverrides)
})

test('server parser drift, missing configuration and stripped new record fail before sending bytes', async () => {
  for (const mutation of ['server_change', 'server_missing', 'record_missing', 'secret_field']) {
    const server = reloadServer(); server.lose('part')
    const first = await openQueue()
    await first.addFiles([new File(['%PDF synthetic source'], 'synthetic.pdf')], 7, undefined, 'mineru')
    const key = 'mcp-rag:uploads:v1:1:7'
    const saved = JSON.parse(server.stored.get(key))
    if (mutation === 'server_change') server.sessions.get(1).process_overrides = { parser_engine: 'pdfplumber', fallback_parser: '' }
    else if (mutation === 'server_missing') delete server.sessions.get(1).process_overrides
    else if (mutation === 'record_missing') delete saved.entries[0].processOverrides
    else saved.entries[0].processOverrides = { parser_engine: 'mineru', api_key: 'forbidden-config-value' }
    server.stored.set(key, JSON.stringify(saved))
    const before = server.calls.filter(call => call.method === 'PATCH' || call.method === 'POST').length
    const recovered = await openQueue()
    assert.equal(recovered.entries.value.length, 0, mutation)
    assert.match(recovered.persistenceError.value, /配置|解析/, mutation)
    assert.equal(server.calls.filter(call => call.method === 'PATCH' || call.method === 'POST').length, before, mutation)
    assert.ok(!recovered.persistenceError.value.includes('forbidden-config-value'))
  }
})

test('legacy records without a parser are restored only against the server empty override', async () => {
  for (const serverOverrides of [{}, { parser_engine: 'mineru' }]) {
    const server = reloadServer(); server.lose('part')
    const file = new File(['legacy source'], 'legacy.pdf')
    const first = await openQueue(); await first.addFiles([file], 7)
    const key = 'mcp-rag:uploads:v1:1:7'; const saved = JSON.parse(server.stored.get(key))
    saved.schema = 1; delete saved.entries[0].processOverrides
    server.stored.set(key, JSON.stringify(saved)); server.sessions.get(1).process_overrides = serverOverrides
    const recovered = await openQueue()
    if (Object.keys(serverOverrides).length) {
      assert.equal(recovered.entries.value.length, 0)
      assert.match(recovered.persistenceError.value, /配置|解析/)
    } else {
      assert.deepEqual(recovered.entries.value[0].processOverrides, {})
      await recovered.reattach(recovered.entries.value[0].id, file)
      assert.equal(recovered.entries.value[0].state, 'received')
      assert.deepEqual(JSON.parse(server.calls.at(-1).body).process_overrides, {})
    }
  }
})
