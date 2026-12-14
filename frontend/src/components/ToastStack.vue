<script setup>
import { useToast } from "../composables/useToast";
import AppIcon from "./AppIcon.vue";

const { toasts, dismiss } = useToast();

const styles = {
  info: "bg-slate-900/95 text-white",
  success: "bg-brand-700/95 text-white",
  warn: "bg-amber-500/95 text-white",
  error: "bg-red-600/95 text-white",
};

const icons = {
  info: "info",
  success: "check",
  warn: "warning",
  error: "circle-alert",
};
</script>

<template>
  <div
    class="pointer-events-none fixed inset-x-0 top-4 z-[100] flex flex-col items-center gap-2 px-4"
    aria-live="polite"
    role="status"
  >
    <TransitionGroup
      enter-active-class="transition duration-200"
      enter-from-class="opacity-0 -translate-y-2"
      leave-active-class="transition duration-150"
      leave-to-class="opacity-0"
    >
      <div
        v-for="item in toasts"
        :key="item.id"
        class="pointer-events-auto flex max-w-lg items-center gap-2 rounded-xl px-4 py-2.5 text-sm shadow-lg backdrop-blur"
        :class="styles[item.kind] || styles.info"
      >
        <AppIcon :name="icons[item.kind] || 'info'" :size="17" />
        <span class="leading-snug">{{ item.message }}</span>
        <button
          type="button"
          class="ml-1 rounded p-0.5 opacity-70 hover:opacity-100"
          aria-label="关闭提示"
          @click="dismiss(item.id)"
        >
          <AppIcon name="close" :size="14" />
        </button>
      </div>
    </TransitionGroup>
  </div>
</template>
