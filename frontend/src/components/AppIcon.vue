<script setup>
import { computed } from "vue";

const props = defineProps({
  name: { type: String, required: true },
  size: { type: [Number, String], default: 20 },
  strokeWidth: { type: [Number, String], default: 1.7 },
});

const paths = {
  robot: `
    <rect x="4" y="7" width="16" height="12" rx="4" />
    <path d="M12 7V4" /><circle cx="12" cy="3" r="1.4" />
    <circle cx="9" cy="12.5" r="1.2" /><circle cx="15" cy="12.5" r="1.2" />
    <path d="M9.5 16h5" /><path d="M2 11v4M22 11v4" />`,
  chat: `
    <path d="M21 12a8 8 0 0 1-8 8H7l-4 3v-6.5A8 8 0 0 1 11 4h2a8 8 0 0 1 8 8Z" />
    <path d="M8.5 11h7M8.5 14.5h4.5" />`,
  library: `
    <rect x="4" y="3" width="16" height="18" rx="2" />
    <path d="M8 3v18M12 8h5M12 12h5M12 16h3" />`,
  search: `
    <circle cx="11" cy="11" r="6.5" /><path d="m16 16 4.5 4.5" />`,
  settings: `
    <circle cx="12" cy="12" r="3" />
    <path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06A1.7 1.7 0 0 0 15 19.4a1.7 1.7 0 0 0-1 1.55V21a2 2 0 1 1-4 0v-.09A1.7 1.7 0 0 0 9 19.4a1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.7 1.7 0 0 0 4.6 15a1.7 1.7 0 0 0-1.55-1H3a2 2 0 1 1 0-4h.09A1.7 1.7 0 0 0 4.6 9a1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.7 1.7 0 0 0 9 4.6a1.7 1.7 0 0 0 1-1.55V3a2 2 0 1 1 4 0v.09A1.7 1.7 0 0 0 15 4.6a1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.7 1.7 0 0 0 19.4 9v.09a1.7 1.7 0 0 0 1.55 1H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.51 1Z" />`,
  send: `
    <path d="m21 3-9.5 18-2.2-7.3L2 11.5 21 3Z" /><path d="M21 3 9.3 13.7" />`,
  doc: `<path d="M6 3h8l4 4v14H6Z" /><path d="M14 3v5h4M9 13h6M9 17h4" />`,
  upload: `
    <path d="M12 16V4" /><path d="m7 9 5-5 5 5" />
    <path d="M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4" />`,
  check: `<circle cx="12" cy="12" r="9" /><path d="m8 12 3 3 5-6" />`,
  warning: `<path d="M12 3 2.5 20h19Z" /><path d="M12 9v5M12 17.2v.1" />`,
  copy: `
    <rect x="9" y="9" width="11" height="11" rx="2" />
    <path d="M15 9V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h3" />`,
  refresh: `<path d="M20 11a8 8 0 1 0-2.3 5.7" /><path d="M20 5v6h-6" />`,
  tag: `<path d="M3 12V4h8l10 10-8 8L3 12Z" /><circle cx="7.5" cy="8.5" r="1.3" />`,
  arrow: `<path d="M5 12h14M13 6l6 6-6 6" />`,
  external: `
    <path d="M14 4h6v6M20 4l-9 9" />
    <path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />`,
  menu: `<path d="M4 7h16M4 12h16M4 17h16" />`,
  close: `<path d="m6 6 12 12M18 6 6 18" />`,
  edit: `<path d="M4 20h4L19 9l-4-4L4 16v4Z" /><path d="m13.5 6.5 4 4" />`,
  trash: `<path d="M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14" /><path d="M10 11v6M14 11v6" />`,
  clock: `<circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" />`,
  chevron: `<path d="m6 9 6 6 6-6" />`,
  plus: `<path d="M12 5v14M5 12h14" />`,
  "arrow-left": `<path d="M19 12H5M11 6l-6 6 6 6" />`,
  database: `
    <ellipse cx="12" cy="5" rx="8" ry="3" />
    <path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5" />
    <path d="M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6" />`,
  server: `
    <rect x="3" y="4" width="18" height="7" rx="2" />
    <rect x="3" y="13" width="18" height="7" rx="2" />
    <path d="M7 7.5h.01M7 16.5h.01" />`,
  "hard-drive": `
    <path d="M4 13h16M6 13l1.5-7h9L18 13" />
    <rect x="3" y="13" width="18" height="7" rx="2" />
    <path d="M7 16.5h.01M11 16.5h.01" />`,
  folder: `
    <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" />`,
  sparkles: `
    <path d="M12 3l1.6 4.4L18 9l-4.4 1.6L12 15l-1.6-4.4L6 9l4.4-1.6L12 3Z" />
    <path d="M18.5 15.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7.7-1.8Z" />`,
  loader: `<path d="M12 3a9 9 0 1 0 9 9" />`,
  info: `<circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 7.8v.1" />`,
  "circle-alert": `<circle cx="12" cy="12" r="9" /><path d="M12 8v5M12 16.2v.1" />`,
  "thumbs-up": `
    <path d="M7 21V9l5-6 1.5 1.5a3 3 0 0 1 .8 2.7L13.5 9H20a2 2 0 0 1 2 2.3l-1.2 7A2 2 0 0 1 18.8 20H7Z" />
    <path d="M7 9H3v12h4" />`,
};

const inner = computed(() => paths[props.name] || paths.info);
</script>

<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    :stroke-width="strokeWidth"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    v-html="inner"
  />
</template>
