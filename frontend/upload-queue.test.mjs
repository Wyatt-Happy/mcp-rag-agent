import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useUploadQueue } from './src/features/uploads/useUploadQueue.ts'

const partSize = 1024 * 1024
function uploadServer() {
  const stored = new Map()
  globalThis.sessionStorage = { getItem: key => stored.get(key) ?? null,
    setItem: (key, value) => stored.set(key, value), removeItem: key => stored.delete(key) }
  const calls = []
  const sessions = new Map()
  const tokens = new Map()
  let failAppend = false
  let failCreation = false
  const fetch = async (url, options = {}) => {
    calls.push({ url, ...options })
    if (url === '/api/documents/upload-sessions/') {
      const metadata = JSON.parse(options.body)
      const token = options.headers['Idempotency-Key']
      const id = tokens.get(token) || sessions.size + 1
      tokens.set(token, id)
      if (!sessions.has(id)) sessions.set(id, { ...metadata, id, owner_id: Number(options.headers['X-Upload-Owner']), received_size: 0, status: 'uploading' })
      if (failCreation) { failCreation = false; throw new Error('lost session response') }
      return { ok: true, json: async () => ({ id, received_size: sessions.get(id).received_size }) }
    }
    const id = Number(url.match(/upload-sessions\/(\d+)\//)?.[1])
    const session = sessions.get(id)
    assert.ok(session)
    if (options.method === 'PATCH') {
      assert.equal(Number(options.headers['Upload-Offset']), session.received_size)
      session.received_size += options.body.size
      if (failAppend) { failAppend = false; throw new Error('lost part response') }
    }
    if (options.method === 'POST') { session.status = 'finished'; session.completed_version_id = id + 100 }
    if (options.method === 'DELETE' && session.status !== 'finished') session.status = 'cancelled'
    return { ok: true, json: async () => options.method === 'POST'
      ? { id: session.completed_version_id, status: 'received' } : { ...session } }
  }
  return { calls, sessions, fetch, loseAppend: () => { failAppend = true }, loseCreation: () => { failCreation = true } }
}
const csrf = async () => ({ 'X-CSRFToken': 'queue-csrf' })
async function waitUntil(predicate) {
  const deadline = Date.now() + 2000
  while (!predicate() && Date.now() < deadline) await new Promise(resolve => setImmediate(resolve))
  assert.ok(predicate(), 'Expected upload stage did not start')
}

test('batch upload uses ordered slices, scoped sessions and one idempotency key per file', async () => {
  const server = uploadServer(); globalThis.fetch = server.fetch
  const completed = []
  const queue = useUploadQueue(csrf, entry => completed.push(entry.versionId))
  await queue.openScope(1, 7)
  const files = [new File(['x'.repeat(partSize * 2 + 3)], 'large.txt'), new File(['second'], 'second.txt')]
  await queue.addFiles(files, 7)
  assert.deepEqual(queue.entries.value.map(entry => entry.state), ['received', 'received'])
  assert.equal(completed.length, 2)
  const parts = server.calls.filter(call => call.method === 'PATCH')
  assert.deepEqual(parts.slice(0, 3).map(call => Number(call.headers['Upload-Offset'])), [0, partSize, partSize * 2])
  assert.ok(parts.every(call => call.body.size <= partSize && call.headers['X-CSRFToken'] === 'queue-csrf'))
  assert.equal(server.sessions.get(1).knowledge_base_id, 7)
  assert.equal(queue.entries.value[0].received, files[0].size)
})

test('retry recovers a committed part from the authoritative server offset', async () => {
  const server = uploadServer(); globalThis.fetch = server.fetch; server.loseAppend()
  const queue = useUploadQueue(csrf, () => {})
  await queue.openScope(1, 7)
  await queue.addFiles([new File(['x'.repeat(partSize + 3)], 'resume.txt')], 7)
  const entry = queue.entries.value[0]
  assert.equal(entry.state, 'failed')
  await queue.resume(entry.id)
  assert.equal(entry.state, 'received')
  assert.equal(server.sessions.size, 1)
  assert.deepEqual(server.calls.filter(call => call.method === 'PATCH')
    .map(call => Number(call.headers['Upload-Offset'])), [0, partSize])
})

test('retry reuses the creation token after the session response is lost', async () => {
  const server = uploadServer(); globalThis.fetch = server.fetch; server.loseCreation()
  const queue = useUploadQueue(csrf, () => {})
  await queue.openScope(1, 7)
  await queue.addFiles([new File(['source'], 'lost-session.txt')], 7)
  const entry = queue.entries.value[0]
  await queue.resume(entry.id)
  assert.equal(entry.state, 'received')
  const creation = server.calls.filter(call => call.url === '/api/documents/upload-sessions/')
  assert.equal(creation.length, 2)
  assert.equal(creation[0].headers['Idempotency-Key'], creation[1].headers['Idempotency-Key'])
  assert.equal(server.sessions.size, 1)
})

test('transport retries are bounded across successful recovery reads and manual resume still works', async t => {
  const server = uploadServer(), queue = useUploadQueue(csrf, () => {})
  await queue.openScope(1, 7)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  let failures = 0
  globalThis.fetch = async (url, options) => {
    if (options.method === 'PATCH') { failures++; throw new TypeError('network error') }
    return server.fetch(url, options)
  }
  const pending = queue.addFiles([new File(['data'], 'manual.txt')], 7)
  for (let attempt = 1; attempt <= 3; attempt++) {
    await waitUntil(() => failures === attempt || queue.entries.value[0]?.state === 'failed')
    assert.equal(failures, attempt)
    await new Promise(setImmediate)
    t.mock.timers.tick(10_000)
  }
  await pending
  const entry = queue.entries.value[0]
  assert.equal(failures, 4)
  assert.equal(entry.state, 'failed')
  assert.equal(queue.canResume(entry.id), true)
  assert.equal(server.calls.filter(call => !call.method).length, 4)
  globalThis.fetch = server.fetch
  await queue.resume(entry.id)
  assert.equal(entry.state, 'received')
  assert.equal(server.sessions.size, 1)
})

test('pause, cancellation and changing owner abort the retry delay without another transfer', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  for (const action of ['pause', 'cancel', 'change-owner']) {
    const server = uploadServer(), queue = useUploadQueue(csrf, () => {})
    await queue.openScope(1, 7)
    let interrupted = false
    globalThis.fetch = async (url, options) => {
      if (options.method === 'PATCH') { interrupted = true; return { ok: false, status: 500, json: async () => ({}) } }
      return server.fetch(url, options)
    }
    const pending = queue.addFiles([new File(['data'], action + '.txt')], 7)
    await waitUntil(() => interrupted)
    await new Promise(setImmediate)
    const entry = queue.entries.value[0]
    assert.equal(entry.state, 'uploading')
    if (action === 'change-owner') await queue.openScope(2, 7)
    else await queue[action](entry.id)
    await pending
    t.mock.timers.tick(10_000)
    assert.equal(server.calls.filter(call => !call.method).length, 1)
    if (action === 'change-owner') assert.deepEqual(queue.entries.value, [])
    else assert.equal(entry.state, action === 'cancel' ? 'cancelled' : 'paused')
  }
})

test('scoped lost final response completes once with the server version and frozen parser', async () => {
  const server = uploadServer(), completed = []
  globalThis.fetch = async (url, options) => {
    const response = await server.fetch(url, options)
    if (options.method === 'POST' && url.endsWith('/1/')) throw new TypeError('connection reset')
    return response
  }
  const queue = useUploadQueue(csrf, entry => completed.push(entry.versionId))
  await queue.openScope(1, 7)
  await queue.addFiles([new File(['pdf'], 'source.pdf')], 7, undefined, 'mineru')
  assert.deepEqual(completed, [101])
  assert.equal(queue.entries.value[0].state, 'received')
  assert.deepEqual(server.calls.map(call => call.method || 'GET'), ['POST', 'GET', 'PATCH', 'POST', 'GET'])
})

test('cancelling during a failed CSRF request does not create a session to cancel it', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const server = uploadServer()
  globalThis.fetch = server.fetch
  let attempts = 0
  const queue = useUploadQueue(async () => { attempts++; throw new TypeError('network error') }, () => {})
  await queue.openScope(1, 7)
  const pending = queue.addFiles([new File(['data'], 'before-create.txt')], 7)
  await waitUntil(() => attempts === 1)
  await new Promise(setImmediate)
  const entry = queue.entries.value[0]
  await queue.cancel(entry.id)
  await pending
  assert.equal(entry.state, 'cancelled')
  assert.equal(attempts, 1)
  assert.equal(server.calls.length, 0)
})

