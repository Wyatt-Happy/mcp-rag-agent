type Segment = { segment: string; index: number }
type Segments = Iterable<Segment> & { containing?: (index: number) => Segment | undefined }
type GraphemeSegmenter = { segment: (text: string) => Segments }
let segmenter: GraphemeSegmenter | null | undefined

function nativeSegmenter(): GraphemeSegmenter | null {
  if (segmenter !== undefined) return segmenter
  const Constructor = (Intl as typeof Intl & { Segmenter?: new (locale?: string, options?: { granularity: string }) => GraphemeSegmenter }).Segmenter
  segmenter = Constructor ? new Constructor(undefined, { granularity: 'grapheme' }) : null
  return segmenter
}

// Unsupported browsers keep the complete static string instead of splitting emoji.
export function splitGraphemes(text: string, maximum = Infinity): string[] | null {
  const native = nativeSegmenter()
  if (!native) return null
  const parts: string[] = []
  for (const part of native.segment(text)) {
    if (parts.length >= maximum) return null
    parts.push(part.segment)
  }
  return parts
}

export function appendedGraphemes(previous: string, text: string, maximum: number): string[] | null {
  const native = nativeSegmenter()
  if (!native || !text.startsWith(previous)) return null
  if (previous) {
    const before = native.segment(previous).containing?.(previous.length - 1)
    const after = native.segment(text).containing?.(previous.length - 1)
    // An appended combining mark, joiner or regional indicator can extend the
    // previous final grapheme. Render the full string statically in that case.
    if (!before || !after || before.index !== after.index || before.segment !== after.segment) return null
  }
  return splitGraphemes(text.slice(previous.length), maximum)
}

export function fileNameParts(name: string): { start: string; end: string } {
  const parts = splitGraphemes(name)
  if (!parts || parts.length < 12) return { start: '', end: name }
  const dot = parts.lastIndexOf('.')
  const extensionStart = dot > 0 && dot < parts.length - 1 ? dot : parts.length
  const endStart = Math.max(1, extensionStart - 6)
  return { start: parts.slice(0, endStart).join(''), end: parts.slice(endStart).join('') }
}
