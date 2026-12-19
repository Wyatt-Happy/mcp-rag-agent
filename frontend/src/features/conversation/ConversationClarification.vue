<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { isClarificationAnswerReceipt, isConversationClarification } from './conversationArtifacts'
import type { ClarificationAnswerReceipt, ConversationClarification } from './conversationArtifacts'

const props = defineProps<{
  ownerId: number; runId: number; request: ConversationClarification; contextKey: string | number;
  taskTitle?: string; disabled?: boolean; getCsrf: (current?: () => boolean) => Promise<Record<string, string>>;
}>()
const emit = defineEmits<{
  answered: [receipt: ClarificationAnswerReceipt, reply: string];
  refresh: [confirm: (request: ConversationClarification) => void]; 'identity-expired': [];
}>()
const selected = ref<string[]>([]), text = ref(''), pending = ref(false), error = ref('')
const choice = ref<number | null>(null)
const replyText = computed(() => {
  const suggestions = props.request.suggestions
  if (!suggestions || choice.value === 2) return text.value
  return choice.value === 0 || choice.value === 1 ? suggestions.choices[choice.value] : ''
})
const uncertain = ref(false), needsRefresh = ref(false), now = ref(Date.now())
const expired = computed(() => now.value >= Date.parse(props.request.expires_at))
const blocked = computed(() => props.disabled || pending.value || needsRefresh.value)
let frozen: { expected_revision: number; option_ids: string[]; text: string } | null = null
let generation = 0, refreshAttempt = 0, alive = true
let controller: AbortController | null = null
let deadline: ReturnType<typeof setTimeout> | null = null
let timeout: ReturnType<typeof setTimeout> | null = null

