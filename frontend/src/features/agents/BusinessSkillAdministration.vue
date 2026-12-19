<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { useAutoSearch } from '../../autoSearch'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import { managementRequest, message, type ManagementProps } from '../administration/managementHttp'
import UiIcon from '../../ui/UiIcon.vue'
import { businessTextLength, isBusinessSkillDetail, isBusinessSkillPage, isManagedBusinessSkill, normalizeBusinessText, skillTaskLabels, validBusinessText, type BusinessSkillDetail, type ManagedBusinessSkill, type SkillTaskKind } from './businessSkills'

const props = defineProps<ManagementProps & { contextKey: number }>()
const emit = defineEmits<{ 'identity-expired': [] }>()
const rows = ref<ManagedBusinessSkill[]>([]), query = ref(''), offset = ref(0), more = ref(false), loading = ref(false), loaded = ref(false), error = ref(''), notice = ref('')
const dialog = ref<HTMLDialogElement | null>(null), opened = ref(false), detail = ref<BusinessSkillDetail | null>(null), selectedId = ref<number | null>(null)
const name = ref(''), taskKind = ref<SkillTaskKind>('qa'), text = ref(''), reading = ref(false), pending = ref(false), stale = ref(false), writeError = ref('')
const confirming = ref<'publish' | 'enable' | 'disable' | null>(null)
let alive = true, generation = 0, listRequest = 0, actionGeneration = 0, appliedQuery = ''
const normalizedText = computed(() => normalizeBusinessText(text.value))
const validDraft = computed(() => validBusinessText(name.value.trim(), 100, 1) && validBusinessText(normalizedText.value, 8000, 1))
// Display-only split of the current page into published and never-published columns.
const publishedRows = computed(() => rows.value.filter(row => row.published_version !== null))
const draftRows = computed(() => rows.value.filter(row => row.published_version === null))
const dirty = computed(() =>!detail.value || name.value.trim() !== detail.value.name || taskKind.value !== detail.value.task_kind || normalizedText.value !== detail.value.draft_text)
function guard() { const epoch = generation, owner = props.ownerId, context = props.contextKey; return () => alive && epoch === generation && owner === props.ownerId && context === props.contextKey }
function actionGuard() { const scope = guard(), action = actionGeneration; return () => scope() && action === actionGeneration && opened.value }
function close(notify = true) {
  if (pending.value && notify) notice.value = '模板操作的提交结果待确认，请等待请求收束后重新读取；不会自动重试。'
  actionGeneration++; opened.value = false; confirming.value = null; detail.value = null; selectedId.value = null; reading.value = false; name.value = ''; text.value = ''; dialog.value?.close()
}
const backdrop = dialogBackdrop(close)
async function request(path: string, current: () => boolean, body?: unknown, method = 'POST', status = 200) {
  const headers = body === undefined ? {} : await props.getCsrf(current)
  if (!current()) throw new Error('操作已取消')
  return managementRequest(`/api/agent-skills/${path}`, current, () => emit('identity-expired'), body === undefined ? {} : {
    method, headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }, [status])
}
async function load(next = 0) {
  if (pending.value || !props.ownerId) return
  const scope = guard(), read = ++listRequest, current = () => scope() && read === listRequest
  loading.value = true; loaded.value = false; error.value = ''; rows.value = []
  try {
    const parameters = new URLSearchParams({ view: 'management', q: appliedQuery, limit: '30', offset: String(next) })
    const data = await request(`?${parameters}`, current)
    if (!current()) return
    if (!isBusinessSkillPage(data, next, isManagedBusinessSkill)) throw new Error('模板管理目录回执不匹配')
    rows.value = data.results; offset.value = next; more.value = data.has_next; loaded.value = true
  } catch (failure) { if (current()) error.value = message(failure) }
  finally { if (current()) loading.value = false }
}
function search() { if (pending.value) return; close(); appliedQuery = query.value.trim(); void load() }
async function read(preserveDraft = true) {
  const id = selectedId.value
  if (id === null || reading.value || pending.value || !opened.value) return
  const current = actionGuard(); reading.value = true; writeError.value = ''; confirming.value = null
  try {
    const data = await request(`${id}/`, current)
    if (!current()) return
    if (!isBusinessSkillDetail(data) || data.id !== id) throw new Error('模板详情回执不匹配')
    detail.value = data; stale.value = false
    if (!preserveDraft) { name.value = data.name; taskKind.value = data.task_kind; text.value = data.draft_text }
  } catch (failure) { if (current()) { stale.value = true; writeError.value = message(failure) } }
  finally { if (current()) reading.value = false }
}
async function open(row: ManagedBusinessSkill | null = null) {
  if (pending.value || !props.ownerId) return
  close(); opened.value = true; selectedId.value = row?.id ?? null; taskKind.value = 'qa'; stale.value = false; writeError.value = ''
  const current = actionGuard(); await nextTick(); if (!current()) return
  dialog.value?.showModal(); if (row) void read(false)
}
async function submit(action: 'save' | 'publish' | 'enable' | 'disable') {
  const before = detail.value, id = selectedId.value
  if (!opened.value || pending.value || reading.value || stale.value || !validDraft.value
      || action === 'save' && !dirty.value || action !== 'save' && (!before || dirty.value || confirming.value !== action)
      || action === 'enable' && (before?.enabled || before?.published_version === null) || action === 'disable' && !before?.enabled) return
  const scope = guard(), current = actionGuard(), requestedName = name.value.trim(), requestedKind = taskKind.value, requestedText = normalizedText.value
  const body = action === 'save' ? { name: requestedName, task_kind: requestedKind, text: requestedText, ...(before ? { expected_revision: before.revision } : {}) }
    : action === 'publish' ? { expected_revision: before!.revision } : { enabled: action === 'enable', expected_revision: before!.revision }
  pending.value = true; writeError.value = ''; notice.value = ''
  try {
    const path = action === 'save' ? id === null ? '' : `${id}/` : `${id}/${action === 'publish' ? 'publish' : 'availability'}/`
    const data = await request(path, current, body, action === 'save' && id !== null ? 'PATCH' : 'POST', id === null ? 201 : 200)
    if (!current()) return
    if (!isBusinessSkillDetail(data) || id !== null && data.id !== id || data.revision !== (before?.revision ?? 0) + 1
      || data.name !== requestedName || data.task_kind !== requestedKind || data.draft_text !== requestedText
      || (action === 'save' ? data.enabled !== (before?.enabled ?? false) || data.published_version !== (before?.published_version ?? null)
        : action === 'publish' ? !data.enabled || data.published_version !== (before!.published_version ?? 0) + 1
        : data.enabled !== (action === 'enable') || data.published_version !== before!.published_version)) throw new Error('模板操作回执未确认，请重新读取')
    detail.value = data; selectedId.value = data.id; name.value = data.name; taskKind.value = data.task_kind; text.value = data.draft_text; confirming.value = null
    notice.value = action === 'save' ? '草稿已保存，当前发布版本保持不变。' : action === 'publish' ? `已发布版本 ${data.published_version}，仅影响之后新建的运行。` : action === 'enable' ? '已启用当前发布版本。' : '已停用，后续新问答不再使用此模板。'
    pending.value = false; void load(offset.value)
  } catch (failure) { if (current()) { stale.value = true; writeError.value = `${message(failure)}。当前草稿已保留，请明确重新读取和核对后再提交；不会自动重试。` } }
  finally { if (scope()) pending.value = false }
}
watch(() => [props.ownerId, props.contextKey], () => {
  generation++; listRequest++; close(false); pending.value = false; loading.value = false; query.value = ''; appliedQuery = ''; notice.value = ''; void load()
}, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; generation++; listRequest++; close(false) })
useAutoSearch(query, search)
</script>

