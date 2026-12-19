<script setup lang="ts">
import type { Ref } from 'vue'
import StreamedAnswerText from './StreamedAnswerText.vue'

// Streaming tokens change only this component: App passes a stable holder instead of the text,
// so its large template is not re-rendered for every chunk.
defineProps<{ stream: { text: Ref<string>; initialVisibleChars?: Ref<number> }; active: boolean; contextKey: string | number; reduceMotion?: boolean; citations?: Record<string, unknown>[]; historical?: boolean }>()
const emit = defineEmits<{ citation: [citation: Record<string, unknown>] }>()
</script>

<template>
  <StreamedAnswerText :text="stream.text.value" :initial-visible-chars="stream.initialVisibleChars?.value || 0" :active="active" :context-key="contextKey" :reduce-motion="reduceMotion" :citations="citations" :historical="historical" @citation="citation => emit('citation', citation)" />
</template>
