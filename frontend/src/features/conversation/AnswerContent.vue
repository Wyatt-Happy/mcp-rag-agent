<script lang="ts">
import { computed, defineComponent, h, onBeforeUnmount, ref } from 'vue'
import type { PropType, VNodeChild } from 'vue'
import { mathNode, mathPattern } from '../../mathText'

// A deliberately small Markdown subset. Model text only becomes text nodes;
// no raw HTML, images or model-supplied URLs are executed.
export default defineComponent({
  inheritAttrs: false,
  props: { text: { type: String, required: true }, citationNode: { type: Function as PropType<(marker: string, number: number) => VNodeChild>, required: true },
    revealPieces: { type: Array as PropType<{ id: number; start: number; end: number; delay: number }[]>, default: () => [] } },
  setup(props) {
    const copiedBlockIndex = ref<number | null>(null)
    let copyTimer: ReturnType<typeof setTimeout> | undefined
    async function copyCodeBlock(code: string, index: number) {
      if (!code) return
      clearTimeout(copyTimer)
      try {
        await navigator.clipboard?.writeText(code)
        copiedBlockIndex.value = index
        copyTimer = setTimeout(() => { copiedBlockIndex.value = null }, 2500)
        ;(copyTimer as { unref?: () => void } | null)?.unref?.()
      } catch { /* Clipboard unavailable keeps text selectable inside pre/code. */ }
    }
    onBeforeUnmount(() => { clearTimeout(copyTimer) })
    const content = computed(() => {
      const text = props.text.replace(/\r\n?/g, '\n')
      const lines = text.split('\n')
      const starts: number[] = []; let position = 0
      for (const line of lines) { starts.push(position); position += line.length + 1 }
      let tokensLeft = 4096
      let formulasLeft = 128
      function plain(value: string, start: number): VNodeChild[] {
        const reveal = props.revealPieces || []
        if (start < 0 || !reveal.length) return [value]
        const output: VNodeChild[] = []; let offset = 0
        for (const piece of reveal) {
          if (piece.start < start || piece.end > start + value.length) continue
          const from = piece.start - start, to = piece.end - start
          output.push(value.slice(offset, from), h('span', { key: piece.id, class: 'answer-reveal-char',
            style: { animationDelay: `${piece.delay}ms` } }, value.slice(from, to)))
          offset = to
        }
        output.push(value.slice(offset))
        return output
      }
      function inline(value: string, start = -1, emphasis = true): VNodeChild[] {
        const output: VNodeChild[] = []
        const formulas = [...value.matchAll(mathPattern)]
        if (formulas.length) {
          let offset = 0
          for (const match of formulas) {
            for (const child of inline(value.slice(offset, match.index), start < 0 ? -1 : start + offset, emphasis)) output.push(child)
            output.push(formulasLeft-- > 0
              ? mathNode(match[1] || match[2] || match[3] || match[4], !!(match[1] || match[2]))
              : match[0])
            offset = match.index! + match[0].length
          }
          // Delimiters inside a complete formula never become citation buttons.
          for (const child of inline(value.slice(offset), start < 0 ? -1 : start + offset, emphasis)) output.push(child)
          return output
        }
        const pattern = emphasis ? /\[([1-9]\d*)\]|【([1-9]\d*)】|\*\*([^*\n]{1,2048})\*\*|\*([^*\n]{1,2048})\*/g : /\[([1-9]\d*)\]|【([1-9]\d*)】/g
        let offset = 0
        for (const match of value.matchAll(pattern)) {
          if (emphasis && tokensLeft-- <= 0) {
            for (const child of inline(value.slice(offset), start < 0 ? -1 : start + offset, false)) output.push(child)
            return output
          }
          output.push(...plain(value.slice(offset, match.index), start < 0 ? -1 : start + offset))
          if (match[1] || match[2]) output.push(props.citationNode(match[0], Number(match[1] || match[2])))
          else if (match[3] || match[4]) output.push(h(match[3] ? 'strong' : 'em', inline(match[3] || match[4], start < 0 ? -1 : start + match.index! + (match[3] ? 2 : 1), false)))
          else output.push(match[0])
          offset = match.index! + match[0].length
        }
        output.push(...plain(value.slice(offset), start < 0 ? -1 : start + offset))
        return output
      }
      // Keep the lightweight layout for long answers. Authorized references
      // remain interactive, except inside fenced code or complete formulas.
      function plainBlock(first: number) {
        const children: VNodeChild[] = []
        let offset = starts[first]
        formulasLeft = 0
        function addText(end: number) {
          const body = text.slice(offset, end)
          if (!/[\[【][1-9]/.test(body)) children.push(body)
          else for (const child of inline(body, -1, false)) children.push(child)
        }
        for (let row = first; row < lines.length; row++) {
          if (!lines[row].startsWith('```')) continue
          const start = starts[row]
          addText(start)
          row++
          while (row < lines.length && !/^```\s*$/.test(lines[row])) row++
          offset = starts[row + 1] ?? text.length
          children.push(text.slice(start, offset))
        }
        addText(text.length)
        return h('p', children)
      }
      if (text.length > 131072 || lines.length > 2000) return [plainBlock(0)]
      const cells = (line: string) => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim())
      const divider = (line: string) => cells(line).every(cell => /^:?-{3,}:?$/.test(cell))
      const listItem = (line: string) => /^\s*(?:([-+*])\s+|(\d{1,4})[.)]\s+)(.+)$/.exec(line)
      const output: VNodeChild[] = []
      let i = 0
      let codeBlockIndex = 0
      while (i < lines.length) {
        if (output.length >= 512) { output.push(plainBlock(i)); break }
        const line = lines[i]
        if (!line.trim()) { i++; continue }
        const fence = /^```\s*([a-zA-Z0-9_+#.-]{1,24})?\s*$/.exec(line)
        if (fence || /^```/.test(line)) {
          const lang = fence?.[1] || ''
          const start = ++i
          while (i < lines.length && !/^```\s*$/.test(lines[i])) i++
          const rawCode = lines.slice(start, i).join('\n')
          const blockIdx = codeBlockIndex++
          const isCopied = copiedBlockIndex.value === blockIdx
          output.push(h('div', { class: 'answer-code-block' }, [
            h('div', { class: 'answer-code-head' }, [
              h('span', { class: 'answer-code-lang' }, lang || '代码'),
              h('button', {
                type: 'button',
                class: ['quiet', 'answer-code-copy', { 'is-copied': isCopied }],
                'aria-label': isCopied ? '已复制代码' : '复制代码',
                onClick: () => copyCodeBlock(rawCode, blockIdx),
              }, isCopied ? '已复制' : '复制代码'),
            ]),
            h('pre', h('code', rawCode)),
          ]))
          if (i < lines.length) i++
          continue
        }
        const heading = /^(#{1,3})\s+(.+)$/.exec(line)
        if (heading) { output.push(h(`h${Math.max(2, heading[1].length)}`, inline(heading[2], starts[i] + line.length - heading[2].length))); i++; continue }
        const item = listItem(line)
        if (item) {
          const ordered = !!item[2], items: VNodeChild[] = []
          while (i < lines.length && items.length < 100) {
            const next = listItem(lines[i])
            if (!next || !!next[2] !== ordered) break
            items.push(h('li', inline(next[3], starts[i] + lines[i].length - next[3].length))); i++
          }
          output.push(h(ordered ? 'ol' : 'ul', ordered ? { start: Number(item[2]) } : {}, items)); continue
        }
        if (line.includes('|') && i + 1 < lines.length && divider(lines[i + 1])) {
          const header = cells(line)
          if (header.length <= 24 && cells(lines[i + 1]).length === header.length) {
            i += 2
            const rows: VNodeChild[] = []
            while (i < lines.length && lines[i].includes('|') && rows.length < 100) {
              const row = cells(lines[i])
              if (row.length !== header.length) break
              rows.push(h('tr', row.map(cell => h('td', inline(cell))))); i++
            }
            output.push(h('div', { class: 'answer-table-scroll', tabindex: 0, role: 'region', 'aria-label': '回答表格' },
              h('table', [h('thead', h('tr', header.map(cell => h('th', { scope: 'col' }, inline(cell))))), h('tbody', rows)])))
            continue
          }
        }
        const start = starts[i], paragraph = [line]; i++
        while (i < lines.length && lines[i].trim() && !/^(#{1,3})\s|^```/.test(lines[i]) && !listItem(lines[i])
          && !(lines[i].includes('|') && i + 1 < lines.length && divider(lines[i + 1]))) paragraph.push(lines[i++])
        output.push(h('p', inline(paragraph.join('\n'), start)))
      }
      return output
    })
    return () => h('div', { class: 'answer-content' }, content.value)
  },
})
</script>

<style scoped>
.answer-reveal-char { animation: answer-reveal 90ms cubic-bezier(.215,.61,.355,1) both; }
@keyframes answer-reveal { from { filter: blur(6px); opacity: 0; } to { filter: blur(0); opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .answer-reveal-char { animation: none; } }
</style>