<template>
  <section class="business-skill-administration" aria-label="业务文字模板管理">
    <div class="ws-toolbar">
      <form class="skill-search" @submit.prevent="search"><label class="ws-search"><UiIcon name="search" /><span class="ws-sr-only">搜索草稿名称</span><input v-model="query" maxlength="200" :disabled="pending" placeholder="搜索草稿名称"></label></form>
      <div class="ws-toolbar-actions"><button type="button" class="primary" :disabled="pending" @click="open()">新建草稿</button></div>
    </div>
    <LoadingPulse v-if="loading" label="正在读取模板目录…" /><p v-if="error" class="alert skill-message" role="alert">{{ error }}</p><p v-if="notice" class="notice skill-message" role="status">{{ notice }}</p>
    <div class="skill-columns">
      <section v-for="column in [{ key: 'published', title: '已发布', items: publishedRows }, { key: 'draft', title: '草稿', items: draftRows }]" :key="column.key" class="skill-column" :aria-labelledby="`skill-column-${column.key}`">
        <div class="skill-column-heading"><h2 :id="`skill-column-${column.key}`">{{ column.title }}</h2><span class="ws-badge" :class="column.key === 'draft' ? 'amber' : ''">{{ column.items.length }} 个模板</span></div>
        <ul class="skill-cards">
          <li v-for="row in column.items" :key="row.id" class="skill-card">
            <button type="button" class="skill-card-title" :disabled="pending" @click="open(row)">{{ row.name }}（草稿）</button>
            <p class="skill-card-meta"><span class="ws-badge" :class="row.enabled ? 'green' : row.published_version === null ? 'amber' : ''">{{ row.enabled ? '启用' : '停用' }}</span><span>{{ row.published_version === null ? '尚未发布' : `当前发布版本 ${row.published_version}` }}</span></p>
            <p class="skill-card-tags"><span class="skill-tag">草稿类型 {{ skillTaskLabels[row.task_kind] }}</span></p>
            <p class="skill-card-foot">修订 {{ row.revision }}</p>
          </li>
        </ul>
        <p v-if="loaded && !loading && rows.length && !column.items.length" class="muted skill-column-empty">暂无</p>
      </section>
    </div>
    <p v-if="loaded && !loading && !error && !rows.length" class="muted ws-table-empty">没有符合条件的模板</p>
    <nav class="ws-table-footer" aria-label="模板管理分页"><span>第 {{ offset / 30 + 1 }} 页</span><span class="skill-pager"><button type="button" class="quiet" :disabled="loading || pending || offset === 0" @click="load(offset - 30)">上一页</button><button type="button" class="quiet" :disabled="loading || pending || !more" @click="load(offset + 30)">下一页</button></span></nav>
    <p class="skill-note"><UiIcon name="shield" /><span>目录名称和类型为草稿值。发布并启用的唯一基础模板用于后续同类型问答，每种类型请只启用一份。</span></p>
    <dialog v-if="opened" ref="dialog" class="skill-drawer" aria-labelledby="business-skill-heading" @cancel.prevent="close()" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
      <header class="skill-drawer-heading"><p class="eyebrow">业务模板</p><h2 id="business-skill-heading">{{ selectedId === null ? '新建业务模板草稿' : `编辑模板 #${selectedId} 草稿` }}</h2></header>
      <div class="skill-drawer-content">
        <LoadingPulse v-if="reading" label="正在读取当前草稿…" />
        <dl v-if="detail" class="skill-panel skill-facts">
          <dt>当前修订</dt><dd>{{ detail.revision }}</dd>
          <dt>发布版本</dt><dd>{{ detail.published_version === null ? '尚未发布' : `发布版本 ${detail.published_version}` }}</dd>
          <dt>启用状态</dt><dd><span class="ws-badge" :class="detail.enabled ? 'green' : 'amber'">{{ detail.enabled ? '已启用' : '已停用' }}</span></dd>
        </dl>
        <form class="skill-panel" @submit.prevent="submit('save')"><fieldset :disabled="pending || reading || stale"><legend>草稿内容</legend>
          <div class="skill-fields"><label>草稿名称<input v-model="name" maxlength="200" required></label><label>草稿任务类型<select v-model="taskKind"><option v-for="(label, kind) in skillTaskLabels" :key="kind" :value="kind">{{ label }}</option></select></label></div>
          <label>草稿文字<textarea v-model="text" maxlength="16000" rows="12" required></textarea></label>
          <p class="muted">{{ businessTextLength(normalizedText) }} / 8000 字符；保存时换行统一为 LF。模板文字不授予额外资料、工具或模型权限。</p>
          <div class="skill-actions"><button type="submit" :disabled="!validDraft || !dirty">保存草稿</button></div>
        </fieldset></form>
        <p v-if="writeError" class="alert" role="alert">{{ writeError }}</p>
        <div v-if="selectedId !== null" class="skill-actions skill-read-actions"><button type="button" class="quiet" :disabled="pending || reading" @click="read(true)">读取当前修订并保留本地草稿</button><button type="button" class="quiet" :disabled="pending || reading" @click="read(false)">用服务器草稿替换本地内容</button></div>
        <details v-if="selectedId !== null && detail && dirty" class="skill-panel skill-compare"><summary>对照服务器当前草稿</summary><p>{{ detail.name }} · {{ skillTaskLabels[detail.task_kind] }}</p><pre>{{ detail.draft_text }}</pre></details>
        <section v-if="detail" class="skill-panel" aria-labelledby="skill-release-heading"><h3 id="skill-release-heading">版本发布</h3>
          <p v-if="dirty" class="muted">请先明确保存草稿，再发布或改变启用状态。</p>
          <div class="skill-actions"><button type="button" class="primary" :disabled="pending || reading || stale || dirty" @click="confirming = 'publish'">发布草稿为新版本</button><button v-if="detail.enabled" type="button" :disabled="pending || reading || stale || dirty" @click="confirming = 'disable'">停用当前模板</button><button v-else type="button" :disabled="pending || reading || stale || dirty || detail.published_version === null" @click="confirming = 'enable'">启用当前发布版本</button></div>
          <div v-if="confirming" class="skill-confirm"><h3><UiIcon name="lock" />{{ confirming === 'publish' ? '确认发布新的不可变版本' : confirming === 'enable' ? '确认启用已发布版本' : '确认停用模板' }}</h3><p class="muted">{{ confirming === 'publish' ? '将固定当前草稿的名称、任务类型和文字；现有运行保留原版本。' : confirming === 'enable' ? '只启用当前已发布版本，不发布未保存内容。' : '阻止之后新建的运行使用此模板，已创建的运行保持原版本。' }}</p><button type="button" :disabled="pending || reading || stale || dirty" @click="submit(confirming)">{{ pending ? '正在提交…' : '确认执行' }}</button></div>
        </section>
      </div>
    </dialog>
  </section>
