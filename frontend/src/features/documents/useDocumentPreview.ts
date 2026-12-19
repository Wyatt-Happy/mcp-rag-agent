import { ref } from 'vue'

export type PreviewRegion = { figure_id: string; version_id: number; page: number; bbox: number[]
  source_spans: { page: number; bbox: number[] }[]; content_kind: string; quality_status: string }
export type PreviewPage = { page: number; page_label?: string; routes?: string[]; image_regions?: PreviewRegion[] }
export type DocumentPreview = { id: number; knowledge_base_id: number; source_sha256: string; name: string
  version: number; content_type: string; preview_available: boolean; text?: string; truncated?: boolean
  segments?: { chunk: string; text: string }[]; focus_chunk?: string; truncated_before?: boolean
  artifact?: { id: number; generation: number; parser_version: string }; snapshot_sha256?: string
  image_regions_version?: string | null; page_count?: number; pages?: PreviewPage[]; source_spans?: unknown[]
  coordinate_space?: string | null; render_version?: string
  focus?: { page: number; bbox: number[] } | null; currentPage?: number; imageUrl?: string | null }

function positive(value: unknown): value is number { return Number.isSafeInteger(value) && Number(value) > 0 }
function digest(value: unknown): value is string { return typeof value === 'string' && /^[a-f0-9]{64}$/.test(value) }
function box(value: unknown): value is number[] {
  return Array.isArray(value) && value.length === 4 && value.every(item => typeof item === 'number'
    && Number.isFinite(item) && item >= 0 && item <= 1) && value[0] < value[2] && value[1] < value[3]
}

