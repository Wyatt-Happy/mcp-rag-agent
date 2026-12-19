import { ref } from 'vue'
import { uploadFailureReason } from './uploadErrors.ts'

export type PdfParserSelection = 'native' | 'mineru'
export type UploadProcessOverrides = Readonly<{ parser_engine?: 'pdfplumber' | 'mineru'; fallback_parser?: '' }>
export type UploadGroupTarget = Readonly<{ id: number; name: string; is_system: boolean; systemConfirmed: boolean }>
export type UploadGroupShare = { group_id: number; status: 'pending' | 'shared' | 'rejected' | 'cancelled'; reason_code: string }
export type UploadEntry = {
  id: string; name: string; size: number; libraryId: number | null; ownerId: number; contentType: string; fingerprint: string
  received: number; sessionId: number | null
  state: 'hashing' | 'queued' | 'awaiting_file' | 'uploading' | 'paused' | 'finalizing' | 'failed' | 'cancelling' | 'cancel_failed' | 'cancelled' | 'received' | 'assigned' | 'rejected'
  error: string; versionId: number | null; readonly processOverrides: UploadProcessOverrides
  uploadId?: string; routingStatus?: string; routingRevision?: number; receivedAt?: string | null
  cleanupPending?: boolean; cleanupError?: string; blocked?: boolean
  readonly groupTarget?: UploadGroupTarget; groupShare?: UploadGroupShare; groupShareError?: string; groupShareCancelling?: boolean
}
type UploadPolicy = { max_file_bytes: number; allowed_extensions: string[] }
const UPLOAD_PART_BYTES = 1024 * 1024
const UPLOAD_RETRY_DELAYS = [300, 1_000, 3_000] as const

function transientUploadFailure(failure: unknown) {
  // Fetch rejects a dropped connection with TypeError. Explicit abort, pressure
  // pauses, conflicts, authorization errors and invalid snapshots need separate handling.
  return failure instanceof TypeError || failure instanceof Error
    && (failure.name === 'TimeoutError' || /^UploadHTTP(?:408|500|502|503|504|52[0-4])$/.test(failure.name))
}

function waitForUploadRetry(delay: number, signal: AbortSignal) {
  return new Promise<void>(resolve => {
    function done() {
      clearTimeout(timer)
      signal.removeEventListener('abort', done)
      resolve()
    }
    const timer = setTimeout(done, delay)
    signal.addEventListener('abort', done, { once: true })
    if (signal.aborted) done()
  })
}

const validFingerprint = (value: unknown) => typeof value === 'string' && /^sha256-parts-v1:[a-f0-9]{64}$/.test(value)
const hex = (buffer: ArrayBuffer) => Array.from(new Uint8Array(buffer), value => value.toString(16).padStart(2, '0')).join('')

function lockGroupTarget(entry: UploadEntry, value: unknown) {
  if (value === undefined) return
  const target = value as UploadGroupTarget
  if (!target || !Number.isSafeInteger(target.id) || target.id < 1 || typeof target.name !== 'string'
      || typeof target.is_system !== 'boolean' || typeof target.systemConfirmed !== 'boolean'
      || target.is_system !== target.systemConfirmed) throw new Error('共享目标确认无效，不能恢复上传')
  Object.defineProperty(entry, 'groupTarget', { value: Object.freeze({ id: target.id, name: target.name,
    is_system: target.is_system, systemConfirmed: target.systemConfirmed }), enumerable: true, writable: false, configurable: false })
}

function freezeProcessOverrides(value: unknown): UploadProcessOverrides {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error('上传解析配置缺失或无效')
  const source = value as Record<string, unknown>
  const keys = Object.keys(source)
  const hasEngine = Object.hasOwn(source, 'parser_engine')
  const hasFallback = Object.hasOwn(source, 'fallback_parser')
  if (keys.some(key => !['parser_engine', 'fallback_parser'].includes(key))
      || hasEngine && (typeof source.parser_engine !== 'string' || !['pdfplumber', 'mineru'].includes(source.parser_engine))
      || hasFallback && (!hasEngine || source.fallback_parser !== '')) throw new Error('上传解析配置缺失或无效')
  return Object.freeze({ ...(hasEngine ? { parser_engine: source.parser_engine as 'pdfplumber' | 'mineru' } : {}),
    ...(hasFallback ? { fallback_parser: '' as const } : {}) })
}

function lockProcessOverrides(entry: UploadEntry, value: unknown) {
  Object.defineProperty(entry, 'processOverrides', {
    value: freezeProcessOverrides(value), enumerable: true, writable: false, configurable: false,
  })
}