</template>
<style scoped>
.business-skill-administration { overflow-wrap: anywhere; }
.skill-search { flex: 0 1 320px; }
.skill-message { margin: 0 0 16px; }
.skill-columns { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px; align-items: start; }
.skill-column { min-width: 0; padding: 18px 20px; border-radius: 16px; background: color-mix(in srgb, var(--surface2) 56%, var(--bg)); border: 1px solid var(--border); }
.skill-column-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 0 0 14px; }
.skill-cards { display: grid; gap: 12px; margin: 0; padding: 0; list-style: none; }
.skill-card { padding: 20px 22px; border-radius: 14px; background: var(--surface); border: 1px solid var(--border); box-shadow: var(--mra-shadow-card); transition: transform .2s var(--ease), border-color .2s var(--ease), box-shadow .2s var(--ease); }
.skill-card:hover { transform: translateY(-1px); border-color: color-mix(in srgb, var(--primary) 28%, var(--border)); box-shadow: var(--mra-shadow-popover); }
.business-skill-administration .skill-card-title { display: block; min-height: 0; padding: 0; border: 0; background: none; color: var(--text); font-size: 15px; font-weight: 600; text-align: left; }
.business-skill-administration .skill-card-title:hover:not(:disabled) { background: none; color: var(--primary); }
.skill-card-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin: 16px 0 8px; color: var(--muted); font-size: 12px; }
.skill-card-tags { margin: 0; }
.skill-tag { display: inline-flex; padding: 3px 11px; border-radius: 30px; background: var(--surface2); color: var(--muted); font-size: 11px; }
.skill-card-foot { margin: 18px 0 0; padding-top: 14px; border-top: 1px solid var(--border); color: var(--muted); font-size: 12px; }
.skill-column-empty { margin: 0; padding: 30px 0; text-align: center; }
.skill-pager { display: flex; gap: 8px; }
.skill-note { display: flex; align-items: flex-start; gap: 10px; margin: 18px 0 0; padding: 14px 18px; border-radius: 8px; background: color-mix(in srgb, var(--primary-soft) 40%, var(--bg)); color: var(--muted); font-size: 11px; }
.skill-note .ws-icon { width: 15px; height: 15px; color: var(--green); }
.business-skill-administration .skill-drawer { width: min(600px, 96vw); max-width: 96vw; height: 100%; max-height: none; margin: 0 0 0 auto; padding: 0; overflow: auto; border: 0; border-left: 1px solid var(--border); border-radius: 0; color: var(--text); background: var(--bg); box-shadow: -18px 0 60px rgba(15, 23, 42, 0.14); }
.business-skill-administration .skill-drawer[open] { animation: skill-drawer-in .32s var(--ease); }
.skill-drawer::backdrop { background: var(--workspace-backdrop, rgba(15, 23, 42, 0.28)); backdrop-filter: blur(5px); }
.skill-drawer-heading { position: sticky; top: 0; z-index: 1; padding: 22px 28px; border-bottom: 1px solid var(--border); background: var(--mra-glass); backdrop-filter: blur(18px) saturate(1.4); -webkit-backdrop-filter: blur(18px) saturate(1.4); }
.skill-drawer-heading .eyebrow { margin: 0; font-size: 11px; }
.skill-drawer-heading h2 { margin: 4px 0 0; font-size: 21px; font-weight: 600; letter-spacing: -.015em; }
.skill-drawer-content { display: grid; gap: 18px; padding: 24px 28px; }
.skill-panel { margin: 0; padding: 22px 24px; border: 1px solid var(--border); border-radius: 16px; background: var(--surface); box-shadow: var(--mra-shadow-card); }
.skill-panel h3 { margin: 0 0 12px; font-size: 15px; }
.skill-facts { display: grid; grid-template-columns: max-content 1fr; gap: 12px 18px; font-size: 12px; }
.skill-facts dt { color: var(--muted); }
.skill-facts dd { margin: 0; text-align: right; }
.skill-drawer fieldset { display: grid; gap: 16px; min-width: 0; margin: 0; padding: 0; border: 0; }
.skill-drawer legend { margin-bottom: 14px; padding: 0; color: var(--text); font-size: 15px; font-weight: 600; }
.skill-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.skill-drawer label { display: grid; gap: 8px; font-size: 11px; }
.skill-drawer input, .skill-drawer textarea, .skill-drawer select { box-sizing: border-box; width: 100%; max-width: 100%; font-size: 13px; }
.skill-drawer textarea { min-height: 260px; resize: vertical; }
.skill-drawer fieldset > p { margin: 0; }
.skill-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.skill-fields + label, .skill-actions { margin: 0; }
.skill-read-actions { margin-top: -6px; }
.skill-compare summary { color: var(--muted); font-size: 12px; cursor: pointer; }
.skill-compare pre { margin: 12px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; }
.skill-confirm { margin-top: 18px; padding: 18px 20px; border-radius: 9px; background: var(--surface2); }
.skill-confirm h3 { display: flex; align-items: center; gap: 8px; margin: 0 0 6px; font-size: 14px; }
.skill-confirm .ws-icon { width: 16px; height: 16px; }
.skill-confirm p { margin: 0 0 14px; }
@keyframes skill-drawer-in { from { opacity: 0; translate: 20px 0; } to { opacity: 1; translate: 0 0; } }
@media (prefers-reduced-motion: reduce) { .business-skill-administration .skill-drawer[open] { animation: none; } }
@media (max-width: 900px) { .skill-columns { grid-template-columns: 1fr; } }
@media (max-width: 560px) { .skill-fields { grid-template-columns: 1fr; } .skill-drawer-content { padding: 20px; } }
</style>
