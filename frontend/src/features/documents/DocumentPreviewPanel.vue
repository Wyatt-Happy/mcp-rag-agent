<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import UiIcon from '../../ui/UiIcon.vue'
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { formulaText } from '../../mathText'
import type { DocumentPreview, PreviewRegion } from './useDocumentPreview'
import { dialogBackdrop } from '../../dialogBackdrop'
import FileNameLabel from './FileNameLabel.vue'

const props = defineProps<{
  preview: DocumentPreview | null
  loading: boolean
  imageLoading?: boolean
  error: string
  embedded?: boolean
}>()
const FormulaText = defineComponent({
  props: { text: { type: String, required: true } },
  setup: value => () => h('span', formulaText(value.text)),
})
const emit = defineEmits<{
  close: []
  page: [direction: number]
  jumpPage: [page: number]
  region: [region: PreviewRegion]
  imageFailed: [imageUrl: string]
}>()
const busy = computed(() => Boolean(props.loading || props.imageLoading))
const regionOffset = ref(0)
const pageImage = ref<HTMLElement | null>(null)
const segmentText = ref<HTMLElement | null>(null)
const loadMoreSentinel = ref<HTMLElement | null>(null)

// 分批渲染大段文本：首屏只渲染 20 段，避免超长文档卡顿，滚动临近底部自动续载。
const BATCH_SIZE = 20
type NormalizedSegment = { chunk: string; text: string }
const allSegments = computed<NormalizedSegment[]>(() => {
  const current = props.preview
  if (!current) return []
  if (current.segments?.length) return current.segments
  if (current.text) {
    const blocks = current.text.split(/\n{2,}/).filter(item => item.trim().length > 0)
    if (blocks.length > BATCH_SIZE) {
      return blocks.map((text, index) => ({ chunk: `p-${index}`, text }))
    }
  }
  return []
})
const windowStart = ref(0)
const windowEnd = ref(BATCH_SIZE)
const visibleSegments = computed(() => allSegments.value.slice(windowStart.value, windowEnd.value))
const hasEarlierSegments = computed(() => windowStart.value > 0)
const hasMoreSegments = computed(() => windowEnd.value < allSegments.value.length)

function resetSegmentWindow() {
  const list = allSegments.value
  if (!list.length) { windowStart.value = 0; windowEnd.value = BATCH_SIZE; return }
  const focus = props.preview?.focus_chunk
  if (focus) {
    const idx = list.findIndex(item => item.chunk === focus)
    if (idx >= 0) {
      windowStart.value = Math.max(0, idx - 6)
      windowEnd.value = Math.min(list.length, idx + 18)
      return
    }
  }
  windowStart.value = 0
  windowEnd.value = Math.min(list.length, BATCH_SIZE)
}
function loadEarlierSegments() {
  windowStart.value = Math.max(0, windowStart.value - BATCH_SIZE)
}
function loadMoreSegments() {
  windowEnd.value = Math.min(allSegments.value.length, windowEnd.value + BATCH_SIZE)
}

let segmentObserver: IntersectionObserver | null = null
function setupSegmentObserver() {
  segmentObserver?.disconnect()
  segmentObserver = null
  if (typeof IntersectionObserver === 'undefined' || !loadMoreSentinel.value) return
  segmentObserver = new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting) && hasMoreSegments.value) {
      loadMoreSegments()
    }
  }, { rootMargin: '160px' })
  segmentObserver.observe(loadMoreSentinel.value)
}
watch([loadMoreSentinel, hasMoreSegments], () => { void nextTick(setupSegmentObserver) })

watch(() => [props.preview?.id, props.preview?.version, props.preview?.snapshot_sha256, props.preview?.focus_chunk, allSegments.value.length],
  () => { resetSegmentWindow() }, { immediate: true })

// Bring the cited Word/Excel passage into view once the preview renders.
watch(() => props.preview, async preview => {
  if (!preview?.focus_chunk) return
  await nextTick()
  if (!alive || props.preview !== preview) return
  segmentText.value?.querySelector<HTMLElement>('.preview-segment-focus')?.scrollIntoView({ block: 'center' })
})

