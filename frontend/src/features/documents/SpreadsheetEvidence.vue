<script setup lang="ts">
import { computed, ref, watch } from 'vue'

type SourceCell = {
  cell: string; value: string; formula?: string | null; cached_value?: string | null
  date_system?: string; row_hidden?: boolean; column_hidden?: boolean; sheet_hidden?: boolean
  merged_range?: string | null
  number_format?: { status?: string; num_fmt_id?: number | null; format_code?: string | null }
}
const props = defineProps<{ metadata: Record<string, unknown> }>()
const offset = ref(0)
const cells = computed(() => Array.isArray(props.metadata.cells)
  ? props.metadata.cells.filter((cell): cell is SourceCell => !!cell && typeof cell === 'object'
    && typeof cell.cell === 'string' && typeof cell.value === 'string') : [])
const page = computed(() => cells.value.slice(offset.value, offset.value + 100))
watch(() => props.metadata, () => { offset.value = 0 })
function formatLabel(cell: SourceCell) {
  const format = cell.number_format
  if (!format || typeof format !== 'object') return '未记录显示格式'
  if (format.status === 'general') return '原始值 · General'
  return `${format.format_code || `格式ID ${format.num_fmt_id ?? '未知'}`} · 显示未换算`
}
</script>

<template>
  <section class="spreadsheet-evidence" aria-label="原始单元格记录">
    <h4>原始单元格记录</h4>
    <p>格式可能改变显示的单位、百分比或日期。以下保留文件中的原始值，公式缓存仍需核验。</p>
    <p v-if="cells[0]?.date_system">工作簿日期系统：{{ cells[0].date_system }}，数字保持原值。</p>
    <div class="spreadsheet-scroll" tabindex="0" aria-label="单元格记录，可横向滚动">
      <table>
        <caption>{{ metadata.sheet }} · 原始值与来源</caption>
        <thead><tr><th scope="col">单元格</th><th scope="col">原始值</th><th scope="col">显示格式</th><th scope="col">公式与缓存</th><th scope="col">来源标记</th></tr></thead>
        <tbody><tr v-for="cell in page" :key="cell.cell">
          <th scope="row">{{ cell.cell }}</th><td>{{ cell.value }}</td><td>{{ formatLabel(cell) }}</td>
          <td><template v-if="cell.formula != null">公式：{{ cell.formula }}<br>缓存：{{ cell.cached_value ?? '缺失' }}（未验证）</template><template v-else>—</template></td>
          <td>{{ [cell.sheet_hidden ? '隐藏工作表' : '', cell.row_hidden ? '隐藏行' : '', cell.column_hidden ? '隐藏列' : '', cell.merged_range ? `合并 ${cell.merged_range}` : ''].filter(Boolean).join('；') || '—' }}</td>
        </tr></tbody>
      </table>
    </div>
    <nav aria-label="单元格记录分页">
      <button type="button" :disabled="offset === 0" @click="offset -= 100">上一页单元格</button>
      <span>{{ cells.length ? offset + 1 : 0 }}–{{ Math.min(offset + 100, cells.length) }} / {{ cells.length }}</span>
      <button type="button" :disabled="offset + 100 >= cells.length" @click="offset += 100">下一页单元格</button>
    </nav>
  </section>
</template>

<style scoped>
.spreadsheet-evidence { margin-block: 16px; min-width: 0; font-size: 12px; }
.spreadsheet-evidence h4 { margin: 0; font-size: 13px; }
.spreadsheet-evidence p { color: var(--mra-muted); line-height: 1.6; }
.spreadsheet-scroll { overflow-x: auto; max-width: 100%; border: 1px solid var(--mra-border); }
.spreadsheet-scroll:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
.spreadsheet-evidence table { min-width: 580px; table-layout: fixed; width: 100%; border-collapse: collapse; }
.spreadsheet-evidence caption { text-align: left; padding: 10px; background: var(--mra-surface-raised); }
.spreadsheet-evidence th, .spreadsheet-evidence td { padding: 8px; border-bottom: 1px solid var(--mra-border); vertical-align: top; text-align: left; white-space: pre-wrap; overflow-wrap: anywhere; }
.spreadsheet-evidence th:first-child { width: 58px; }
.spreadsheet-evidence nav { display: flex; justify-content: space-between; gap: 8px; align-items: center; margin-top: 12px; }
.spreadsheet-evidence nav button { padding: 8px; color: var(--mra-accent); border: 1px solid var(--mra-border); border-radius: 4px; background: var(--mra-surface); font: inherit; cursor: pointer; }
.spreadsheet-evidence nav button:disabled { opacity: .5; cursor: default; }
.spreadsheet-evidence nav button:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 2px; }
</style>
