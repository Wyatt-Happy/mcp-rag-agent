<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { isGroupFile } from './groupWorkspaceTypes'
import type { GroupFileRow } from './groupWorkspaceTypes'
const props = defineProps<{ ownerId: number; groupId: number; file: GroupFileRow; disabled: boolean; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ changed: []; 'identity-expired': [] }>()
const action = ref<'visibility' | 'administrative-control' | null>(null), reason = ref(''), pending = ref(false), error = ref(''), stale = ref(false)
let alive = true, generation = 0
function reset() { generation++; action.value = null; reason.value = ''; pending.value = false; error.value = ''; stale.value = false }
function choose(value: 'visibility' | 'administrative-control') {
  if (pending.value || props.disabled || stale.value) return
  if (!props.file.allowed_actions.includes(value === 'visibility' ? 'set_visibility' : 'set_administrative_control')) return
  action.value = value; reason.value = ''; error.value = ''
}
async function submit() {
  const operation = action.value, row = props.file
  if (!operation || pending.value || props.disabled || stale.value || operation === 'administrative-control' && !reason.value.trim()) return
  if (!row.allowed_actions.includes(operation === 'visibility' ? 'set_visibility' : 'set_administrative_control')) return
  const epoch = generation, owner = props.ownerId, group = props.groupId
  const current = () => alive && generation === epoch && owner === props.ownerId && group === props.groupId && props.file.id === row.id
  const value = operation === 'visibility' ? !row.hidden : !row.admin_disabled
  pending.value = true; error.value = ''
  try {
    const headers = await props.getCsrf(current)
    if (!current()) return
    const body = operation === 'visibility' ? { hidden: value, expected_revision: row.revision } : { disabled: value, expected_revision: row.administrative_control_revision, reason: reason.value.trim() }
    const response = await fetch(`/api/groups/${group}/files/${row.id}/${operation}/`, { method: 'PUT', credentials: 'same-origin', cache: 'no-store', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    if (!current()) return
    if (response.status === 401) { emit('identity-expired'); return }
    if (response.status !== 200) throw new Error()
    const data: unknown = await response.json()
    if (!current()) return
    if (!data || typeof data !== 'object' || Array.isArray(data) || Object.keys(data).length !== 9 || Object.prototype.hasOwnProperty.call(data, 'name')) throw new Error()
    const projected = { ...data, name: row.name }
    if (!isGroupFile(projected, false) || projected.id !== row.id || projected.document_id !== row.document_id || projected.version_id !== row.version_id
      || operation === 'visibility' && (projected.hidden !== value || projected.revision !== row.revision + 1)
      || operation === 'administrative-control' && (projected.admin_disabled !== value || projected.administrative_control_revision !== row.administrative_control_revision + 1)) throw new Error()
    stale.value = true; action.value = null; emit('changed')
  } catch { if (current()) { stale.value = true; error.value = '操作未确认，请刷新文件后重新选择并确认，不会自动重试' } }
  finally { if (current()) pending.value = false }
}
watch(() => [props.ownerId, props.groupId, props.file.id, props.file.revision, props.file.administrative_control_revision], reset, { flush: 'sync' })
onBeforeUnmount(() => { alive = false; reset() })
</script>
<template>
  <div class="group-file-controls">
    <div v-if="file.hidden || file.admin_disabled" class="group-file-flags">
      <span v-if="file.hidden" class="ws-badge amber">本组隐藏</span>
      <span v-if="file.admin_disabled" class="ws-badge red">管理员已禁用本组来源</span>
    </div>
    <div class="group-file-buttons">
      <button v-if="file.allowed_actions.includes('set_visibility')" type="button" class="quiet" :disabled="disabled || pending || stale" @click="choose('visibility')">{{ file.hidden ? '恢复本组显示' : '在本组隐藏' }}</button>
      <button v-if="file.allowed_actions.includes('set_administrative_control')" type="button" class="quiet" :class="{ danger: !file.admin_disabled }" :disabled="disabled || pending || stale" @click="choose('administrative-control')">{{ file.admin_disabled ? '解除本组禁用' : '管理员禁用本组来源' }}</button>
    </div>
    <div v-if="action" class="group-file-confirm">
      <p>{{ action === 'visibility' ? (file.hidden ? '确认恢复本组显示？管理员禁用仍保持。' : '确认在本组隐藏？原件和其他组保留。') : (file.admin_disabled ? '确认解除管理员对本组来源的禁用？' : '确认禁用本组来源？原件和其他组保留。') }}</p>
      <label v-if="action === 'administrative-control'">原因<input v-model="reason" maxlength="500" :disabled="pending" /></label>
      <div class="group-file-confirm-actions">
        <button type="button" class="primary" :disabled="disabled || pending || stale || (action === 'administrative-control' && !reason.trim())" @click="submit">确认操作</button>
      </div>
    </div>
    <p v-if="error" class="alert" role="alert">{{ error }}</p>
  </div>
</template>
<style scoped>
.group-file-controls { display: grid; gap: 6px; justify-items: end; }
.group-file-flags { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 6px; }
.group-file-buttons { display: inline-flex; flex-wrap: nowrap; align-items: center; gap: 6px; white-space: nowrap; }
.group-file-confirm { display: grid; gap: 8px; width: min(100%, 340px); padding: 12px 14px; border-radius: 9px; background: var(--surface2); border: 1px solid var(--border); text-align: left; }
.group-file-confirm p { margin: 0; font-size: 12px; color: var(--text); line-height: 1.55; }
.group-file-confirm label { display: grid; gap: 6px; font-size: 11px; }
.group-file-confirm-actions { display: flex; justify-content: flex-end; }
</style>
