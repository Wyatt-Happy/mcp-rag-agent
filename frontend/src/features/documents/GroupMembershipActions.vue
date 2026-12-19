<script setup lang="ts">
import LoadingPulse from '../../ui/LoadingPulse.vue'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { dialogBackdrop } from '../../dialogBackdrop'
import UiIcon from '../../ui/UiIcon.vue'
import { isWorkspaceGroupCandidate } from '../conversation/projectScopes'
import type { WorkspaceGroupCandidate } from '../conversation/projectScopes'
const props = defineProps<{ ownerId: number; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ 'identity-expired': []; submitted: [] }>()
const kind = ref<'join' | 'leave' | 'invite' | null>(null), group = ref<WorkspaceGroupCandidate | null>(null), dialog = ref<HTMLDialogElement | null>(null)
const groupInput = ref(''), codeInput = ref(''), reason = ref(''), pending = ref(false), error = ref(''), receipt = ref('')
const inviteCode = ref(''), inviteLink = ref(''), expiry = ref(''), copied = ref('')
let alive = true, generation = 0, key = '', copyTimer: ReturnType<typeof setTimeout> | undefined, copyGeneration = 0
const backdrop = dialogBackdrop(close)
function close() { generation++; copyGeneration++; dialog.value?.close(); kind.value = null; group.value = null; pending.value = false; error.value = ''; receipt.value = ''; inviteCode.value = ''; inviteLink.value = ''; expiry.value = ''; copied.value = ''; groupInput.value = ''; codeInput.value = ''; reason.value = ''; key = ''; clearTimeout(copyTimer) }
function guard() { const epoch = generation, owner = props.ownerId; return () => alive && kind.value !== null && epoch === generation && owner === props.ownerId }
async function open(mode: 'join' | 'leave' | 'invite', selected: WorkspaceGroupCandidate | null = null, invitation = '') {
  close(); kind.value = mode; group.value = selected
  if (mode === 'join') codeInput.value = invitation
  if (mode !== 'join' && (!selected || selected.is_system || mode === 'invite' && !selected.is_creator || mode === 'leave' && !selected.allowed_actions.includes('request_leave'))) { close(); return }
  const current = guard(); await nextTick(); if (!current()) return
  dialog.value?.showModal()
  // The creator decided by clicking: the code is issued straight away.
  if (mode === 'invite') void submit()
}
function exact(value: unknown, keys: string[]): value is Record<string, unknown> { return !!value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === keys.length && keys.every(key => Object.prototype.hasOwnProperty.call(value, key)) }
function positive(value: unknown): value is number { return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 }
function timestamp(value: unknown) { return typeof value === 'string' && Number.isFinite(Date.parse(value)) }
function requestKey() { const bytes = new Uint8Array(24); crypto.getRandomValues(bytes); return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('') }
async function submit() {
  if (!kind.value || pending.value || receipt.value || inviteCode.value) return
  const mode = kind.value, current = guard()
  let id = group.value?.id ?? Number(groupInput.value.trim()), token: string | undefined
  if (mode === 'join' && codeInput.value.trim()) {
    const match = /^MCP\.([1-9]\d*)\.([A-Za-z0-9_-]+)$/.exec(codeInput.value.trim())
    if (!match) { error.value = '邀请码格式无效'; return }
    id = Number(match[1]); token = match[2]
  }
  if (mode === 'join' && !token) { error.value = '请输入邀请码'; return }
  if (!positive(id)) { error.value = '请输入有效邀请码'; return }
  pending.value = true; error.value = ''
  try {
    let revision: number | undefined
    if (mode === 'invite') {
      const response = await fetch(`/api/groups/${id}/`, { credentials: 'same-origin', cache: 'no-store' })
      if (!current()) return
      if (response.status === 401) { emit('identity-expired'); return }
      if (response.status !== 200) throw new Error()
      const data: unknown = await response.json()
      if (!current()) return
      if (!isWorkspaceGroupCandidate(data) || data.id !== id || !data.is_creator || data.is_system || !data.allowed_actions.includes('invite')) throw new Error()
      revision = data.revision
    }
    const headers = await props.getCsrf(current)
    if (!current()) return
    if (!key) key = requestKey()
    const body = mode === 'invite' ? { expected_revision: revision } : { idempotency_key: key, reason: reason.value.trim(), ...(token ? { invitation_token: token } : {}) }
    const response = await fetch(`/api/groups/${id}/${mode === 'invite' ? 'invitations' : `${mode}-requests`}/`, { method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== (mode === 'invite' ? 201 : 202)) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (mode === 'invite') {
      if (!exact(data, ['id', 'group_id', 'revision', 'expires_at', 'max_uses', 'uses', 'revoked', 'invitation_token'])
        || !positive(data.id) || data.group_id !== id || !positive(data.revision) || !timestamp(data.expires_at)
        || data.max_uses !== 1 || data.uses !== 0 || data.revoked !== false || typeof data.invitation_token !== 'string' || !/^[A-Za-z0-9_-]+$/.test(data.invitation_token)) throw new Error()
      inviteCode.value = `MCP.${id}.${data.invitation_token}`; inviteLink.value = `${location.origin}/#group-invite=${encodeURIComponent(inviteCode.value)}`; expiry.value = String(data.expires_at)
    } else {
      if (!exact(data, ['id', 'approval_id', 'type', 'status', 'revision', 'group_id', 'applicant_id', 'membership_clearance', 'notification_pending', 'target_summary', 'submitted_at', 'decided_at', 'decider_id', 'reason', 'decision_reason', 'allowed_actions'])
        || !positive(data.id) || data.approval_id !== data.id || data.type !== `group_${mode}` || !['pending', 'approved', 'rejected', 'cancelled'].includes(String(data.status))
        || !positive(data.revision) || data.group_id !== id || data.applicant_id !== props.ownerId || typeof data.notification_pending !== 'boolean'
        || !exact(data.target_summary, ['group_id', 'group_name']) || data.target_summary.group_id !== id || typeof data.target_summary.group_name !== 'string'
        || !timestamp(data.submitted_at) || !(data.decided_at === null || timestamp(data.decided_at)) || !(data.decider_id === null || positive(data.decider_id))
        || !(data.membership_clearance === null || typeof data.membership_clearance === 'number' && Number.isSafeInteger(data.membership_clearance) && data.membership_clearance >= 0)
        || typeof data.reason !== 'string' || typeof data.decision_reason !== 'string' || !Array.isArray(data.allowed_actions) || !data.allowed_actions.every(action => action === 'approve' || action === 'reject' || action === 'cancel')) throw new Error()
      receipt.value = data.status === 'pending' ? '申请已提交，等待创建者处理；当前成员资格尚未改变' : data.status === 'approved' ? (mode === 'join' ? '已加入该组' : '已退出该组') : data.status === 'cancelled' ? '该申请已撤销' : '该申请已被拒绝'
      emit('submitted')
    }
  } catch { if (current()) error.value = mode === 'invite' ? '邀请码生成失败，请关闭后重试' : mode === 'join' ? '邀请码无效、已被使用或已过期' : '申请未确认，请检查后明确重试；不会自动提交' }
  finally { if (current()) pending.value = false }
}
async function copy(value: string, label: string) {
  const guarded = guard(), sequence = ++copyGeneration
  const current = () => guarded() && sequence === copyGeneration
  clearTimeout(copyTimer); copied.value = ''; error.value = ''
  try { await navigator.clipboard.writeText(value); if (!current()) return; copied.value = label; clearTimeout(copyTimer); copyTimer = setTimeout(() => { copied.value = '' }, 2500) }
  catch { if (current()) error.value = '复制失败，请选中文本手动复制' }
}
watch(() => props.ownerId, close, { flush: 'sync' })
watch([groupInput, codeInput, reason], () => { if (!pending.value) { key = ''; receipt.value = ''; error.value = '' } }, { flush: 'sync' })
onBeforeUnmount(() => { alive = false; close() })
defineExpose({ open })
</script>
<template>
  <dialog v-if="kind" ref="dialog" class="group-membership-dialog" aria-labelledby="group-membership-heading" @cancel.prevent="close" @pointerdown="backdrop.pointerdown" @pointercancel="backdrop.pointercancel" @click="backdrop.click">
    <header class="membership-heading"><p class="eyebrow">{{ kind === 'invite' ? '组成员' : '项目组' }}</p><h2 id="group-membership-heading">{{ kind === 'join' ? '用邀请码加入组' : kind === 'leave' ? '退出组' : '邀请码' }}</h2></header>
    <div class="membership-content">
      <div v-if="group" class="membership-group"><span class="membership-monogram" aria-hidden="true"><UiIcon name="groups" /></span><p>{{ group.name }}</p></div>
      <section class="membership-card">
        <form v-if="kind !== 'invite' && !receipt" @submit.prevent="submit">
          <label v-if="kind === 'join'">邀请码<input v-model="codeInput" autocomplete="off" placeholder="粘贴组创建者给你的邀请码" :disabled="pending" /></label>
          <p v-else class="muted">退出后立即失去本组资料的访问；你共享过的文件仍留在组里。</p>
          <div class="membership-submit"><button type="submit" class="primary" :disabled="pending">{{ kind === 'join' ? '加入' : '确认退出' }}</button></div>
        </form>
        <template v-if="inviteCode"><div class="membership-copy"><label>邀请码<input :value="inviteCode" readonly /></label><button @click="copy(inviteCode, 'code')">{{ copied === 'code' ? '已复制' : '复制邀请码' }}</button></div>
          <div class="membership-copy"><label>邀请链接<input :value="inviteLink" readonly /></label><button @click="copy(inviteLink, 'link')">{{ copied === 'link' ? '已复制' : '复制链接' }}</button></div><p class="muted">一次有效，{{ new Date(expiry).toLocaleString('zh-CN', { hour12: false }) }} 前使用。把邀请码发给要邀请的人，对方在“项目组 › 加入组”粘贴即可直接加入。</p></template>
        <LoadingPulse v-if="pending" label="正在处理…" /><p v-if="receipt" class="notice" role="status">{{ receipt }}</p><p v-if="error" class="alert" role="alert">{{ error }}</p>
      </section>
    </div>
  </dialog>
</template>
<style scoped>
.group-membership-dialog { margin: 0 0 0 auto; width: min(600px, 96vw); max-width: 96vw; height: 100dvh; max-height: 100dvh; box-sizing: border-box; padding: 0; overflow: auto;
  border: 0; border-radius: 0; color: var(--text); background: var(--bg); box-shadow: -15px 0 70px rgb(24 52 38 / 6%); }
.group-membership-dialog[open] { animation: membership-drawer-in .48s var(--ease); }
.group-membership-dialog::backdrop { background: rgb(23 32 42 / 16%); }
.membership-heading { position: sticky; top: 0; z-index: 1; padding: 25px 30px; border-bottom: 1px solid var(--border); background: var(--bg); }
.membership-heading .eyebrow { margin: 0; font-size: 9px; }
.membership-heading h2 { margin: 5px 0 0; font-size: 23px; font-weight: 500; }
.membership-content { display: grid; gap: 18px; padding: 28px; }
.membership-group { display: flex; align-items: center; gap: 12px; }
.membership-group p { margin: 0; font-size: 14px; font-weight: 600; overflow-wrap: anywhere; }
.membership-monogram { display: inline-grid; place-content: center; width: 40px; height: 40px; flex: none; border-radius: 11px; background: var(--primary-soft); color: var(--primary); }
.membership-monogram :deep(.ws-icon) { width: 18px; height: 18px; }
.membership-card { display: grid; gap: 14px; min-width: 0; padding: 24px; border-radius: 11px; background: var(--surface); }
.membership-card form { display: grid; gap: 16px; }
.membership-card label { display: grid; gap: 8px; color: var(--text); }
.membership-card input, .membership-card textarea { box-sizing: border-box; width: 100%; }
.membership-card textarea { min-height: 96px; resize: vertical; }
.membership-card p { margin: 0; line-height: 1.6; overflow-wrap: anywhere; }
.membership-submit { display: flex; justify-content: flex-end; }
.membership-copy { display: flex; align-items: flex-end; gap: 10px; }
.membership-copy label { flex: 1; min-width: 0; }
.membership-copy button { flex: none; }
@keyframes membership-drawer-in { from { opacity: 0; translate: 20px 0; } to { opacity: 1; translate: 0 0; } }
@media (max-width: 560px) { .membership-content { padding: 18px; } .membership-copy { flex-direction: column; align-items: stretch; } }
</style>