// PDF 任意页跳转输入、滑块与图像缩放控制
const ZOOM_STEPS = [75, 100, 125, 150, 200] as const
const zoomPercent = ref<number>(100)
const canZoomOut = computed(() => zoomPercent.value > ZOOM_STEPS[0])
const canZoomIn = computed(() => zoomPercent.value < ZOOM_STEPS[ZOOM_STEPS.length - 1])
function stepZoom(delta: -1 | 1) {
  const index = ZOOM_STEPS.indexOf(zoomPercent.value as (typeof ZOOM_STEPS)[number])
  const baseIndex = index >= 0 ? index : 1
  const nextIndex = Math.min(ZOOM_STEPS.length - 1, Math.max(0, baseIndex + delta))
  zoomPercent.value = ZOOM_STEPS[nextIndex]!
}
function resetZoom() { zoomPercent.value = 100 }
const pageInput = ref('')
const scrubPage = ref(1)
watch(() => props.preview?.snapshot_sha256, () => { zoomPercent.value = 100 })
watch(() => props.preview?.currentPage, page => {
  if (page && page > 0) {
    pageInput.value = String(page)
    scrubPage.value = page
  } else {
    pageInput.value = ''
    scrubPage.value = 1
  }
}, { immediate: true })

function restorePageInput() {
  pageInput.value = props.preview?.currentPage ? String(props.preview.currentPage) : ''
}
function submitPageJump() {
  const preview = props.preview
  if (busy.value || !preview?.currentPage || !preview.page_count) { restorePageInput(); return }
  const parsed = Number.parseInt(pageInput.value.trim(), 10)
  if (!Number.isFinite(parsed) || parsed < 1) { restorePageInput(); return }
  const clamped = Math.min(preview.page_count, Math.max(1, parsed))
  pageInput.value = String(clamped)
  scrubPage.value = clamped
  if (clamped !== preview.currentPage) emit('jumpPage', clamped)
}
function commitScrubPage() {
  const preview = props.preview
  if (busy.value || !preview?.currentPage || !preview.page_count) return
  const clamped = Math.min(preview.page_count, Math.max(1, Math.round(scrubPage.value)))
  scrubPage.value = clamped
  if (clamped !== preview.currentPage) emit('jumpPage', clamped)
}
function handlePanelKeydown(event: KeyboardEvent) {
  if (busy.value || !props.preview?.currentPage || event.defaultPrevented || event.isComposing
      || event.altKey || event.ctrlKey || event.metaKey) return
  const target = event.target as HTMLElement | null
  if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return
  if (event.key === 'ArrowLeft' && props.preview.currentPage > 1) {
    event.preventDefault(); emit('page', -1)
  } else if (event.key === 'ArrowRight' && props.preview.currentPage < (props.preview.page_count || 0)) {
    event.preventDefault(); emit('page', 1)
  } else if (event.key === '+' || event.key === '=') {
    event.preventDefault(); stepZoom(1)
  } else if (event.key === '-') {
    event.preventDefault(); stepZoom(-1)
  } else if (event.key === '0') {
    event.preventDefault(); resetZoom()
  }
}

