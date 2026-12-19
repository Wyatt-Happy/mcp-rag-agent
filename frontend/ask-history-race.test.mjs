import { prepareAppBrowser } from './tests/app-fixture.mjs'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { parse } from '@vue/compiler-sfc'
import { stripTypeScriptTypes } from 'node:module'
import 'vue'

test('a late history reply cannot attach an already initiated new question to that conversation', async () => {
  let releaseHistory; let releaseCsrf
  const requests = []
  globalThis.document = { cookie: 'csrftoken=history-race' }
  globalThis.EventSource = class { addEventListener() {} close() {} }
  globalThis.fetch = async (url, options = {}) => {
    if (url === '/api/identity/me/') return { ok: true, json: async () => ({ id: 1, username: 'test', role: 'user', conversation_mode: 'single', must_change_password: false }) }
    if (url === '/api/knowledge-bases/') return { ok: true, json: async () => ({ results: [{ id: 7, name: 'test', project: 3 }] }) }
    if (url.startsWith('/api/conversation/history/')) return new Promise(resolve => { releaseHistory = resolve })
    if (url === '/api/identity/csrf/') return new Promise(resolve => { releaseCsrf = resolve })
    if (url === '/api/conversation/runs/') {
      requests.push(JSON.parse(options.body))
      return { ok: true, json: async () => ({ id: 1, status: 'queued' }) }
    }
    throw new Error(`Unexpected request ${url}`)
  }
  prepareAppBrowser()
  const { descriptor } = parse(await readFile(new URL('./src/App.vue', import.meta.url), 'utf8'))
  const source = descriptor.script.content.replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
    .replace("from './features/conversation/turnTasks'", `from '${new URL('./src/features/conversation/turnTasks.ts', import.meta.url).href}'`)
    .replace("from './features/documents/useDocumentPreview'", `from '${new URL('./src/features/documents/useDocumentPreview.ts', import.meta.url).href}'`)
    .replace("from './features/access/accessErrors'", `from '${new URL('./src/features/access/accessErrors.ts', import.meta.url).href}'`)
    .replace(/^import (\w+) from ['"].+\.vue['"]$/gm, 'const $1 = {}')
    .replace(/from (['"])([^'"]+)\1/g, (all, quote, specifier) => specifier.startsWith('.')
      ? `from '${new URL(/\.[a-z]+$/i.test(specifier) ? specifier : `${specifier}.ts`, new URL('./src/App.vue', import.meta.url)).href}'` : all)
  const app = (await import(`data:text/javascript;base64,${Buffer.from(stripTypeScriptTypes(source)).toString('base64')}`)).default.setup()
  await new Promise(resolve => setImmediate(resolve))
  const history = app.loadHistory(55)
  app.query.value = 'fresh question'
  const asking = app.ask()
  releaseHistory({ ok: true, json: async () => ({ id: 55, knowledge_base_id: 7, results: [] }) })
  await history
  releaseCsrf?.({ ok: true })
  await asking
  assert.ok(requests.length === 0 || !('conversation_id' in requests[0]),
    'Wait for history or freeze the initial conversation; never use a late history reply as this request context')
})
