import { h } from 'vue'
import type { VNodeChild } from 'vue'
import katex from 'katex'

// A closed math delimiter is required. Partial streaming formulas remain text.
export const mathPattern = /(?<!\\)\$\$([\s\S]{1,16384}?)\$\$|\\\[([\s\S]{1,16384}?)\\\]|(?<![\\$])\$(?!\$)([^$\n]{1,8192}?)(?<!\\)\$(?!\$)|\\\(([^\n]{1,8192}?)\\\)/g

export function mathNode(latex: string, display: boolean): VNodeChild {
  try {
    // Only trusted library output becomes HTML. Each expression has fresh macro
    // state; model HTML, links, external images and custom HTML commands stay off.
    const html = katex.renderToString(latex, { displayMode: display, throwOnError: true,
      trust: false, strict: 'ignore', maxExpand: 1000, maxSize: 20, macros: {}, output: 'htmlAndMathml' })
    return h('span', { class: ['math-formula', display && 'math-formula-display'], innerHTML: html })
  } catch {
    return h('code', { class: 'math-formula-source', 'aria-label': '公式原式，暂未排版' }, latex)
  }
}

export function formulaText(text: string): VNodeChild[] {
  const parts: VNodeChild[] = []
  let offset = 0, count = 0
  for (const match of text.matchAll(mathPattern)) {
    if (count++ >= 128) break
    parts.push(text.slice(offset, match.index), mathNode(match[1] || match[2] || match[3] || match[4], !!(match[1] || match[2])))
    offset = match.index! + match[0].length
  }
  parts.push(text.slice(offset))
  return parts
}