const panel = ref<HTMLElement | null>(null), narrow = ref(false)
const open = computed(() => Boolean(props.preview || props.loading || props.error))
let returnFocus: HTMLElement | null = null, alive = true, sequence = 0
function close() { emit('close') }
const backdrop = dialogBackdrop(close)
function restoreFocus() {
  const focus = returnFocus; returnFocus = null
  if (focus?.isConnected && !focus.closest('[inert], [hidden]')) focus.focus({ preventScroll: true })
}
async function syncPanel() {
  const current = ++sequence
  await nextTick()
  if (!alive || current !== sequence || props.embedded) return
  if (!open.value) { restoreFocus(); return }
  if (!(panel.value instanceof HTMLDialogElement)) return
  const dialog = panel.value
  if (dialog.open) return
  const active = document.activeElement
  if (active instanceof HTMLElement && !dialog.contains(active)) returnFocus = active
  if (narrow.value) dialog.showModal(); else dialog.show()
  dialog.focus({ preventScroll: true })
}
function measure() {
  const value = window.innerWidth < 720
  if (value === narrow.value) return
  narrow.value = value
  if (!props.embedded && panel.value instanceof HTMLDialogElement && panel.value.open) panel.value.close()
  void syncPanel()
}
function outside(event: PointerEvent) {
  if (props.embedded || !open.value || narrow.value || !(event.target instanceof Node)
      || panel.value?.contains(event.target)
      || event.target instanceof Element && event.target.closest('dialog[open]')) return
  close()
}
function escape(event: KeyboardEvent) {
  if (!props.embedded && open.value && event.key === 'Escape' && !event.defaultPrevented) {
    event.preventDefault(); close()
  }
}
const regions = computed(() => props.preview?.pages?.find(page => page.page === props.preview?.currentPage)?.image_regions || [])
const visibleRegions = computed(() => regions.value.slice(regionOffset.value, regionOffset.value + 20))
const highlightedPage = computed(() => props.preview?.imageUrl && props.preview.focus?.bbox ? props.preview.focus.page : null)
const highlightedSegment = computed(() => props.preview?.segments?.some(segment => segment.chunk === props.preview?.focus_chunk) || false)
function imageFailed(event: Event) {
  const image = event.currentTarget
  if (!(image instanceof HTMLImageElement)) return
  const failedUrl = image.getAttribute('src')
  if (failedUrl) emit('imageFailed', failedUrl)
}
watch(() => [props.preview?.snapshot_sha256, props.preview?.currentPage], () => { regionOffset.value = 0 })
watch(open, () => { void syncPanel() })
watch(() => props.preview?.focus, async value => {
  if (!value) return
  await nextTick()
  if (props.preview?.focus === value) { pageImage.value?.focus(); pageImage.value?.scrollIntoView({ block: 'nearest', behavior: 'auto' }) }
})
onMounted(() => {
  measure(); void syncPanel(); setupSegmentObserver()
  window.addEventListener('resize', measure); document.addEventListener('pointerdown', outside); document.addEventListener('keydown', escape)
})
onBeforeUnmount(() => {
  alive = false; sequence++; segmentObserver?.disconnect()
  window.removeEventListener('resize', measure); document.removeEventListener('pointerdown', outside); document.removeEventListener('keydown', escape)
  if (panel.value?.contains(document.activeElement)) restoreFocus()
})
</script>