test('pause waits for confirmed bytes and resumes the same file without duplicate slices', async () => {
  const server = uploadServer()
  let release
  globalThis.fetch = (url, options = {}) => options.method === 'PATCH' && !release
    ? new Promise(resolve => { release = () => server.fetch(url, options).then(resolve) }) : server.fetch(url, options)
  const queue = useUploadQueue(csrf, () => {})
  await queue.openScope(1, 7)
  const pending = queue.addFiles([new File(['x'.repeat(partSize + 3)], 'paused.txt')], 7)
  await waitUntil(() => release)
  const entry = queue.entries.value[0]
  queue.pause(entry.id)
  release()
  await pending
  assert.equal(entry.state, 'paused')
  await queue.resume(entry.id)
  assert.equal(entry.state, 'received')
  assert.equal(server.sessions.get(1).received_size, partSize + 3)
})

test('cancellation during session creation waits for server confirmation and sends no parts', async () => {
  const server = uploadServer()
  let release
  globalThis.fetch = (url, options = {}) => url === '/api/documents/upload-sessions/'
    ? new Promise(resolve => { release = () => server.fetch(url, options).then(resolve) }) : server.fetch(url, options)
  const queue = useUploadQueue(csrf, () => {})
  await queue.openScope(1, 7)
  const pending = queue.addFiles([new File(['source'], 'cancel.txt')], 7)
  await waitUntil(() => release)
  const entry = queue.entries.value[0]
  await queue.cancel(entry.id)
  assert.equal(entry.state, 'cancelling')
  release()
  await pending
  assert.equal(entry.state, 'cancelled')
  assert.equal(server.sessions.get(1).status, 'cancelled')
  assert.equal(server.calls.filter(call => call.method === 'PATCH').length, 0)
})

