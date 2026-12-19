<script setup lang="ts">
// Line icons from the user's UI prototype (24px grid, 1.65 stroke).
const glyphs: Record<string, string> = {
  chat: 'M4 5h16v11H9l-5 4V5Z', file: 'M7 3h7l4 4v14H7V3Zm7 0v5h5M10 12h5m-5 4h5',
  graph: 'M12 12 5 5m7 7 7-7m-7 7-7 7m7-7 7 7M8 5a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm14 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM8 19a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm14 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  groups: 'M15 20v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2m13-6a4 4 0 0 1 5 4v2M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Zm4-3a4 4 0 0 1 0 7',
  settings: 'm12 3 2 3 3-1 2 3-2 3 2 3-2 3-3-1-2 3-3-2v-3l-3-1V9l3-1V5l3-2Zm3 9a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  shield: 'm12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Zm-4 9 3 3 5-6',
  arrow: 'M5 12h14m-5-5 5 5-5 5', right: 'm9 5 7 7-7 7', left: 'm15 5-7 7 7 7', plus: 'M12 5v14M5 12h14',
  search: 'M16 16l5 5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z', check: 'm5 12 5 5L20 7',
  clock: 'M12 7v5l4 2M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z', close: 'm6 6 12 12M6 18 18 6',
  more: 'M4 12h.1m7.9 0h.1m7.9 0h.1', upload: 'M12 16V3m-5 5 5-5 5 5M4 15v6h16v-6',
  eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7Zm13 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  refresh: 'M20 8a8 8 0 1 0 0 9M20 3v6h-6', moon: 'M20 14A9 9 0 0 1 10 3a9 9 0 1 0 10 11Z',
  sun: 'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
  user: 'M4 21v-2a8 8 0 0 1 16 0v2M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z', bell: 'M6 8a6 6 0 0 1 12 0v7l2 3H4l2-3V8Zm4 13h4',
  chevron: 'm6 9 6 6 6-6', lock: 'M5 10h14v11H5V10Zm3 0V6a4 4 0 0 1 8 0v4',
  trash: 'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7', edit: 'm15 4 5 5M4 20l5-1L21 7l-5-5L4 14v6Z',
  server: 'M3 3h18v7H3V3Zm0 11h18v7H3v-7ZM6 6h.1M6 17h.1', activity: 'M2 12h5l3-8 4 16 3-8h5',
  folder: 'M3 5h7l2 3h9v12H3V5Z', menu: 'M4 6h16M4 12h16M4 18h16',
  link: 'm10 14 4-4M8 16l-2 2a4 4 0 0 1-6-6l5-5a4 4 0 0 1 6 0m2 1 2-2a4 4 0 0 1 6 6l-5 5a4 4 0 0 1-6 0',
  download: 'M12 3v13m-5-5 5 5 5-5M4 16v5h16v-5',
  copy: 'M9 9h11v11H9V9Zm-4 6H4V4h11v1',
  'eye-off': 'M3 3l18 18M10.58 10.58A3 3 0 0 0 13.42 13.42M9.88 5.09A10.94 10.94 0 0 1 12 5c6 0 10 7 10 7a17.6 17.6 0 0 1-3.17 4.24M6.61 6.61A17.6 17.6 0 0 0 2 12s4 7 10 7a10.94 10.94 0 0 0 5.39-1.61',
  sparkles: 'M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3Zm7 12 .8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15ZM5 16l.7 1.8L7.5 18.5l-1.8.7L5 21l-.7-1.8-1.8-.7 1.8-.7L5 16Z',
  command: 'M18 3a3 3 0 0 0-3 3v12a3 3 0 0 0 3 3 3 3 0 0 0 3-3 3 3 0 0 0-3-3H6a3 3 0 0 0-3 3 3 3 0 0 0 3 3 3 3 0 0 0 3-3V6a3 3 0 0 0-3-3 3 3 0 0 0-3 3 3 3 0 0 0 3 3h12a3 3 0 0 0 3-3 3 3 0 0 0-3-3Z',
  key: 'M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.778 7.778 5.5 5.5 0 0 1 7.777-7.777Zm0 0L15.5 7.5m0 0 3 3L22 7l-3-3m-3.5 3.5L19 4',
  layers: 'M12 2 2 7l10 5 10-5-10-5ZM2 17l10 5 10-5M2 12l10 5 10-5',
  logout: 'M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4m7 14 5-5-5-5m5 5H9',
  sliders: 'M4 21v-7m0-4V3m8 18v-9m0-4V3m8 18v-5m0-4V3M1 14h6m2-6h6m2 8h6',
  alert: 'M12 9v4m0 4h.01M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z',
  'check-circle': 'M22 11.08V12a10 10 0 1 1-5.93-9.14M22 4 12 14.01l-3-3',
  info: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20Zm0-10v4m0-8h.01',
  'arrow-up-right': 'M7 17 17 7M7 7h10v10',
  'chevron-left': 'm15 18-6-6 6-6',
  maximize: 'M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3',
  minimize: 'M8 3v3a2 2 0 0 1-2 2H3m18 0h-3a2 2 0 0 1-2-2V3m0 18v-3a2 2 0 0 1 2-2h3M3 16h3a2 2 0 0 1 2 2v3',
  list: 'M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01',
  grid: 'M3 3h7v7H3V3Zm11 0h7v7h-7V3ZM3 14h7v7H3v-7Zm11 0h7v7h-7v-7Z',
  palette: 'M12 22a1 1 0 0 1 0-20 10 9 0 0 1 10 9 5 5 0 0 1-5 5h-2.25a1.75 1.75 0 0 0-1.4 2.8l.3.4a1.75 1.75 0 0 1-1.4 2.8H12Zm-4.5-10.5h.01m3-4h.01m4 0h.01m3 4h.01',
  play: 'M7 5v14l11-7L7 5Z',
  pause: 'M8 5h3v14H8V5Zm5 0h3v14h-3V5Z',
}
defineProps<{ name: string }>()
</script>

<template>
  <svg class="ws-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="glyphs[name] || glyphs.file" /></svg>
</template>
