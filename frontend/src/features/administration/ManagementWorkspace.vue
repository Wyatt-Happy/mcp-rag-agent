<script setup lang="ts">
import UsersLogsWorkspace from './UsersLogsWorkspace.vue'
import AdminGroupsWorkspace from './AdminGroupsWorkspace.vue'
import FileAssignmentsWorkspace from './FileAssignmentsWorkspace.vue'
import ManagedOriginalFiles from './ManagedOriginalFiles.vue'
const props = defineProps<{ ownerId: number; page: string; getCsrf: (current?: () => boolean) => Promise<Record<string, string>> }>()
const emit = defineEmits<{ 'identity-expired': []; preview: [versionId: number, locator?: unknown] }>()
</script>
<template>
  <UsersLogsWorkspace v-if="page === 'users' || page === 'logs'" :key="`${ownerId}:${page}`" :owner-id="ownerId" :page="page" :get-csrf="props.getCsrf" @identity-expired="emit('identity-expired')" />
  <AdminGroupsWorkspace v-else-if="page === 'groups'" :key="`${ownerId}:${page}`" :owner-id="ownerId" :get-csrf="props.getCsrf" @identity-expired="emit('identity-expired')" @preview="emit('preview', $event)" />
  <FileAssignmentsWorkspace v-else-if="page === 'assignments'" :key="`${ownerId}:assignments`" :owner-id="ownerId" :get-csrf="props.getCsrf" @identity-expired="emit('identity-expired')" @preview="emit('preview', $event)" />
  <ManagedOriginalFiles v-else-if="page === 'originals'" :key="`${ownerId}:originals`" :owner-id="ownerId" :get-csrf="props.getCsrf" @identity-expired="emit('identity-expired')" @preview="emit('preview', $event)" />
</template>
