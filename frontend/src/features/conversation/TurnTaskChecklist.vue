<script setup lang="ts">
import type { TurnTask } from './turnTasks'
const props = defineProps<{ tasks: TurnTask[]; runStatus: string }>()
const labels: Record<string, string> = { pending: '待处理', running: '进行中', awaiting_input: '待补充', completed: '已完成', failed: '失败', stopped: '已停止' }
function displayStatus(task: TurnTask) { return ['running', 'awaiting_input'].includes(task.status) && ['failed', 'cancelled'].includes(props.runStatus) ? 'stopped' : task.status }
</script>
<template>
  <section class="turn-task-checklist" aria-label="本轮任务" aria-live="polite">
    <ol><li v-for="task in tasks" :key="task.task_id" :data-task-id="task.task_id" :data-status="displayStatus(task)">
      <span class="turn-task-circle" :class="displayStatus(task)" aria-hidden="true">{{ task.status === 'completed' ? '✓' : task.status === 'failed' ? '!' : '' }}</span>
      <span class="turn-task-title">{{ task.title }}</span><small>{{ labels[displayStatus(task)] }}{{ task.status === 'pending' && ['failed', 'cancelled'].includes(runStatus) ? '（本轮已停止）' : '' }}</small>
    </li></ol>
  </section>
</template>
<style scoped>
.turn-task-checklist { padding: 14px 18px; border: 1px solid var(--border); border-radius: 14px; background: var(--surface); color: var(--text); box-shadow: 0 4px 22px rgb(23 32 42 / 5%); }
.turn-task-checklist ol { display: grid; gap: 10px; padding: 0; margin: 0; list-style: none; }
.turn-task-checklist li { display: flex; align-items: center; gap: 10px; min-width: 0; font-size: 13px; }
.turn-task-circle { display: inline-grid; place-items: center; flex: 0 0 17px; height: 17px; border: 1px solid var(--muted); border-radius: 50%; font-size: 11px; }
.turn-task-circle.completed { color: var(--surface); border-color: var(--green); background: var(--green); }
.turn-task-circle.running { border-color: var(--blue); box-shadow: inset 0 0 0 4px var(--surface); background: var(--blue); }
.turn-task-circle.failed { color: var(--red); border-color: var(--red); }
.turn-task-title { flex: 1; overflow-wrap: anywhere; }
.turn-task-checklist small { flex: none; color: var(--muted); font-size: 11px; }
</style>
