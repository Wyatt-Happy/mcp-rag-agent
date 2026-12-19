<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus'
import { useFeedbackSubmission } from './useEvidenceFeedback'

const props = defineProps<{
  libraryId: number; chunkId: string; getCsrf: () => Promise<Record<string, string>>
}>()
const emit = defineEmits<{ close: [] }>()
const category = ref('content')
const notes = ref('')
const { busy, error, submittedId, inputFrozen, open, close, submit } = useFeedbackSubmission(props.getCsrf)
watch(() => [props.libraryId, props.chunkId], () => {
  open(props.libraryId, props.chunkId); category.value = 'content'; notes.value = ''
}, { immediate: true })
onBeforeUnmount(close)
</script>

<template>
  <form class="evidence-feedback-form" aria-label="证据问题反馈" @submit.prevent="submit(category, notes)">
    <template v-if="submittedId === null">
      <label>问题类型<ElSelect v-model="category" aria-label="问题类型" :disabled="inputFrozen">
        <ElOption label="内容问题" value="content" /><ElOption label="定位问题" value="locator" />
        <ElOption label="解析质量" value="quality" /><ElOption label="其他问题" value="other" />
      </ElSelect></label>
      <label>问题说明<ElInput v-model="notes" type="textarea" :rows="3" :maxlength="2000"
        aria-label="问题说明" :disabled="inputFrozen" /></label>
      <p v-if="error" class="feedback-form-error" role="alert">{{ error }}</p>
      <div class="feedback-form-actions">
        <ElButton native-type="submit" type="primary" :disabled="busy">{{ busy ? '正在提交' : inputFrozen ? '重试提交' : '提交问题' }}</ElButton>
        <ElButton :disabled="busy" @click="emit('close')">关闭</ElButton>
      </div>
    </template>
    <template v-else><p class="feedback-form-success" role="status">反馈 #{{ submittedId }} 已提交，待核验</p>
      <ElButton @click="emit('close')">关闭</ElButton></template>
  </form>
</template>

<style scoped>
.evidence-feedback-form { display: grid; gap: 12px; margin-top: 12px; padding-block: 14px; border-block: 1px solid var(--mra-border); }
.evidence-feedback-form label { display: grid; gap: 6px; font-size: 12px; color: var(--mra-muted); }
.feedback-form-actions { display: flex; gap: 8px; }
.feedback-form-error { margin: 0; font-size: 12px; color: var(--mra-danger); overflow-wrap: anywhere; }
.feedback-form-success { margin: 0; font-size: 13px; color: var(--mra-success); }
</style>
