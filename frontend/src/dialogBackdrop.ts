// Native dialog backdrop events target the dialog itself, including clicks in
// its padding. Require both the press and click to lie outside its bounds.
export function dialogBackdrop(dismiss: () => void) {
  let pressedOutside = false
  function outside(event: MouseEvent) {
    const dialog = event.currentTarget as HTMLDialogElement
    if (event.target !== dialog || event.button !== 0) return false
    const bounds = dialog.getBoundingClientRect()
    return event.clientX < bounds.left || event.clientX > bounds.right
      || event.clientY < bounds.top || event.clientY > bounds.bottom
  }
  function consume(event: Event) { event.preventDefault(); event.stopPropagation() }
  return {
    pointerdown(event: PointerEvent) {
      pressedOutside = event.isPrimary && outside(event)
      if (pressedOutside) consume(event)
    },
    pointercancel() { pressedOutside = false },
    click(event: MouseEvent) {
      const dismissible = pressedOutside && outside(event)
      pressedOutside = false
      if (dismissible) { consume(event); dismiss() }
    },
  }
}

export function makeClosingOverlayInert(element: Element) {
  element.setAttribute('inert', '')
  element.setAttribute('aria-hidden', 'true')
}