test('cancellation after a lost completion response reports the committed version', async () => {
  const server = uploadServer()
  globalThis.fetch = async (url, options = {}) => {
    const response = await server.fetch(url, options)
    if (options.method === 'POST' && url !== '/api/documents/upload-sessions/') throw new Error('lost final response')
    return response
  }
  const completed = []
  const queue = useUploadQueue(csrf, entry => completed.push(entry.versionId))
  await queue.openScope(1, 7)
  await queue.addFiles([new File(['source'], 'committed.txt')], 7)
  const entry = queue.entries.value[0]
  assert.equal(entry.state, 'failed')
  await queue.cancel(entry.id)
  assert.equal(entry.state, 'received')
  assert.equal(entry.versionId, 101)
  assert.deepEqual(completed, [101])
})

test('cancelling a lost creation response resolves and cancels the same session', async () => {
  const server = uploadServer(); globalThis.fetch = server.fetch; server.loseCreation()
  const queue = useUploadQueue(csrf, () => {})
  await queue.openScope(1, 7)
  await queue.addFiles([new File(['source'], 'unknown-session.txt')], 7)
  await queue.cancel(queue.entries.value[0].id)
  assert.equal(queue.entries.value[0].state, 'cancelled')
  assert.equal(server.sessions.size, 1)
  assert.equal(server.sessions.get(1).status, 'cancelled')
})

test('cancellation while CSRF is pending does not leave a permanently cancelling row', async () => {
  uploadServer()
  let release
  const queue = useUploadQueue(() => new Promise(resolve => { release = resolve }), () => {})
  await queue.openScope(1, 7)
  const pending = queue.addFiles([new File(['source'], 'csrf-pending.txt')], 7)
  await waitUntil(() => release)
  await queue.cancel(queue.entries.value[0].id)
  release({ 'X-CSRFToken': 'queue-csrf' })
  await pending
  assert.equal(queue.entries.value[0].state, 'cancelled')
})

test('each PDF freezes its explicit parser across lost creation, retry and completion', async () => {
  const server = uploadServer(); globalThis.fetch = server.fetch; server.loseCreation()
  const queue = useUploadQueue(csrf, () => {})
  await queue.openScope(1, 7)
  await queue.addFiles([new File(['%PDF synthetic'], 'sample.pdf', { type: 'application/pdf' })], 7, undefined, 'mineru')
  const entry = queue.entries.value[0]
  const frozen = { parser_engine: 'mineru', fallback_parser: '' }
  assert.deepEqual(JSON.parse(server.calls[0].body).process_overrides, frozen)
  assert.deepEqual(entry.processOverrides, frozen)
  assert.throws(() => { entry.processOverrides.parser_engine = 'pdfplumber' }, TypeError)
  assert.throws(() => { entry.processOverrides = {} }, TypeError)
  await queue.resume(entry.id)
  const requests = server.calls.filter(call => call.url === '/api/documents/upload-sessions/' || call.method === 'POST')
  assert.equal(requests.length, 3)
  assert.ok(requests.every(call => JSON.stringify(JSON.parse(call.body).process_overrides) === JSON.stringify(frozen)))
  assert.equal(entry.state, 'received')
})

test('native PDF is explicit while a mixed batch leaves other formats at their defaults', async () => {
  const server = uploadServer(); globalThis.fetch = server.fetch
  const queue = useUploadQueue(csrf, () => {})
  await queue.openScope(1, 7)
  await queue.addFiles([new File(['%PDF'], 'native.PDF'), new File(['source'], 'source.txt')], 7)
  assert.deepEqual(server.sessions.get(1).process_overrides, { parser_engine: 'pdfplumber', fallback_parser: '' })
  assert.deepEqual(server.sessions.get(2).process_overrides, {})
  assert.ok(queue.entries.value.every(entry => entry.state === 'received'))
})
