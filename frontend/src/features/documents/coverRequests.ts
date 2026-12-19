// Two requests, twelve queued visible cards, and bounded display-only Blob
// leases. No persistent thumbnail cache or public/static image URLs.
let active = 0, liveBlobs = 0, liveBytes = 0
type Job = { start: () => void; signal: AbortSignal; cancel: () => void }
const waiting: Job[] = []
function pump() {
  while (active < 2 && waiting.length) {
    const job = waiting.shift()!
    job.signal.removeEventListener('abort', job.cancel)
    if (!job.signal.aborted) job.start()
    else job.cancel()
  }
}
export function requestCover<T>(operation: () => Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    if (signal.aborted || waiting.length >= 12) { reject(new Error('Cover unavailable')); return }
    const job: Job = { signal, cancel: () => {
      const position = waiting.indexOf(job)
      if (position >= 0) waiting.splice(position, 1)
      reject(new Error('Cover cancelled'))
    }, start: () => {
      active++
      operation().then(resolve, reject).finally(() => { active--; pump() })
    } }
    waiting.push(job); signal.addEventListener('abort', job.cancel, { once: true }); pump()
  })
}
export function coverBlobLease(blob: Blob) {
  if (blob.size > 1024 * 1024 || liveBlobs >= 16 || liveBytes + blob.size > 8 * 1024 * 1024) throw new Error('Cover budget reached')
  const url = URL.createObjectURL(blob)
  liveBlobs++; liveBytes += blob.size
  let released = false
  return { url, release: () => {
    if (released) return
    released = true; URL.revokeObjectURL(url); liveBlobs--; liveBytes -= blob.size
  } }
}
