<script setup lang="ts">
import { SYMBOL_OUTLINES } from './brandSymbol'
</script>

<template>
  <svg class="brand-symbol" viewBox="0 0 200 200" aria-hidden="true" focusable="false"><path v-for="(d, index) in SYMBOL_OUTLINES" :key="index" :d="d" fill="currentColor" /></svg>
</template>

<style>
/* Size comes from the caller's class. */
:where(.brand-symbol) { display: block; overflow: visible; }
</style>