function stop() {
  controller?.abort(); controller = null
  if (timeout !== null) clearTimeout(timeout)
  timeout = null
}
function armExpiry() {
  if (deadline !== null) clearTimeout(deadline)
  deadline = null; now.value = Date.now()
  if (!alive) return
  const epoch = generation
  const wait = Math.max(0, Math.min(2147483647, Date.parse(props.request.expires_at) - now.value))
  deadline = setTimeout(() => {
    if (!alive || epoch !== generation) return
    now.value = Date.now(); deadline = null
    // The browser clock only asks for server truth. It cannot expire or
    // approve a request, abort a submitted answer or extend its deadline.
    if (expired.value && !pending.value) refreshStatus()
  }, wait)
}
function reset() {
  generation++; stop()
  if (deadline !== null) clearTimeout(deadline)
  deadline = null
  selected.value = []; choice.value = null; text.value = ''; pending.value = false; error.value = ''
  frozen = null; uncertain.value = false; needsRefresh.value = false; now.value = Date.now()
  armExpiry()
}
function refreshStatus() {
  const attempt = ++refreshAttempt, epoch = generation
  const owner = props.ownerId, run = props.runId, context = props.contextKey
  const requestId = props.request.request_id, revision = props.request.revision, expiresAt = props.request.expires_at
  let confirmed = false
  emit('refresh', request => {
    if (confirmed || !alive || attempt !== refreshAttempt || epoch !== generation
      || props.ownerId !== owner || props.runId !== run || props.contextKey !== context
      || props.request.request_id !== requestId || props.request.revision !== revision
      || !isConversationClarification(request) || request.request_id !== requestId || request.revision !== revision
      || request.task_id !== props.request.task_id
      || request.expires_at !== expiresAt || props.request.expires_at !== expiresAt
      || Date.parse(expiresAt) <= Date.now() || pending.value || uncertain.value || frozen !== null) return
    confirmed = true
    if (needsRefresh.value) { needsRefresh.value = false; error.value = '' }
  })
}
async function submit() {
  now.value = Date.now()
  if (blocked.value) return
  const request = props.request, owner = props.ownerId, run = props.runId, context = props.contextKey
  const payload = frozen || { expected_revision: request.revision,
    option_ids: [...selected.value].sort(), text: replyText.value }
  if (payload.option_ids.length < request.selection_min || payload.option_ids.length > request.selection_max
    || new Set(payload.option_ids).size !== payload.option_ids.length
    || payload.option_ids.some(id => !request.options.some(option => option.id === id))
    || Array.from(payload.text).length > 4000
    || request.kind === 'missing_condition' && !payload.text.trim()) {
    error.value = request.kind === 'comparison_scope' ? '请选择两个不同的比较对象。' : '请补充所需条件。'
    return
  }
  const epoch = ++generation
  armExpiry()
  const current = () => alive && epoch === generation && props.ownerId === owner && props.runId === run
    && props.contextKey === context && props.request.request_id === request.request_id
    && props.request.revision === request.revision
  pending.value = true; error.value = ''
  let sent = false
  const transport = new AbortController()
  const deadlineAt = performance.now() + 15000
  const inTime = () => current() && !transport.signal.aborted && performance.now() < deadlineAt
  const interrupted = new Promise<never>((_, reject) => {
    transport.signal.addEventListener('abort', () => reject(new Error('submission stopped')), { once: true })
  })
  const bounded = <T,>(operation: () => Promise<T>): Promise<T> => Promise.race([
    interrupted,
    Promise.resolve().then(() => {
      if (!inTime()) throw new Error('submission stopped')
      return operation()
    }),
  ])
  controller = transport
  timeout = setTimeout(() => transport.abort(), 15000)
  try {
    const headers = await bounded(() => props.getCsrf(inTime))
    if (!current()) return
    const response = await bounded(() => {
      sent = true; frozen = payload
      return fetch(`/api/conversation/runs/${run}/clarifications/${request.request_id}/answer/`, {
        method: 'POST', credentials: 'same-origin', cache: 'no-store', signal: transport.signal,
        headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      })
    })
    if (!current()) return
    if (!inTime()) throw new Error('submission stopped')
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 202) {
      if ([403, 404, 409].includes(response.status)) {
        frozen = null; uncertain.value = false
        needsRefresh.value = true; error.value = '本轮状态或资料权限已变化，请重新查询。'; refreshStatus(); return
      }
      if (response.status === 400 || response.status === 429) {
        frozen = null; uncertain.value = false
        error.value = response.status === 429 ? '当前暂不能继续，请稍后重试。' : '回复未被接受，请检查选择和补充。'
        return
      }
      throw new Error('uncertain')
    }
    const receipt: unknown = await bounded(() => response.json())
    if (!current()) return
    if (!inTime()) throw new Error('submission stopped')
    if (!isClarificationAnswerReceipt(receipt) || receipt.run_id !== run || receipt.task_id !== request.task_id
      || receipt.request_id !== request.request_id || receipt.revision !== request.revision + 1) throw new Error('uncertain')
    const labels = payload.option_ids.map(id => request.options.find(option => option.id === id)?.label || '')
    const reply = [labels.length ? `选择：${labels.join('；')}` : '', payload.text].filter(Boolean).join('\n')
    emit('answered', receipt, reply)
  } catch {
    if (!current()) return
    uncertain.value = sent || frozen !== null
    error.value = uncertain.value ? '回复是否接收尚未确认。可重试相同回复。' : '暂时无法提交，请稍后再试。'
  } finally {
    if (current()) {
      stop(); pending.value = false; now.value = Date.now()
      if (expired.value) refreshStatus()
      else armExpiry()
    }
  }
}
watch([() => props.ownerId, () => props.runId, () => props.contextKey,
  () => props.request.request_id, () => props.request.revision, () => props.request.task_id], reset,
  { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { alive = false; reset() })
</script>

<template>
  <form class="conversation-clarification" :aria-busy="pending" @submit.prevent="submit">
    <h3>{{ taskTitle ? `任务 ${request.task_id} · ${taskTitle} 等待补充` : '需要您补充' }}</h3>
    <p>{{ request.question }}</p>
    <fieldset v-if="request.options.length" :disabled="blocked || uncertain">
      <legend>选择两个比较对象</legend>
      <label v-for="option in request.options" :key="option.id">
        <input v-model="selected" type="checkbox" :value="option.id"> <span>{{ option.label }}</span>
      </label>
    </fieldset>
    <fieldset v-if="request.suggestions" class="clarification-choices" :disabled="blocked || uncertain">
      <legend>请选择一项</legend>
      <label v-for="(answer, index) in [...request.suggestions.choices, '其他，自己补充']"
        :key="index" :class="{ chosen: choice === index }">
        <input v-model="choice" type="radio" :name="`choice-${request.request_id}`" :value="index" required>
        <strong>{{ 'ABC'[index] }}</strong>
        <span>{{ answer }}</span>
        <small v-if="index === request.suggestions.recommended">推荐</small>
      </label>
    </fieldset>
    <template v-if="!request.suggestions || choice === 2">
      <label :for="`clarification-${request.request_id}`">{{ request.kind === 'missing_condition' ? '补充条件' : '补充要求（可选）' }}</label>
      <textarea :id="`clarification-${request.request_id}`" v-model="text" maxlength="4000" rows="3"
        :disabled="blocked || uncertain" :required="request.kind === 'missing_condition'"></textarea>
    </template>
    <p v-if="expired" role="status">等待计时已到，正在同步服务器状态。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <div class="clarification-actions">
      <button type="submit" :disabled="blocked || (!!request.suggestions && !uncertain && !replyText.trim())">{{ pending ? '正在提交…' : uncertain ? '重试相同回复' : request.task_id === undefined ? '提交并继续本轮' : '提交并继续这项任务' }}</button>
    </div>
  </form>
</template>

<style scoped>
.conversation-clarification { padding: 14px 16px; margin: 12px 0; border: 1px solid color-mix(in srgb, var(--amber, #b45309) 28%, var(--border)); border-radius: 14px; background: color-mix(in srgb, var(--amber, #b45309) 5%, var(--surface)); color: var(--mra-text, var(--text)); min-width: 0; overflow-wrap: anywhere; box-shadow: 0 1px 2px rgb(15 23 42 / 3%); }
.conversation-clarification h3 { margin: 0 0 6px; font-size: 13px; font-weight: 600; color: var(--amber, #b45309); }
.conversation-clarification p { white-space: pre-wrap; margin: 0 0 10px; font-size: 13.5px; line-height: 1.65; }
.conversation-clarification fieldset { display: grid; gap: 8px; border: 0; padding: 6px 0; margin: 0 0 10px; }
.conversation-clarification fieldset label { display: flex; gap: 8px; align-items: flex-start; min-width: 0; padding: 7px 10px; border-radius: 9px; background: var(--surface); border: 1px solid var(--border); transition: border-color 150ms ease, background-color 150ms ease; cursor: pointer; }
.conversation-clarification fieldset label:hover { border-color: color-mix(in srgb, var(--primary) 34%, var(--border)); background: var(--surface2); }
.conversation-clarification fieldset input[type="checkbox"] { flex: 0 0 1rem; width: 1rem; height: 1rem; min-width: 1rem; padding: 0; margin: .15rem 0 0; }
.conversation-clarification fieldset label span { min-width: 0; overflow-wrap: anywhere; }
.conversation-clarification .clarification-choices { min-width: 0; font-size: 14px; line-height: 1.5; }
.clarification-choices legend { padding: 0; font-size: 13px; color: var(--muted); }
.conversation-clarification .clarification-choices label { padding: 10px 12px; cursor: pointer; }
.clarification-choices input { flex: none; margin: 3px 2px 0 0; }
.clarification-choices strong { font-weight: 600; }
.clarification-choices small { flex: none; margin-left: auto; border-radius: 6px; padding: 1px 7px; font-weight: 600; color: var(--mra-accent); background: color-mix(in srgb, var(--mra-accent) 10%, var(--surface)); }
.conversation-clarification .clarification-choices label.chosen { border-color: var(--mra-accent); background: color-mix(in srgb, var(--mra-accent) 5%, var(--surface)); }
.conversation-clarification .clarification-choices:not(:disabled) label:hover { border-color: var(--mra-accent); }
.conversation-clarification .clarification-choices:disabled label { cursor: default; }
.conversation-clarification textarea { box-sizing: border-box; display: block; width: 100%; resize: vertical; min-height: 4.5rem; max-height: 16rem; margin-top: 6px; border-radius: 10px; }
.clarification-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.conversation-clarification :is(button, input, textarea):focus-visible { outline: 2px solid var(--mra-accent, var(--primary)); outline-offset: 3px; }
</style>
