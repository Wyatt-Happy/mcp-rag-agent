export type TurnTask = {
  task_id: number; title: string; question: string; intent: 'retrieve' | 'reuse' | 'direct' | 'web'
  status: 'pending' | 'running' | 'awaiting_input' | 'completed' | 'failed'
  message_id?: number; answer?: string; citations?: Record<string, unknown>[]
  final_summary?: boolean
  restart?: true
}
const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value)
// Task numbers are stored in a PositiveSmallIntegerField and start at one.
const MAX_TASK_ID = 32767
export function validTaskId(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 1 && value <= MAX_TASK_ID
}
export function validTurnTask(value: unknown): value is TurnTask {
  if (!record(value) || !validTaskId(value.task_id) || typeof value.title !== 'string' || !value.title.trim() || value.title.length > 200
    || typeof value.question !== 'string' || !value.question.trim() || value.question.length > 8000
    || !['retrieve', 'reuse', 'direct', 'web'].includes(String(value.intent))
    || !['pending', 'running', 'awaiting_input', 'completed', 'failed'].includes(String(value.status))
    || 'final_summary' in value && typeof value.final_summary !== 'boolean'
    || 'restart' in value && (value.restart !== true || value.status !== 'running')) return false
  const completed = value.status === 'completed'
  const hasAnswer = typeof value.answer === 'string'
    && Array.isArray(value.citations) && value.citations.every(record)
  if (completed) return typeof value.message_id === 'number' && Number.isSafeInteger(value.message_id)
    && value.message_id > 0 && hasAnswer
  return value.message_id === undefined
    && (value.answer === undefined && value.citations === undefined
      || (value.status === 'awaiting_input' || value.status === 'failed') && hasAnswer)
}
export function validTurnTasks(value: unknown): value is TurnTask[] {
  return Array.isArray(value) && value.length <= MAX_TASK_ID
    && value.every((task, index) => validTurnTask(task) && task.task_id === index + 1)
}
export function applyTurnTask(previous: TurnTask[], incoming: TurnTask): TurnTask[] | null {
  const old = previous.find(task => task.task_id === incoming.task_id)
  if (!old) return incoming.task_id === previous.length + 1 && incoming.status === 'pending' ? [...previous, incoming] : null
  const { restart, ...next } = incoming
  if (old.title !== incoming.title || old.status !== 'pending' && old.question !== incoming.question
    || old.status === 'completed' && JSON.stringify(old) !== JSON.stringify(incoming)
    || old.status === 'failed' && incoming.status !== 'failed'
    || old.status === 'running' && incoming.status === 'pending'
    || old.status === 'pending' && incoming.status === 'completed'
    || old.status === 'awaiting_input' && ['pending', 'completed'].includes(incoming.status)
    || restart && old.status !== 'awaiting_input'
    || old.status === 'awaiting_input' && old.answer && incoming.status === 'running' && !restart) return null
  return previous.map(task => task.task_id === incoming.task_id ? next : task)
}
