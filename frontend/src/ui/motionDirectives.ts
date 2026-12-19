import type { Directive } from 'vue'

// One shared highlight slides between the items of a navigation list (prototype `moveIndicator`):
// it follows the pointer or focus and returns to the current item when the pointer leaves.
type IndicatorHost = HTMLElement & { __wsIndicator?: { bar: HTMLElement; off: () => void } }

function currentItem(list: HTMLElement) {
  return list.querySelector<HTMLElement>(':scope > button[aria-current="page"]')
}

function place(list: IndicatorHost, item: HTMLElement | null, instant = false) {
  const bar = list.__wsIndicator?.bar
  if (!bar) return
  if (!item) { bar.style.opacity = '0'; return }
  if (instant) bar.style.transition = 'none'
  bar.style.height = `${item.offsetHeight}px`
  bar.style.transform = `translateY(${item.offsetTop}px)`
  bar.style.opacity = '1'
  if (instant) requestAnimationFrame(() => { bar.style.transition = '' })
}

export const navIndicator: Directive<IndicatorHost> = {
  mounted(list) {
    const bar = document.createElement('div')
    bar.className = 'ws-nav-indicator'
    bar.setAttribute('aria-hidden', 'true')
    list.prepend(bar)
    const target = (event: Event) => {
      const item = (event.target as Element | null)?.closest?.('button')
      return item && item.parentElement === list && !(item as HTMLButtonElement).disabled ? item as HTMLElement : null
    }
    const over = (event: Event) => { const item = target(event); if (item) place(list, item) }
    const leave = () => place(list, currentItem(list))
    const focusOut = (event: FocusEvent) => { if (!list.contains(event.relatedTarget as Node | null)) leave() }
    list.addEventListener('pointerover', over)
    list.addEventListener('pointerleave', leave)
    list.addEventListener('focusin', over)
    list.addEventListener('focusout', focusOut)
    list.__wsIndicator = { bar, off: () => {
      list.removeEventListener('pointerover', over); list.removeEventListener('pointerleave', leave)
      list.removeEventListener('focusin', over); list.removeEventListener('focusout', focusOut)
    } }
    requestAnimationFrame(() => place(list, currentItem(list), true))
  },
  updated(list) {
    if (!list.__wsIndicator) return
    if (list.firstElementChild !== list.__wsIndicator.bar) list.prepend(list.__wsIndicator.bar)
    if (!list.matches(':hover')) requestAnimationFrame(() => place(list, currentItem(list)))
  },
  unmounted(list) { list.__wsIndicator?.off(); delete list.__wsIndicator },
}

// Sliding underline for local tabs; the active tab carries aria-current="page" or aria-selected="true".
type SliderHost = HTMLElement & { __wsSlider?: HTMLElement }

function activeTab(nav: HTMLElement) {
  return nav.querySelector<HTMLElement>(':scope > [aria-current="page"], :scope > [aria-selected="true"], :scope > .active')
}

function slide(nav: SliderHost, instant: boolean) {
  const bar = nav.__wsSlider, tab = activeTab(nav)
  if (!bar) return
  if (!tab) { bar.style.opacity = '0'; return }
  if (instant) bar.style.transition = 'none'
  bar.style.opacity = '1'
  bar.style.width = `${tab.offsetWidth}px`
  bar.style.transform = `translateX(${tab.offsetLeft}px)`
  if (instant) requestAnimationFrame(() => { bar.style.transition = '' })
}

export const tabSlider: Directive<SliderHost> = {
  mounted(nav) {
    const bar = document.createElement('span')
    bar.className = 'ws-tab-slider'
    bar.setAttribute('aria-hidden', 'true')
    nav.append(bar)
    nav.__wsSlider = bar
    requestAnimationFrame(() => slide(nav, true))
  },
  updated(nav) {
    if (nav.__wsSlider && nav.lastElementChild !== nav.__wsSlider) nav.append(nav.__wsSlider)
    requestAnimationFrame(() => slide(nav, false))
  },
  unmounted(nav) { delete nav.__wsSlider },
}

// 3D magnetic tilt + cursor specular spotlight for cards (VisionOS / Apple TV feel).
// Smoothly interpolates on GPU transform + CSS variables, disables automatically under
// touch devices or reduced-motion preferences, and resets gracefully on pointer leave.
export type CardTiltOptions = {
  maxTilt?: number
  shift?: number
  glare?: boolean
}
type TiltHost = HTMLElement & { __wsTiltOff?: () => void }

function tiltAllowed(): boolean {
  if (typeof window === 'undefined' || typeof document === 'undefined') return false
  if (document.documentElement.dataset.mraReducedMotion === 'true') return false
  if (typeof window.matchMedia === 'function') {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return false
    if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) return false
  }
  return true
}