export function useDocumentPreview() {
  const data = ref<DocumentPreview | null>(null)
  const loading = ref(false)
  const imageLoading = ref(false)
  const error = ref('')
  let sequence = 0
  let controller: AbortController | null = null
  let imageUrl: string | null = null

  function clearImage() { if (imageUrl) URL.revokeObjectURL(imageUrl); imageUrl = null }
  function close() {
    sequence += 1; controller?.abort(); controller = null; clearImage()
    data.value = null; loading.value = false; imageLoading.value = false; error.value = ''
  }
  function imageFailed(failedUrl: unknown) {
    if (typeof failedUrl !== 'string' || !imageUrl || failedUrl !== imageUrl
        || data.value?.imageUrl !== imageUrl) return
    close(); error.value = '页面图像不可用或访问权限已撤销，请重新打开原文'
  }
  function boundLocator(preview: DocumentPreview, page: number, bbox?: number[]) {
    return { artifact_id: preview.artifact!.id, generation: preview.artifact!.generation,
      source_sha256: preview.source_sha256, knowledge_base_id: preview.knowledge_base_id,
      snapshot_sha256: preview.snapshot_sha256, page, ...(bbox ? { bbox } : {}) }
  }
  function validatePdf(payload: DocumentPreview) {
    if (!payload.preview_available) return
    if (payload.image_regions_version != null && !['pdf-embedded-image-regions/v1', 'pdf-embedded-image-regions/v2'].includes(payload.image_regions_version)) {
      throw new Error('PDF图像区域记录版本不可用')
    }
    const visibleFrame = payload.image_regions_version === 'pdf-embedded-image-regions/v2'
      || payload.image_regions_version == null && payload.coordinate_space === 'rotated_cropbox/v1'
    if (visibleFrame
        ? payload.coordinate_space !== 'rotated_cropbox/v1' || payload.render_version !== 'pypdfium2-visible-cropbox-v1'
        : payload.coordinate_space != null || payload.render_version != null && payload.render_version !== 'pypdfium2-media-box-v1') {
      throw new Error('PDF页面坐标与渲染版本不一致')
    }
    if (!positive(payload.artifact?.id) || !positive(payload.artifact?.generation) || !digest(payload.snapshot_sha256)
        || !positive(payload.page_count) || payload.page_count > 1000 || !Array.isArray(payload.pages)
        || payload.pages.length < 1 || payload.pages.length > payload.page_count) throw new Error('PDF解析记录不可用，请重新打开文件')
    const pages = new Set<number>(); const regions = new Set<string>()
    for (const page of payload.pages) {
      if (!positive(page.page) || page.page > payload.page_count || pages.has(page.page)
          || page.image_regions !== undefined && !Array.isArray(page.image_regions)
          || (page.image_regions?.length || 0) > 1000) throw new Error('PDF页范围与当前文件不一致')
      pages.add(page.page)
      for (const region of page.image_regions || []) {
        if (!['pdf-embedded-image-regions/v1', 'pdf-embedded-image-regions/v2'].includes(payload.image_regions_version || '')
            || typeof region.figure_id !== 'string' || region.figure_id.length > 160 || regions.has(region.figure_id)
            || !new RegExp(`^${payload.id}:pdf:p${page.page}:image:[1-9][0-9]*$`).test(region.figure_id)
            || region.version_id !== payload.id || region.page !== page.page || !box(region.bbox)
            || region.content_kind !== 'embedded_image' || region.quality_status !== 'unreviewed'
            || !Array.isArray(region.source_spans) || region.source_spans.length !== 1
            || region.source_spans[0]?.page !== page.page
            || JSON.stringify(region.source_spans[0]?.bbox) !== JSON.stringify(region.bbox)) {
          throw new Error('PDF图像区域与当前原文不一致')
        }
        regions.add(region.figure_id)
        if (regions.size > 5000) throw new Error('PDF图像区域超过预览上限')
      }
    }
    if (payload.focus && (!positive(payload.focus.page) || !pages.has(payload.focus.page) || !box(payload.focus.bbox))) {
      throw new Error('PDF定位区域不可用')
    }
  }
  async function open(versionId: number, locator: Record<string, unknown> = {}, expectedLibraryId?: number,
    options: { keepVisible?: boolean } = {}) {
    const keepVisible = Boolean(options.keepVisible && data.value?.id === versionId)
    let requestId: number
    if (keepVisible) {
      sequence += 1
      controller?.abort()
      controller = null
      error.value = ''
      requestId = sequence
    } else {
      close()
      requestId = sequence
    }
    controller = new AbortController(); const signal = controller.signal
    loading.value = !keepVisible
    imageLoading.value = keepVisible
    try {
      if (!positive(versionId) || expectedLibraryId !== undefined && !positive(expectedLibraryId)) throw new Error('尚未选择有效文件范围')
      locator = locator || {}
      if ('preview_binding' in locator) {
        const binding = locator.preview_binding as Record<string, unknown> | null
        if (!binding || !positive(binding.artifact_id) || !positive(binding.generation)
            || !digest(binding.source_sha256) || !positive(binding.knowledge_base_id)) {
          throw new Error('该证据缺少可验证的解析记录，请重新检索')
        }
        locator = { ...locator, ...binding }
      }
      const bound = ['artifact_id', 'generation', 'source_sha256', 'knowledge_base_id'].some(name => locator[name] !== undefined)
      if (locator.page !== undefined && !bound) {
        throw new Error('该历史证据缺少解析代次，无法可靠定位，请重新检索')
      }
      if (bound && (!positive(locator.artifact_id) || !positive(locator.generation) || !digest(locator.source_sha256)
          || !positive(locator.knowledge_base_id) || expectedLibraryId !== undefined && locator.knowledge_base_id !== expectedLibraryId)) {
        throw new Error('文件与所选解析结果不一致，请重新打开文件')
      }
      const params = new URLSearchParams()
      if (bound) for (const name of ['artifact_id', 'generation', 'source_sha256', 'knowledge_base_id']) params.set(name, String(locator[name]))
      if (locator.snapshot_sha256 !== undefined) {
        if (!digest(locator.snapshot_sha256)) throw new Error('预览快照不可用')
        params.set('snapshot_sha256', locator.snapshot_sha256)
      }
      let page: number | undefined
      let selectedBox: number[] | undefined
      // Word/Excel evidence has no page: the cited chunk is marked inside the parsed text.
      const chunk = locator.page === undefined && !bound && typeof locator.source_chunk_id === 'string'
        && locator.source_chunk_id.length > 0 && locator.source_chunk_id.length <= 160 ? locator.source_chunk_id : undefined
      if (chunk) params.set('chunk', chunk)
      if (locator.page !== undefined) {
        if (!positive(locator.page)) throw new Error('PDF物理页序无效')
        page = locator.page; params.set('page', String(page))
        const spans = Array.isArray(locator.source_spans) ? locator.source_spans : []
        const candidate = locator.bbox || spans[0]?.bbox
        if (candidate !== undefined) {
          if (!box(candidate)) throw new Error('PDF证据区域无效')
          selectedBox = candidate; params.set('bbox', candidate.join(','))
        }
      }
      const response = await fetch(`/api/documents/versions/${versionId}/preview/?${params}`,
        { credentials: 'same-origin', cache: 'no-store', signal })
      if (!response.ok) throw new Error(response.status === 409
        ? '原文或解析结果已变化，请重新打开文件' : '预览不可用或访问权限已撤销')
      const payload: DocumentPreview = await response.json()
      if (requestId !== sequence) return
      if (payload.id !== versionId || !positive(payload.knowledge_base_id) || !digest(payload.source_sha256)
          || expectedLibraryId !== undefined && payload.knowledge_base_id !== expectedLibraryId
          || bound && (payload.artifact?.id !== locator.artifact_id || payload.artifact?.generation !== locator.generation
            || payload.source_sha256 !== locator.source_sha256 || payload.knowledge_base_id !== locator.knowledge_base_id)
          || locator.snapshot_sha256 !== undefined && payload.snapshot_sha256 !== locator.snapshot_sha256) {
        throw new Error('原文或解析结果已变化，请重新打开文件')
      }
      if (chunk && (payload.focus_chunk !== chunk || !payload.segments?.some(segment => segment.chunk === chunk))) {
        throw new Error('引用位置已变化，请重新检索')
      }
      if (payload.content_type === 'application/pdf' && payload.preview_available) {
        validatePdf(payload)
        const currentPage = page || payload.pages![0].page
        if (!payload.pages!.some(item => item.page === currentPage)
            || selectedBox && (payload.focus?.page !== page || JSON.stringify(payload.focus?.bbox) !== JSON.stringify(selectedBox))) {
          throw new Error('PDF定位范围与当前原文不一致')
        }
        loading.value = false
        imageLoading.value = true
        if (!keepVisible) {
          data.value = { ...payload, currentPage, imageUrl: null }
        }
        const imageParams = new URLSearchParams()
        for (const [name, value] of Object.entries(boundLocator(payload, currentPage))) imageParams.set(name, String(value))
        imageParams.set('representation', 'image')
        const imageResponse = await fetch(`/api/documents/versions/${versionId}/preview/?${imageParams}`,
          { credentials: 'same-origin', cache: 'no-store', signal })
        if (requestId !== sequence) return
        if (!imageResponse.ok) throw new Error(imageResponse.status === 409
          ? '原文或解析结果已变化，请重新打开文件' : '页面图像不可用或访问权限已撤销')
        if (imageResponse.headers.get('X-MCP-Preview-Snapshot') !== payload.snapshot_sha256
            || imageResponse.headers.get('Content-Type')?.split(';')[0] !== 'image/png') throw new Error('页面图像与当前解析快照不一致')
        const blob = await imageResponse.blob()
        if (requestId !== sequence) return
        const nextUrl = URL.createObjectURL(blob)
        clearImage()
        imageUrl = nextUrl
        payload.imageUrl = imageUrl; payload.currentPage = currentPage
      }
      data.value = payload
    } catch (failure) {
      if (requestId === sequence) { clearImage(); data.value = null; error.value = failure instanceof Error ? failure.message : '预览不可用' }
    } finally { if (requestId === sequence) { loading.value = false; imageLoading.value = false } }
  }
  async function goToPage(targetPage: number) {
    const preview = data.value
    if (loading.value || imageLoading.value || !preview?.artifact || !preview.currentPage
        || !Number.isSafeInteger(targetPage) || targetPage < 1 || targetPage > (preview.page_count || 0)
        || targetPage === preview.currentPage) return
    await open(preview.id, boundLocator(preview, targetPage), preview.knowledge_base_id, { keepVisible: true })
  }
  async function changePage(direction: number) {
    const preview = data.value
    if (loading.value || imageLoading.value || !preview?.artifact || !preview.currentPage || ![-1, 1].includes(direction)) return
    const page = preview.currentPage + direction
    if (page < 1 || page > (preview.page_count || 0)) return
    await open(preview.id, boundLocator(preview, page), preview.knowledge_base_id, { keepVisible: true })
  }
  async function locateRegion(region: PreviewRegion) {
    const preview = data.value
    if (loading.value || imageLoading.value || !preview?.artifact || !preview.pages?.some(page => page.page === preview.currentPage
        && page.image_regions?.some(item => item.figure_id === region.figure_id
          && item.version_id === region.version_id && item.page === region.page
          && JSON.stringify(item.bbox) === JSON.stringify(region.bbox)))) return
    await open(preview.id, boundLocator(preview, region.page, region.bbox), preview.knowledge_base_id, { keepVisible: true })
  }
  return { data, loading, imageLoading, error, open, close, changePage, goToPage, locateRegion, imageFailed }
}