<template>
  <component :is="embedded ? 'aside' : 'dialog'" v-if="open" ref="panel" class="preview-drawer" :class="{ 'preview-standalone': !embedded }" tabindex="-1" aria-label="受权原文预览" :aria-modal="!embedded && narrow || undefined"
    @keydown="handlePanelKeydown" @cancel.prevent="close" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
    <header class="preview-toolbar">
      <h2 class="preview-toolbar-title"><FileNameLabel v-if="preview" :name="preview.name" /><span v-else>文件预览</span></h2>
      <span v-if="preview" class="preview-version" :aria-label="`版本 ${preview.version}`">v{{ preview.version }}</span>
      <span v-if="highlightedPage" class="preview-hit">第 {{ highlightedPage }} 页 · 已高亮</span>
      <span v-else-if="highlightedSegment" class="preview-hit">段落已高亮</span>
      <nav v-if="preview?.currentPage" class="preview-pager" aria-label="PDF 页导航">
        <button type="button" aria-label="上一页" :disabled="busy || preview.currentPage <= 1" @click="emit('page', -1)"><UiIcon name="left" /></button>
        <form class="preview-page-form" @submit.prevent="submitPageJump">
          <input v-model="pageInput" type="text" inputmode="numeric" class="preview-page-input"
            aria-label="输入页码跳转" :title="`输入页码按回车直达（1-${preview.page_count}）`" :disabled="busy"
            @blur="restorePageInput">
        </form>
        <span class="preview-page-total" :aria-label="`第 ${preview.currentPage} 页，共 ${preview.page_count} 页`">/ {{ preview.page_count }}</span>
        <button type="button" aria-label="下一页" :disabled="busy || preview.currentPage >= (preview.page_count || 0)" @click="emit('page', 1)"><UiIcon name="right" /></button>
      </nav>
      <div v-if="preview?.currentPage" class="preview-zoom" role="group" aria-label="图像缩放">
        <button type="button" aria-label="缩小图像" title="缩小 (-)" :disabled="busy || !canZoomOut" @click="stepZoom(-1)">−</button>
        <button type="button" class="preview-zoom-reset" aria-label="重置缩放" title="重置为 100% (0)" :disabled="busy || zoomPercent === 100" @click="resetZoom">{{ zoomPercent }}%</button>
        <button type="button" aria-label="放大图像" title="放大 (+)" :disabled="busy || !canZoomIn" @click="stepZoom(1)">+</button>
      </div>
      <button v-if="!embedded" type="button" class="preview-close" aria-label="关闭原文预览" @click="close"><UiIcon name="close" /></button>
    </header>
    <LoadingPulse v-if="loading && !preview" label="正在核验原文、解析结果与页面图像" />
    <p v-if="error" role="alert">{{ error }}</p>
    <slot name="actions" />
    <template v-if="preview">
      <div v-if="preview.currentPage && (preview.page_count || 0) > 3" class="preview-scrubber" aria-label="快速跳页">
        <button type="button" class="preview-scrub-edge" :disabled="busy || preview.currentPage <= 1" @click="emit('jumpPage', 1)">首页</button>
        <input v-model.number="scrubPage" type="range" class="preview-scrub-range" :min="1" :max="preview.page_count"
          :disabled="busy" aria-label="拖动滑块快速翻页" @change="commitScrubPage">
        <span class="preview-scrub-readout">第 {{ scrubPage }} 页</span>
        <button type="button" class="preview-scrub-edge" :disabled="busy || preview.currentPage >= (preview.page_count || 0)" @click="emit('jumpPage', preview.page_count || 1)">末页</button>
      </div>
      <p v-if="preview.truncated_before" class="muted">已从引用段落附近开始显示。</p>
      <div v-if="allSegments.length" ref="segmentText" class="preview-text">
        <button v-if="hasEarlierSegments" type="button" class="preview-batch-btn" @click="loadEarlierSegments">
          展开前 {{ Math.min(BATCH_SIZE, windowStart) }} 段
        </button>
        <p v-for="segment in visibleSegments" :key="segment.chunk" class="preview-segment"
          :class="{ 'preview-segment-focus': segment.chunk === preview.focus_chunk }"
          :data-chunk="segment.chunk"><FormulaText :text="segment.text" /></p>
        <div v-if="hasMoreSegments" ref="loadMoreSentinel" class="preview-batch-footer">
          <button type="button" class="preview-batch-btn" @click="loadMoreSegments">
            已显示 {{ visibleSegments.length }} / 共 {{ allSegments.length }} 段 · 继续加载下 {{ Math.min(BATCH_SIZE, allSegments.length - windowEnd) }} 段
          </button>
        </div>
      </div>
      <div v-else-if="preview.text" class="preview-text"><FormulaText :text="preview.text" /></div>
      <p v-else-if="!preview.page_count" class="muted">该版本暂不提供文本预览，请使用引用定位。</p>
      <p v-if="preview.truncated" class="muted">文本预览已截断，请核对完整原文。</p>
      <small v-if="preview.source_spans?.length" class="muted">证据范围 {{ preview.source_spans.length }} 段，已按当前版本重新授权。</small>
      <section v-if="preview.currentPage && regions.length && ['pdf-embedded-image-regions/v1', 'pdf-embedded-image-regions/v2'].includes(preview.image_regions_version || '')" aria-label="本页原生图像区域" class="preview-regions">
        <h3>本页图像区域</h3>
        <p class="muted">{{ regions.length }} 处原文图像；区域仅用于定位，内容尚未审核，系统未生成图片摘要。</p>
        <ol v-if="visibleRegions.length" :start="regionOffset + 1">
          <li v-for="(region, index) in visibleRegions" :key="region.figure_id">
            <button type="button" :disabled="busy" :aria-label="`定位第 ${region.page} 页图像区域 ${regionOffset + index + 1}`"
              @click="emit('region', region)">图像区域 {{ regionOffset + index + 1 }} · 定位原文</button>
          </li>
        </ol>
        <nav v-if="regions.length > 20" aria-label="图像区域分页">
          <button type="button" :disabled="busy || regionOffset === 0" @click="regionOffset -= 20">上一组区域</button>
          <span>第 {{ regionOffset / 20 + 1 }} 组</span>
          <button type="button" :disabled="busy || regionOffset + 20 >= regions.length" @click="regionOffset += 20">下一组区域</button>
        </nav>
      </section>
      <div v-if="preview.currentPage && !preview.imageUrl && imageLoading" class="pdf-page-skeleton" role="status" aria-live="polite">
        <div class="pdf-skeleton-shimmer" aria-hidden="true"></div>
        <span>正在渲染第 {{ preview.currentPage }} 页原文图像…</span>
      </div>
      <div v-else-if="preview.imageUrl" class="pdf-stage">
        <div ref="pageImage" tabindex="-1" class="pdf-page" :class="{ 'is-updating': imageLoading }" :style="{ width: `${zoomPercent}%` }" aria-label="原文页面与定位区域">
          <span v-if="imageLoading" class="pdf-updating-pill" role="status">正在切换第 {{ preview.currentPage }} 页…</span>
          <img :key="preview.imageUrl" :src="preview.imageUrl" decoding="async" :alt="`原文 PDF 第 ${preview.currentPage} 页`" @error="imageFailed">
          <span v-if="preview.focus?.bbox" class="pdf-highlight" aria-label="原文证据区域"
            :style="{ left: `${preview.focus.bbox[0] * 100}%`, top: `${preview.focus.bbox[1] * 100}%`,
              width: `${(preview.focus.bbox[2] - preview.focus.bbox[0]) * 100}%`,
              height: `${(preview.focus.bbox[3] - preview.focus.bbox[1]) * 100}%` }"></span>
        </div>
      </div>
    </template>
  </component>