function attachTilt(el: TiltHost, options: CardTiltOptions = {}) {
  el.classList.add('ws-tilt-card')
  if (options.glare === false) el.classList.add('ws-tilt-no-glare')
  else el.classList.remove('ws-tilt-no-glare')

  const maxTilt = options.maxTilt ?? 6.5
  const shift = options.shift ?? 5
  let raf = 0
  let resetTimer = 0
  let targetRx = 0, targetRy = 0, targetTx = 0, targetTy = 0, targetMx = 50, targetMy = 50
  let curRx = 0, curRy = 0, curTx = 0, curTy = 0, curMx = 50, curMy = 50
  let active = false

  const applyVars = () => {
    el.style.setProperty('--tilt-rx', `${curRx.toFixed(2)}deg`)
    el.style.setProperty('--tilt-ry', `${curRy.toFixed(2)}deg`)
    el.style.setProperty('--tilt-tx', `${curTx.toFixed(2)}px`)
    el.style.setProperty('--tilt-ty', `${curTy.toFixed(2)}px`)
    el.style.setProperty('--tilt-mx', `${curMx.toFixed(1)}%`)
    el.style.setProperty('--tilt-my', `${curMy.toFixed(1)}%`)
  }

  const tick = () => {
    const ease = 0.18
    curRx += (targetRx - curRx) * ease
    curRy += (targetRy - curRy) * ease
    curTx += (targetTx - curTx) * ease
    curTy += (targetTy - curTy) * ease
    curMx += (targetMx - curMx) * ease
    curMy += (targetMy - curMy) * ease
    applyVars()
    const settled = Math.abs(targetRx - curRx) < 0.04
      && Math.abs(targetRy - curRy) < 0.04
      && Math.abs(targetTx - curTx) < 0.04
      && Math.abs(targetTy - curTy) < 0.04
    if (active || !settled) raf = requestAnimationFrame(tick)
    else raf = 0
  }

  const startLoop = () => {
    if (!raf && typeof requestAnimationFrame === 'function') raf = requestAnimationFrame(tick)
  }

  const onEnter = (event: PointerEvent) => {
    if (event.pointerType === 'touch' || !tiltAllowed()) return
    if (resetTimer) { clearTimeout(resetTimer); resetTimer = 0 }
    el.classList.remove('is-tilt-resetting')
    active = true
    el.style.setProperty('--tilt-active', '1')
    onMove(event)
  }

  const onMove = (event: PointerEvent) => {
    if (event.pointerType === 'touch' || !tiltAllowed()) return
    const rect = el.getBoundingClientRect()
    if (rect.width <= 0 || rect.height <= 0) return
    const px = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width))
    const py = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height))
    const nx = px * 2 - 1
    const ny = py * 2 - 1
    targetRx = -ny * maxTilt
    targetRy = nx * maxTilt
    targetTx = nx * shift
    targetTy = ny * shift
    targetMx = px * 100
    targetMy = py * 100
    if (!active) {
      active = true
      el.classList.remove('is-tilt-resetting')
      el.style.setProperty('--tilt-active', '1')
    }
    startLoop()
  }

  const onLeave = () => {
    active = false
    if (raf) { cancelAnimationFrame(raf); raf = 0 }
    targetRx = 0; targetRy = 0; targetTx = 0; targetTy = 0; targetMx = 50; targetMy = 50
    curRx = 0; curRy = 0; curTx = 0; curTy = 0; curMx = 50; curMy = 50
    el.classList.add('is-tilt-resetting')
    el.style.setProperty('--tilt-active', '0')
    applyVars()
    if (typeof window !== 'undefined') {
      resetTimer = window.setTimeout(() => {
        el.classList.remove('is-tilt-resetting')
        resetTimer = 0
      }, 460)
    }
  }

  if (typeof window !== 'undefined') {
    el.addEventListener('pointerenter', onEnter)
    el.addEventListener('pointermove', onMove)
    el.addEventListener('pointerleave', onLeave)
    el.addEventListener('pointercancel', onLeave)
  }

  el.__wsTiltOff = () => {
    if (raf) { cancelAnimationFrame(raf); raf = 0 }
    if (resetTimer) { clearTimeout(resetTimer); resetTimer = 0 }
    if (typeof window !== 'undefined') {
      el.removeEventListener('pointerenter', onEnter)
      el.removeEventListener('pointermove', onMove)
      el.removeEventListener('pointerleave', onLeave)
      el.removeEventListener('pointercancel', onLeave)
    }
    el.classList.remove('is-tilt-resetting')
  }
}

export const cardTilt: Directive<TiltHost, CardTiltOptions | undefined> = {
  mounted(el, binding) {
    attachTilt(el, binding.value)
  },
  updated(el, binding) {
    if (binding.value?.glare === false) el.classList.add('ws-tilt-no-glare')
    else el.classList.remove('ws-tilt-no-glare')
  },
  unmounted(el) {
    el.__wsTiltOff?.()
    delete el.__wsTiltOff
  },
}
