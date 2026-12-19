import { readonly, ref } from 'vue'

export type ToastTone = 'success' | 'info' | 'error'
export type ToastItem = {
  id: number
  message: string
  tone: ToastTone
}

const MAX_TOASTS = 3
const items = ref<ToastItem[]>([])
const timers = new Map<number, ReturnType<typeof setTimeout>>()
let nextId = 1

export function dismissToast(id: number) {
  const timer = timers.get(id)
  if (timer !== undefined) {
    clearTimeout(timer)
    timers.delete(id)
  }
  items.value = items.value.filter(item => item.id !== id)
}

export function pushToast(message: string, tone: ToastTone = 'info', durationMs = 2600) {
  const text = message.trim()
  if (!text) return 0
  const id = nextId++
  const next = [...items.value, { id, message: text, tone }]
  if (next.length > MAX_TOASTS) {
    const removed = next.splice(0, next.length - MAX_TOASTS)
    for (const item of removed) {
      const timer = timers.get(item.id)
      if (timer !== undefined) {
        clearTimeout(timer)
        timers.delete(item.id)
      }
    }
  }
  items.value = next
  const ms = Number.isFinite(durationMs) && durationMs >= 800 ? durationMs : 2600
  const timer = setTimeout(() => {
    timers.delete(id)
    items.value = items.value.filter(item => item.id !== id)
  }, ms)
  ;(timer as { unref?: () => void } | null)?.unref?.()
  timers.set(id, timer)
  return id
}

export function clearToasts() {
  for (const timer of timers.values()) clearTimeout(timer)
  timers.clear()
  items.value = []
}

export function useToast() {
  return {
    toasts: readonly(items),
    pushToast,
    dismissToast,
    clearToasts,
  }
}