</template>

<style scoped>
.preview-toolbar { position: sticky; top: 0; z-index: 4; isolation: isolate; display: flex; align-items: center; gap: 8px; min-height: 44px; margin: -16px -16px 12px; padding: 6px 12px; border-bottom: 1px solid var(--border); }
.preview-toolbar::before { content: ''; position: absolute; z-index: -1; inset: 0; background: var(--mra-glass, color-mix(in srgb, var(--surface) 86%, transparent)); backdrop-filter: blur(18px) saturate(1.4); -webkit-backdrop-filter: blur(18px) saturate(1.4); pointer-events: none; }
.preview-toolbar-title { flex: 1 1 auto; min-width: 0; margin: 0; color: var(--text); font-size: 13px; font-weight: 600; white-space: nowrap; }
.preview-toolbar-title :deep(.file-name-end) { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.preview-version, .preview-hit { flex: 0 0 auto; padding: 2px 6px; border-radius: 999px; background: var(--surface2); color: var(--muted); font-size: 11px; white-space: nowrap; }
.preview-hit { color: var(--green); }
.preview-toolbar .preview-pager { display: inline-flex; flex: 0 0 auto; align-items: center; gap: 3px; margin: 0; padding: 2px 4px; border-radius: 8px; background: var(--surface2); color: var(--text); font-size: 12px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.preview-toolbar button { display: inline-grid; flex: 0 0 28px; place-content: center; min-height: 28px; width: 28px; height: 28px; padding: 0; border: 0; border-radius: 6px; background: transparent; color: var(--primary); }
.preview-toolbar button:hover:not(:disabled) { background: var(--primary-soft); }
.preview-toolbar button .ws-icon { width: 15px; height: 15px; }
.preview-page-form { display: inline-flex; align-items: center; margin: 0; }
.conversation-shell .preview-page-input,
.preview-page-input { width: 3.1em; min-height: 0; height: 22px; padding: 1px 4px; border: 1px solid var(--border); border-radius: 5px; background: var(--surface); color: var(--text); font-size: 12px; font-variant-numeric: tabular-nums; text-align: center; }
.conversation-shell .preview-page-input:focus,
.preview-page-input:focus { border-color: var(--primary); outline: none; }
.preview-page-total { padding-right: 4px; color: var(--muted); font-size: 12px; }
.preview-zoom { display: inline-flex; flex: 0 0 auto; align-items: center; gap: 2px; padding: 2px 3px; border-radius: 8px; background: var(--surface2); font-size: 11.5px; font-variant-numeric: tabular-nums; }
.preview-toolbar .preview-zoom-reset { width: auto; min-width: 44px; padding: 0 6px; font-size: 11.5px; color: var(--text); }
.pdf-stage { overflow: auto; max-width: 100%; border-radius: 10px; }
.preview-scrubber { display: flex; align-items: center; gap: 8px; margin: 0 0 12px; padding: 6px 10px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface2); font-size: 12px; }
.preview-scrub-edge { flex: none; min-height: 0; padding: 3px 8px; border: 0; border-radius: 6px; background: var(--surface); color: var(--text); font-size: 11.5px; cursor: pointer; }
.preview-scrub-edge:hover:not(:disabled) { background: var(--primary-soft); color: var(--primary); }
.preview-scrub-range { flex: 1 1 auto; min-width: 80px; accent-color: var(--primary); cursor: pointer; }
.preview-scrub-readout { flex: none; min-width: 5.5ch; text-align: right; color: var(--muted); font-size: 11.5px; font-variant-numeric: tabular-nums; }
.preview-batch-footer { margin-top: 10px; padding-top: 6px; }
.conversation-shell .preview-batch-btn,
.preview-batch-btn { display: inline-flex; align-items: center; justify-content: center; width: 100%; min-height: 0; padding: 7px 12px; border: 1px dashed var(--border); border-radius: 9px; background: var(--surface2); color: var(--muted); font-size: 12px; cursor: pointer; transition: background-color 150ms ease, color 150ms ease; }
.conversation-shell .preview-batch-btn:hover:not(:disabled),
.preview-batch-btn:hover { background: var(--primary-soft); color: var(--primary); border-color: color-mix(in srgb, var(--primary) 30%, var(--border)); }
.pdf-page-skeleton { display: grid; place-items: center; gap: 10px; min-height: 360px; padding: 24px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface2); color: var(--muted); font-size: 12.5px; text-align: center; }
.pdf-skeleton-shimmer { width: min(260px, 72%); height: 10px; border-radius: 999px; background: linear-gradient(90deg, var(--border) 25%, var(--surface) 50%, var(--border) 75%); background-size: 200% 100%; animation: pdf-skeleton-move 1.4s linear infinite; }
@keyframes pdf-skeleton-move { from { background-position: 180% 0; } to { background-position: -180% 0; } }
.pdf-page { position: relative; }
.pdf-page.is-updating img { opacity: .52; transition: opacity 160ms ease; }
.pdf-updating-pill { position: sticky; top: 52px; z-index: 3; display: inline-block; margin-bottom: 8px; padding: 3px 10px; border-radius: 999px; background: var(--surface); border: 1px solid var(--border); color: var(--primary); font-size: 11.5px; box-shadow: 0 2px 8px rgb(15 23 42 / 8%); }
.preview-regions h3 { margin: 14px 0 6px; font-size: 14px; }
.preview-regions ol { display: grid; gap: 6px; margin: 8px 0; padding-left: 24px; }
/* The cited Word/Excel passage, marked like a highlighted PDF region. */
.preview-segment { margin: 0 0 1em; padding: 2px 6px; border-radius: 6px; }
.preview-segment-focus { background: rgb(250 204 21 / 28%); box-shadow: inset 3px 0 0 rgb(202 138 4); scroll-margin-block: 96px; }
.preview-text { margin: 0 0 12px; color: var(--text, inherit); font-size: 13.5px; line-height: 1.85; white-space: pre-wrap; overflow-wrap: anywhere; }
.preview-regions button { min-height: 36px; max-width: 100%; white-space: normal; }
.preview-regions nav { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-block: 12px; }
.preview-drawer button:focus-visible { outline: 2px solid var(--mra-accent); outline-offset: 3px; }
.preview-standalone { position: fixed; z-index: 32; inset: 16px 16px 16px auto; box-sizing: border-box; margin: 0; padding: 16px; width: min(44rem, 48vw); height: calc(100dvh - 32px); max-height: none; overflow: auto; border: 1px solid var(--border); border-radius: 20px; background: var(--surface); box-shadow: var(--mra-shadow-dialog); }
.preview-standalone::backdrop { background: rgb(20 20 18 / 28%); }
@media (max-width: 719px) { .preview-standalone { inset: 8px 8px 8px auto; width: calc(100vw - 16px); height: calc(100dvh - 16px); } }
@media (max-width: 420px) { .preview-toolbar { gap: 5px; padding-inline: 8px; } }
@media (prefers-reduced-motion: reduce) { .pdf-skeleton-shimmer { animation: none; } }
@media (forced-colors: active) { .preview-toolbar::before { backdrop-filter: none; background: Canvas; } .preview-toolbar button:focus-visible { outline-color: Highlight; } }
</style>