function sameProcessOverrides(expected: UploadProcessOverrides, received: unknown) {
  return JSON.stringify(expected) === JSON.stringify(freezeProcessOverrides(received))
}

async function fingerprint(file: File) {
  let manifest = `mcp-rag-upload-v1\n${file.size}\n${UPLOAD_PART_BYTES}\n`
  for (let offset = 0; offset < file.size; offset += UPLOAD_PART_BYTES) {
    const part = await file.slice(offset, Math.min(file.size, offset + UPLOAD_PART_BYTES)).arrayBuffer()
    manifest += hex(await crypto.subtle.digest('SHA-256', part)) + '\n'
  }
  return 'sha256-parts-v1:' + hex(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(manifest)))
}

export function useUploadQueue(getCsrf: () => Promise<Record<string, string>>, onCompleted: (entry: UploadEntry) => void,
    mode: 'scoped' | 'automatic' = 'scoped') {
  const entries = ref<UploadEntry[]>([])
  const persistenceError = ref('')
  const identityExpired = ref(false)
  const automatic = mode === 'automatic'
  const requests = new Set<AbortController>()
  const files = new Map<string, File>()
  const cancellations = new Map<string, Promise<void>>()
  const unconfirmedSessions = new Set<string>()
  let ownerId = 0; let libraryId: number | null = 0; let generation = 0
  let scopeOpen = false
  const transferLimit = automatic ? 2 : 1
  const controllers = new Map<string, AbortController>()
  const transfers = new Set<Promise<void>>()

  const storageKey = (owner = ownerId, library = libraryId) => automatic
    ? `mcp-rag:uploads:automatic:v1:${owner}` : `mcp-rag:uploads:v1:${owner}:${library}`
  const modelInterrupted = (entry: UploadEntry) => automatic && entry.state === 'rejected' && entry.blocked === true
  function persist() {
    if (!ownerId || (!automatic && !libraryId) || !scopeOpen) return
    try {
      sessionStorage.setItem(storageKey(), JSON.stringify({ schema: automatic ? 'automatic-v1' : 2, ownerId, libraryId,
        entries: entries.value.filter(entry => validFingerprint(entry.fingerprint)) }))
    } catch { persistenceError.value = '无法保存续传记录，刷新后的上传恢复不可用' }
  }

  async function request(url: string, options: RequestInit = {}, transferSignal?: AbortSignal, expectedOwner = ownerId, expectedStatus?: number | readonly number[]) {
    const requestGeneration = generation
    const owned = automatic ? new AbortController() : null
    if (owned) requests.add(owned)
    try {
    const signals = [AbortSignal.timeout(60_000), ...(options.signal ? [options.signal] : []), ...(owned ? [owned.signal] : []), ...(transferSignal ? [transferSignal] : [])]
    const response = await fetch(url, { credentials: 'same-origin', ...options,
      headers: { ...options.headers, 'X-Upload-Owner': String(expectedOwner) },
      signal: AbortSignal.any(signals) })
    const accepted: readonly number[] = typeof expectedStatus === 'number' ? [expectedStatus] : expectedStatus ?? [200]
    if (!response.ok || automatic && !accepted.includes(response.status)) {
      if (response.status === 401 && requestGeneration === generation && expectedOwner === ownerId) identityExpired.value = true
      const pressure = await response.json().catch(() => null)
      if ((response.status === 429 && pressure?.code === 'resource_pressure_paused')
          || (response.status === 503 && pressure?.code === 'resource_pressure_unavailable')) {
        const failure = new Error(response.status === 429
          ? '资源压力较高，上传已暂停并保留断点。请在运维恢复后继续。'
          : '容量状态暂不可用，上传已暂停并保留断点。请联系运维后继续。')
        failure.name = 'ResourcePressurePause'
        throw failure
      }
      const reason = uploadFailureReason(pressure?.code) || uploadFailureReason(pressure?.detail)
      const failure = new Error([401, 403, 404].includes(response.status) ? '上传权限已变更或会话不可用'
        : response.status === 409 ? '上传状态已变化，请刷新并重新确认'
        : response.status === 413 ? '上传分片超过入口限制，请联系管理员检查上传入口。'
        : reason || (automatic ? '上传未确认，请稍后重试或刷新状态' : '上传被拒绝，请核对文件格式、大小和配额'))
      failure.name = `UploadHTTP${response.status}`
      throw failure
    }
    return await response.json()
    } finally { if (owned) requests.delete(owned) }
  }

  async function uploadRequest(entry: UploadEntry, url: string, options: RequestInit = {}, abortable = true,
      expectedStatus?: number | readonly number[], cancelShare = false) {
    const scope = generation
    const response = await request(url + (entry.groupTarget && !cancelShare ? '?projection=group-share-v1' : ''),
      options, abortable ? controllers.get(entry.id)?.signal : undefined, entry.ownerId, expectedStatus)
    if (!entry.groupTarget) return response
    const share = response?.group_share
    if (!response || Object.keys(response).sort().join(',') !== 'group_share,schema_version,upload'
        || response.schema_version !== 'group-share-v1' || !share
        || Object.keys(share).sort().join(',') !== 'group_id,reason_code,status'
        || share.group_id !== entry.groupTarget.id || !['pending', 'shared', 'rejected', 'cancelled'].includes(share.status)
        || typeof share.reason_code !== 'string' || !/^[a-z0-9_]{0,64}$/.test(share.reason_code)) {
      throw new Error('共享状态回执无效或目标不一致')
    }
    automaticState(entry, response.upload)
    if (Object.keys(response.upload).length !== 17 || share.status === 'shared' && response.upload.status !== 'finished') {
      throw new Error('共享与上传状态不一致')
    }
    if (scope === generation && entry.ownerId === ownerId && !modelInterrupted(entry)) {
      if (entry.groupShare && entry.groupShare.status !== 'pending' && entry.groupShare.status !== share.status) {
        throw new Error('共享状态已变化，请刷新确认')
      }
      entry.groupShare = { ...share }
    }
    return response.upload
  }

  function automaticState(entry: UploadEntry, state: any) {
    const positive = (value: unknown) => Number.isSafeInteger(value) && Number(value) > 0
    const fields = ['id', 'upload_id', 'owner_id', 'name', 'content_type', 'total_size', 'received_size',
      'source_fingerprint', 'status', 'error_code', 'routing_status', 'routing_revision', 'received_at',
      'knowledge_base_id', 'completed_version_id', 'staging_cleanup_pending', 'cleanup_error']
    if (!state || typeof state !== 'object' || fields.some(key => !Object.hasOwn(state, key))
        || !positive(state.id) || entry.sessionId !== null && state.id !== entry.sessionId
        || typeof state.upload_id !== 'string' || !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(state.upload_id)
        || entry.uploadId !== undefined && state.upload_id !== entry.uploadId
        || state.owner_id !== entry.ownerId || state.name !== entry.name || state.content_type !== entry.contentType
        || state.total_size !== entry.size || !validFingerprint(state.source_fingerprint) || state.source_fingerprint !== entry.fingerprint
        || !Number.isSafeInteger(state.received_size) || state.received_size < 0 || state.received_size > entry.size
        || !positive(state.routing_revision) || entry.routingRevision !== undefined && state.routing_revision < entry.routingRevision
        || typeof state.staging_cleanup_pending !== 'boolean'
        || typeof state.error_code !== 'string' || state.error_code.length > 64
        || typeof state.cleanup_error !== 'string' || state.cleanup_error.length > 64
        || state.received_at !== null && (typeof state.received_at !== 'string'
          || !/^\d{4}-\d{2}-\d{2}T.+(?:Z|[+-]\d{2}:\d{2})$/.test(state.received_at) || !Number.isFinite(Date.parse(state.received_at)))) {
      throw new Error('服务器上传回执无效或与原文件不一致')
    }
    const assigned = state.status === 'finished' && state.routing_status === 'assigned'
    if (assigned ? !positive(state.knowledge_base_id) || !positive(state.completed_version_id)
        : state.knowledge_base_id !== null || state.completed_version_id !== null) throw new Error('服务器上传归属回执无效')
    if (!(state.status === 'uploading' && state.routing_status === 'pending' && state.received_at === null
        || state.status === 'received' && ['pending', 'classifying', 'needs_admin_review'].includes(state.routing_status)
        || assigned || state.status === 'cancelled' && state.routing_status === 'cancelled'
        || state.status === 'rejected' && state.routing_status === 'failed')
        || ['received', 'finished'].includes(state.status) && (state.received_size !== entry.size || state.received_at === null)) {
      throw new Error('服务器上传状态关系无效')
    }
    return state
  }

  function applyAutomaticState(entry: UploadEntry, snapshot: any) {
    if (modelInterrupted(entry)) return
    const state = automaticState(entry, snapshot)
    entry.uploadId = state.upload_id; entry.routingRevision = state.routing_revision
    entry.routingStatus = state.routing_status; entry.receivedAt = state.received_at
    entry.received = state.received_size; entry.cleanupPending = state.staging_cleanup_pending
    entry.cleanupError = state.cleanup_error
    if (state.error_code === 'model_changed') {
      entry.state = 'rejected'; entry.error = '模型变更，请重新上传'
      entry.received = 0; entry.versionId = null; entry.blocked = true
      files.delete(entry.id); persist(); return
    }
    if (state.status !== 'uploading') {
      entry.state = state.status === 'finished' ? 'assigned' : state.status
      entry.versionId = state.completed_version_id
      entry.error = state.status === 'rejected' ? uploadFailureReason(state.error_code) || '服务器已拒绝此文件，请查看处理进度。' : ''
      files.delete(entry.id)
    }
    persist()
  }

  function complete(entry: UploadEntry, versionId: number) {
    if (!Number.isSafeInteger(versionId) || versionId < 1) throw new Error('服务器未确认文件版本')
    const notify = entry.state !== 'received'
    entry.state = 'received'; entry.received = entry.size; entry.versionId = versionId; entry.error = ''
    files.delete(entry.id); persist()
    if (notify) onCompleted(entry)
  }

  async function openSession(entry: UploadEntry, headers: Record<string, string>, scope: number) {
    if (!validFingerprint(entry.fingerprint)) throw new Error('无法确认原文件内容指纹')
    unconfirmedSessions.add(entry.id)
    if (entries.value.some(item => item.id === entry.id)) persist()
    const session = await uploadRequest(entry, '/api/documents/upload-sessions/', {
      method: 'POST', headers: { ...headers, 'Content-Type': 'application/json', 'Idempotency-Key': entry.id },
      body: JSON.stringify({ ...(!automatic ? { knowledge_base_id: entry.libraryId, process_overrides: entry.processOverrides } : {}), name: entry.name,
        total_size: entry.size, content_type: entry.contentType, source_fingerprint: entry.fingerprint,
        ...(entry.groupTarget ? { share_to_group_id: entry.groupTarget.id,
          ...(entry.groupTarget.is_system ? { share_to_system_confirmed: true } : {}) } : {}),
      }),
    }, false, automatic ? [200, 201] : undefined)
    if (automatic) automaticState(entry, session)
    if (!Number.isSafeInteger(session?.id) || session.id < 1) throw new Error('上传会话响应无效')
    if (scope !== generation) {
      if (automatic) return
      try {
        const key = `mcp-rag:uploads:v1:${entry.ownerId}:${entry.libraryId}`
        const saved = JSON.parse(sessionStorage.getItem(key) || 'null')
        if ([1, 2].includes(saved?.schema) && saved.ownerId === entry.ownerId && saved.libraryId === entry.libraryId) {
          const row = saved.entries.find((item: UploadEntry) => item.id === entry.id && item.fingerprint === entry.fingerprint)
          if (row && sameProcessOverrides(entry.processOverrides,
              saved.schema === 1 && row.processOverrides === undefined ? {} : row.processOverrides)) {
            row.sessionId = session.id; sessionStorage.setItem(key, JSON.stringify(saved))
          }
        }
      } catch { /* The original idempotency key still permits recovery. */ }
      return
    }
    entry.sessionId = session.id; unconfirmedSessions.delete(entry.id)
    if (automatic) applyAutomaticState(entry, session)
    if (entries.value.some(item => item.id === entry.id)) persist()
  }

  function validateState(entry: UploadEntry, state: any) {
    if (automatic) { automaticState(entry, state); return }
    if (!validFingerprint(state?.source_fingerprint)) throw new Error('旧会话缺少内容指纹，不能安全续传')
    if (state.id !== entry.sessionId || state.owner_id !== entry.ownerId || state.name !== entry.name || state.knowledge_base_id !== entry.libraryId
        || state.total_size !== entry.size || state.source_fingerprint !== entry.fingerprint
        || state.content_type !== entry.contentType || !Number.isSafeInteger(state.received_size)
        || state.received_size < 0 || state.received_size > entry.size) throw new Error('服务器会话与原文件不一致')
    if (!sameProcessOverrides(entry.processOverrides, state.process_overrides)) {
      throw new Error('服务器解析配置与本次上传不一致，请重新核对原上传记录')
    }
  }

  async function cancelSession(entry: UploadEntry, scope = generation) {
    if (cancellations.has(entry.id)) return cancellations.get(entry.id)
    const cancellation = (async () => {
      try {
        const headers = await getCsrf()
        if (scope !== generation) return
        if (!entry.sessionId) await openSession(entry, headers, scope)
        if (scope !== generation) return
        const result = await uploadRequest(entry, `/api/documents/upload-sessions/${entry.sessionId}/`, { method: 'DELETE', headers }, false)
        if (scope !== generation) return
        if (automatic) {
          const state = automaticState(entry, result)
          if (!['cancelled', 'rejected', 'finished'].includes(state.status)) throw new Error('服务器尚未确认取消')
          applyAutomaticState(entry, state)
        } else if (result.status === 'finished' && result.completed_version_id) complete(entry, result.completed_version_id)
        else if (['cancelled', 'rejected', 'finished'].includes(result.status)) {
          entry.state = 'cancelled'; entry.error = ''; files.delete(entry.id); persist()
        } else throw new Error('服务器尚未确认取消')
      } catch (failure) {
        if (scope !== generation) return
        if (automatic && failure instanceof Error && failure.name === 'UploadHTTP409') await refresh(entry.id)
        if (scope !== generation || entry.state === 'assigned' || entry.state === 'rejected' && entry.blocked) return
        if (automatic && failure instanceof Error && ['UploadHTTP403', 'UploadHTTP404'].includes(failure.name)) entry.blocked = true
        entry.state = 'cancel_failed'; entry.error = automatic ? '取消未确认，请刷新状态或重试取消' : failure instanceof Error ? failure.message : '取消尚未确认'; persist()
      }
    })()
    cancellations.set(entry.id, cancellation)
    try { await cancellation } finally { cancellations.delete(entry.id) }
  }

  async function transfer(entry: UploadEntry, scope: number, signal: AbortSignal) {
    const file = files.get(entry.id)
    if (!file) { entry.state = 'awaiting_file'; return }
    const active = () => scope === generation && !signal.aborted && !entry.blocked
      && (entry.state === 'uploading' || entry.state === 'finalizing')
    entry.state = 'uploading'; entry.error = ''; persist()
    const send = async () => {
      const headers = await getCsrf()
      if (scope !== generation) return
      if (!active()) {
        if ((entry.state as string) === 'cancelling' && !entry.sessionId && !unconfirmedSessions.has(entry.id)) {
          entry.state = 'cancelled'; files.delete(entry.id); persist()
        }
        return
      }
      if (!entry.sessionId) await openSession(entry, headers, scope)
      if (scope !== generation) return
      if ((entry.state as string) === 'cancelling') { await cancelSession(entry, scope); return }
      if (!active()) return
      const state = await uploadRequest(entry, `/api/documents/upload-sessions/${entry.sessionId}/`)
      if (!active()) return
      validateState(entry, state)
      if (automatic) {
        applyAutomaticState(entry, state)
        if (state.status !== 'uploading' || !active()) return
      } else if (state.status === 'finished') { complete(entry, state.completed_version_id); return }
      if (state.status !== 'uploading') throw new Error('上传会话已关闭')
      entry.state = 'uploading'; entry.received = state.received_size; persist()
      while (entry.received < file.size && entry.state === 'uploading') {
        const end = Math.min(entry.received + UPLOAD_PART_BYTES, file.size)
        const result = await uploadRequest(entry, `/api/documents/upload-sessions/${entry.sessionId}/`, {
          method: 'PATCH', headers: { ...headers, 'Content-Type': 'application/octet-stream', 'Upload-Offset': String(entry.received) },
          body: file.slice(entry.received, end),
        })
        if (!active()) return
        if (automatic && (result?.status !== 'uploading' || result.error_code === 'model_changed')) {
          applyAutomaticState(entry, result)
          return
        }
        if (automatic) validateState(entry, result)
        if (result?.received_size !== end) throw new Error('服务器未确认完整分片')
        entry.received = result.received_size; persist()
      }
      if (entry.state !== 'uploading') return
      entry.state = 'finalizing'; persist()
      const result = await uploadRequest(entry, `/api/documents/upload-sessions/${entry.sessionId}/`, {
        method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify(automatic ? {} : { process_overrides: entry.processOverrides }),
      }, true, automatic ? 202 : undefined)
      if (active()) {
        if (automatic) {
          if (result?.status === 'uploading' && result.error_code !== 'model_changed') throw new Error('服务器未确认接收')
          applyAutomaticState(entry, result)
        } else complete(entry, result?.id)
      }
    }
    try {
      // Restart from the same creation key or the authenticated status GET.
      // A lost PATCH or finalize response may already have committed on the server.
      for (let attempt = 0; ; attempt++) {
        try { await send(); return }
        catch (failure) {
          const delay = UPLOAD_RETRY_DELAYS[attempt]
          if (!active() || delay === undefined || !transientUploadFailure(failure)) throw failure
          await waitForUploadRetry(delay, signal)
          if (!active()) throw failure
        }
      }
    } catch (failure) {
      if (scope !== generation || entry.blocked) return
      if ((entry.state as string) === 'cancelling') {
        if (entry.sessionId) await cancelSession(entry, scope)
        else if (!unconfirmedSessions.has(entry.id)) { entry.state = 'cancelled'; files.delete(entry.id) }
        else { entry.state = 'cancel_failed'; entry.error = '取消未确认，请重试取消' }
      } else if (active()) {
        entry.state = failure instanceof Error && failure.name === 'ResourcePressurePause' ? 'paused' : 'failed'
        entry.error = failure instanceof Error && (!automatic || /^UploadHTTP\d+$/.test(failure.name) || failure.name === 'ResourcePressurePause')
          ? failure.message : automatic ? '上传失败或未确认，请刷新状态或重试' : '上传连接中断'
        if (automatic && failure instanceof Error) {
          if (['UploadHTTP403', 'UploadHTTP404', 'UploadHTTP401'].includes(failure.name)) {
            entry.blocked = true; entry.error = '上传权限已变更或会话不可用'
          } else if (failure.name === 'UploadHTTP400' && entry.sessionId) {
            // A finish can reject the persisted session. Read its true terminal
            // state instead of inviting another transfer of already rejected bytes.
            await refresh(entry.id)
            if (scope !== generation) return
          } else if (failure.name === 'UploadHTTP409') {
            await refresh(entry.id)
            if (scope !== generation) return
            if (modelInterrupted(entry)) return
            if (!entry.blocked && !['assigned', 'received', 'cancelled', 'rejected'].includes(entry.state)) {
              entry.state = 'paused'
              entry.error = '上传状态已变化，请核对状态后重新确认继续'
            }
          } else if (['UploadHTTP429', 'UploadHTTP503'].includes(failure.name)) entry.state = 'paused'
        }
      }
      persist()
    }
  }

  function startTransfers(scope: number) {
    // Parallelism is across files only. Keep a slot until a paused request has
    // unwound, even if the same entry is immediately queued for resume.
    while (scope === generation && controllers.size < transferLimit) {
      const entry = entries.value.find(item => item.state === 'queued' && !controllers.has(item.id))
      if (!entry) return
      const controller = new AbortController()
      controllers.set(entry.id, controller)
      const job = transfer(entry, scope, controller.signal).finally(() => {
        transfers.delete(job)
        if (scope !== generation) return
        controllers.delete(entry.id)
        startTransfers(scope)
      })
      transfers.add(job)
    }
  }

  async function pump() {
    const scope = generation
    startTransfers(scope)
    while (scope === generation && transfers.size) await Promise.all(transfers)
  }

  async function addFiles(selected: File[], targetLibraryId: number | null, policy?: UploadPolicy, pdfParser: PdfParserSelection = 'native', groupTarget?: UploadGroupTarget) {
    if (!scopeOpen || !ownerId || libraryId !== targetLibraryId) return
    if (!['native', 'mineru'].includes(pdfParser)) { persistenceError.value = 'PDF 解析配置无效，上传未开始'; return }
    const scope = generation
    for (const file of selected) {
      if (scope !== generation) return
      if (entries.value.length >= 100) { persistenceError.value = '上传记录已达上限，请清理已结束记录'; break }
      const entry: UploadEntry = { id: crypto.randomUUID(), name: file.name, size: file.size, ownerId, libraryId,
        contentType: file.type || '', fingerprint: '', received: 0, sessionId: null,
        state: 'hashing', error: '', versionId: null, processOverrides: {} }
      if (groupTarget) { if (!automatic) throw new Error('组共享仅支持自动上传'); lockGroupTarget(entry, groupTarget) }
      lockProcessOverrides(entry, !automatic && file.name.toLowerCase().endsWith('.pdf')
        ? { parser_engine: pdfParser === 'mineru' ? 'mineru' : 'pdfplumber', fallback_parser: '' } : {})
      entries.value.push(entry)
      if (file.size === 0 || policy && (file.size > policy.max_file_bytes
          || !policy.allowed_extensions.includes(`.${file.name.split('.').pop()?.toLowerCase()}`))) {
        entry.state = 'failed'; entry.error = '文件为空、格式不允许或超过单文件上限'; continue
      }
      files.set(entry.id, file)
      try {
        entry.fingerprint = await fingerprint(file)
        if (scope !== generation) return
        if (entry.state === 'hashing') entry.state = 'queued'
        persist()
        if (automatic) startTransfers(scope)
      } catch {
        if (scope !== generation) return
        entry.state = 'failed'; entry.error = '无法校验原文件内容，上传未开始'
      }
    }
    if (scope === generation) await pump()
  }

  function pause(id: string) {
    const entry = entries.value.find(item => item.id === id)
    if (!entry || !['queued', 'uploading', 'hashing'].includes(entry.state)) return
    entry.state = 'paused'; controllers.get(id)?.abort(); persist()
  }
  async function resume(id: string) {
    const entry = entries.value.find(item => item.id === id)
    if (!entry || entry.blocked || !['paused', 'failed'].includes(entry.state) || !files.has(id) || !validFingerprint(entry.fingerprint)) return
    entry.state = 'queued'; entry.error = ''; persist(); await pump()
  }
  async function reattach(id: string, file: File) {
    const entry = entries.value.find(item => item.id === id); const scope = generation
    if (!entry || entry.blocked || !['awaiting_file', 'failed', 'paused'].includes(entry.state)) return
    try {
      if (file.name !== entry.name || file.size !== entry.size || (automatic && file.type !== entry.contentType) || await fingerprint(file) !== entry.fingerprint) {
        if (scope === generation) { entry.state = 'awaiting_file'; entry.error = '所选文件与原文件内容不一致'; persist() }
        return
      }
      if (scope !== generation) return
      files.set(id, file); entry.state = 'queued'; entry.error = ''; persist(); await pump()
    } catch { if (scope === generation) { entry.error = '无法校验所选原文件'; persist() } }
  }
  async function cancel(id: string) {
    const entry = entries.value.find(item => item.id === id)
    if (!entry || entry.blocked || (automatic ? ['assigned', 'rejected', 'cancelled'] : ['received', 'cancelled']).includes(entry.state)) return
    entry.state = 'cancelling'; controllers.get(id)?.abort()
    if (entry.sessionId || !controllers.has(id) && unconfirmedSessions.has(id)) await cancelSession(entry)
    else if (!controllers.has(id)) { entry.state = 'cancelled'; files.delete(id) }
    persist()
  }
  async function suspend() {
    entries.value.forEach(entry => { if (['hashing', 'queued', 'uploading', 'finalizing'].includes(entry.state)) entry.state = 'paused' })
    controllers.forEach(controller => controller.abort()); persist(); scopeOpen = false; generation += 1
    requests.forEach(request => request.abort()); requests.clear()
    controllers.clear(); transfers.clear()
    entries.value = []; files.clear(); unconfirmedSessions.clear()
  }
  async function openScope(nextOwner: number, nextLibrary: number | null) {
    const nextGeneration = generation + 1
    await suspend()
    if (generation !== nextGeneration) return
    ownerId = nextOwner; libraryId = nextLibrary; persistenceError.value = ''; identityExpired.value = false
    if (!Number.isSafeInteger(ownerId) || ownerId < 1 || (automatic ? libraryId !== null : !Number.isSafeInteger(libraryId) || Number(libraryId) < 1)) return
    const scope = generation
    try {
      const raw = sessionStorage.getItem(storageKey())
      if (!raw) { scopeOpen = true; return }
      const saved = JSON.parse(raw)
      if (!(automatic ? saved.schema === 'automatic-v1' : [1, 2].includes(saved.schema)) || saved.ownerId !== ownerId || saved.libraryId !== libraryId
          || !Array.isArray(saved.entries) || saved.entries.length > 100) throw new Error('续传记录不可用')
      for (const record of saved.entries) {
        if (scope !== generation) return
        if (record.ownerId !== ownerId || record.libraryId !== libraryId || typeof record.id !== 'string'
            || !/^[a-zA-Z0-9._-]{1,128}$/.test(record.id) || typeof record.name !== 'string' || record.name.length > 255
            || !Number.isSafeInteger(record.size) || record.size < 1 || typeof record.contentType !== 'string'
            || record.contentType.length > 128 || !validFingerprint(record.fingerprint)
            || record.sessionId !== null && (!Number.isSafeInteger(record.sessionId) || record.sessionId < 1)) throw new Error('续传记录不可用')
        // A local cancellation made before the server session was created is
        // terminal. Do not recreate a session on refresh: doing so would turn
        // an explicit user cancellation into a new quota reservation.
        if (['cancelled', 'cancelling'].includes(record.state) && !record.sessionId) {
          continue
        }
        // The former UI always omitted overrides. Only a server-confirmed {}
        // may restore that schema-1 record; never infer a native/MinerU choice.
        const entry: UploadEntry = { ...record, received: 0, versionId: null, state: 'awaiting_file', error: '', processOverrides: {} }
        lockProcessOverrides(entry, saved.schema === 1 && record.processOverrides === undefined ? {} : record.processOverrides)
        lockGroupTarget(entry, record.groupTarget)
        entry.groupShare = undefined; entry.groupShareCancelling = false; entry.groupShareError = ''
        if (automatic) {
          // Keep the stable token and metadata even if the recovery GET is unavailable.
          entries.value.push(entry)
          try {
            if (!entry.sessionId) await openSession(entry, await getCsrf(), scope)
            if (scope !== generation) return
            const state = await uploadRequest(entry, `/api/documents/upload-sessions/${entry.sessionId}/`, {}, false, 200)
            if (scope !== generation) return
            applyAutomaticState(entry, state)
            if (state.status === 'uploading') entry.state = 'awaiting_file'
          } catch (failure) {
            if (scope !== generation) return
            entry.blocked ||= failure instanceof Error && ['UploadHTTP401', 'UploadHTTP403', 'UploadHTTP404'].includes(failure.name)
            entry.state = 'awaiting_file'; entry.error = entry.blocked
              ? '上传权限已变更或会话不可用，不能继续此条目' : '恢复状态未确认，请刷新状态并重新选择原文件'
          }
          continue
        }
        if (!entry.sessionId) await openSession(entry, await getCsrf(), scope)
        if (scope !== generation) return
        const state = await request(`/api/documents/upload-sessions/${entry.sessionId}/`, {}, undefined, entry.ownerId)
        if (scope !== generation) return
        validateState(entry, state); entry.received = state.received_size
        if (state.status === 'finished') {
          entry.state = record.state === 'received' ? 'received' : 'awaiting_file'
          entries.value.push(entry); complete(entry, state.completed_version_id)
        } else if (['cancelled', 'rejected'].includes(state.status)) {
          entry.state = 'cancelled'; entry.error = state.error_code || ''; entries.value.push(entry)
        } else if (state.status === 'uploading') entries.value.push(entry)
        else throw new Error('上传会话不可用')
      }
      scopeOpen = true; persist()
    } catch (failure) {
      if (scope !== generation) return
      entries.value = []; persistenceError.value = failure instanceof Error ? failure.message : '无法恢复续传记录'
    }
  }
  async function reset() { await Promise.all(entries.value.map(entry => cancel(entry.id))); entries.value = []; files.clear(); persist() }
  async function refresh(id: string, signal?: AbortSignal) {
    const entry = entries.value.find(item => item.id === id), scope = generation
    if (!automatic || !entry?.sessionId || entry.blocked) return
    try {
      const result = await uploadRequest(entry, `/api/documents/upload-sessions/${entry.sessionId}/`, { signal }, false, 200)
      if (scope !== generation || modelInterrupted(entry)) return
      applyAutomaticState(entry, result)
      entry.groupShareError = ''
      if (result.status === 'uploading' && !['uploading', 'paused', 'awaiting_file'].includes(entry.state)) entry.state = files.has(id) ? 'paused' : 'awaiting_file'
      persist()
    } catch (failure) {
      if (signal?.aborted) return
      if (scope !== generation || modelInterrupted(entry)) return
      entry.error = '状态刷新失败或回执无效，请稍后重试'
      if (failure instanceof Error && ['UploadHTTP401', 'UploadHTTP403', 'UploadHTTP404'].includes(failure.name)) entry.blocked = true
      persist()
    }
  }
  async function cancelGroupShare(id: string) {
    const entry = entries.value.find(item => item.id === id), scope = generation
    if (!automatic || !entry?.sessionId || !entry.groupTarget || entry.groupShare?.status !== 'pending' || entry.groupShareCancelling) return
    entry.groupShareCancelling = true; entry.groupShareError = ''
    try {
      const headers = await getCsrf()
      if (scope !== generation) return
      const state = await uploadRequest(entry, `/api/documents/upload-sessions/${entry.sessionId}/cancel-group-share/`, {
        method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: '{}',
      }, false, 200, true)
      if (scope !== generation) return
      applyAutomaticState(entry, state)
      if (!entry.groupShare || !['cancelled', 'rejected'].includes(entry.groupShare.status)) throw new Error()
    } catch {
      if (scope === generation) entry.groupShareError = '共享取消未确认，请刷新状态；已经共享的文件不能撤回'
    } finally { if (scope === generation) { entry.groupShareCancelling = false; persist() } }
  }
  function clearFinished() { entries.value = entries.value.filter(entry => entry.groupTarget && (!entry.groupShare || entry.groupShare.status === 'pending') || !(automatic ? ['assigned', 'rejected', 'cancelled'] : ['received', 'cancelled']).includes(entry.state)); persist() }
  function canResume(id: string) { return files.has(id) && entries.value.some(entry => entry.id === id && !entry.blocked && ['paused', 'failed'].includes(entry.state) && validFingerprint(entry.fingerprint)) }

  return { entries, persistenceError, identityExpired, addFiles, pause, resume, reattach, cancel, cancelGroupShare, suspend, openScope, reset, clearFinished, canResume, refresh }
}
