import { onBeforeUnmount, watch } from 'vue'
import type { WatchSource } from 'vue'

// Search as the user types: a pause of `delay` ms applies the query, so search
// boxes need no button. Enter (the form submit) still applies at once.
export function useAutoSearch(source: WatchSource<unknown>, apply: () => unknown, delay = 300) {
  let timer: ReturnType<typeof setTimeout> | undefined
  const cancel = () => { if (timer !== undefined) clearTimeout(timer); timer = undefined }
  watch(source, () => { cancel(); timer = setTimeout(() => { timer = undefined; void apply() }, delay) })
  onBeforeUnmount(cancel)
  return { cancel, now: () => { cancel(); return apply() } }
}
