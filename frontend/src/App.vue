<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import AppIcon from "./components/AppIcon.vue";
import ToastStack from "./components/ToastStack.vue";
import { useHealth } from "./composables/useHealth";

const route = useRoute();
const router = useRouter();
const { health, healthStatus, loadHealth } = useHealth();

const sidebarOpen = ref(false);
const searchText = ref("");

const navItems = [
  { name: "chat", label: "对话问答", icon: "chat", hint: "检索并生成带来源的回答" },
  { name: "knowledge", label: "知识库管理", icon: "library", hint: "浏览、编辑、导入文档" },
  { name: "debug", label: "检索调试", icon: "search", hint: "只看检索与相关性排序" },
  { name: "settings", label: "系统设置", icon: "settings", hint: "查看生效配置与存储" },
];

const statusStyles = {
  ready: "bg-brand-400",
  warn: "bg-amber-400",
  offline: "bg-red-400",
  loading: "bg-slate-400 animate-pulse",
};

const statusDot = computed(
  () => statusStyles[healthStatus.value.kind] || statusStyles.loading
);

const pageTitle = computed(() => route.meta.title || "对话问答");

const indexSummary = computed(() => {
  const index = health.data?.index;
  if (!index?.ready) return "尚未建立索引";
  return `${index.files ?? "—"} 个文件 · ${index.chunks ?? "—"} 个片段`;
});

function closeSidebar() {
  sidebarOpen.value = false;
}

function submitGlobalSearch() {
  const query = searchText.value.trim();
  if (!query) return;
  router.push({ name: "knowledge", query: { q: query } });
  closeSidebar();
}

let timer = null;

onMounted(() => {
  loadHealth();
  timer = window.setInterval(loadHealth, 30000);
});

onUnmounted(() => {
  if (timer) window.clearInterval(timer);
});

watch(
  () => route.fullPath,
  () => {
    if (route.name !== "knowledge") searchText.value = "";
    closeSidebar();
  }
);
</script>

<template>
  <div class="flex h-dvh overflow-hidden">
    <div
      v-if="sidebarOpen"
      class="fixed inset-0 z-30 bg-slate-950/40 backdrop-blur-sm lg:hidden"
      @click="closeSidebar"
    />

    <aside
      class="fixed inset-y-0 left-0 z-40 flex w-72 flex-col bg-slate-950 text-slate-300 transition-transform duration-200 lg:static lg:translate-x-0"
      :class="sidebarOpen ? 'translate-x-0' : '-translate-x-full'"
    >
      <div class="flex items-center gap-3 px-6 py-6">
        <span
          class="flex size-11 items-center justify-center rounded-2xl bg-brand-500 text-slate-950 shadow-lg shadow-brand-500/20"
        >
          <AppIcon name="robot" :size="26" :stroke-width="1.6" />
        </span>
        <div class="min-w-0">
          <p class="truncate text-base font-semibold tracking-wide text-white">
            RoboDocs Lab
          </p>
          <p class="truncate text-xs text-slate-400">本地知识问答工作台</p>
        </div>
        <button
          type="button"
          class="ml-auto rounded-lg p-1.5 text-slate-400 hover:bg-white/10 hover:text-white lg:hidden"
          aria-label="关闭导航"
          @click="closeSidebar"
        >
          <AppIcon name="close" :size="18" />
        </button>
      </div>

      <nav class="mt-2 flex-1 space-y-1 px-3" aria-label="主导航">
        <RouterLink
          v-for="item in navItems"
          :key="item.name"
          :to="{ name: item.name }"
          class="group flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition"
          :class="
            route.name === item.name
              ? 'bg-brand-500/15 text-brand-200 ring-1 ring-brand-400/20'
              : 'text-slate-400 hover:bg-white/5 hover:text-slate-100'
          "
        >
          <span
            class="flex size-9 items-center justify-center rounded-xl transition"
            :class="
              route.name === item.name
                ? 'bg-brand-500 text-slate-950'
                : 'bg-white/5 text-slate-400 group-hover:text-slate-200'
            "
          >
            <AppIcon :name="item.icon" :size="18" />
          </span>
          <span class="min-w-0">
            <span class="block">{{ item.label }}</span>
            <span class="block truncate text-[11px] font-normal text-slate-500">
              {{ item.hint }}
            </span>
          </span>
        </RouterLink>
      </nav>

      <div class="px-4 pb-5">
        <div class="rounded-2xl bg-white/5 p-4 ring-1 ring-white/10">
          <div class="flex items-center gap-2">
            <span class="relative flex size-2">
              <span
                class="absolute inline-flex size-full rounded-full opacity-60"
                :class="statusDot"
              />
              <span class="relative inline-flex size-2 rounded-full" :class="statusDot" />
            </span>
            <span class="text-xs font-medium text-slate-200">
              {{ healthStatus.text }}
            </span>
          </div>
          <p class="mt-2 text-[11px] leading-relaxed text-slate-400">
            {{ indexSummary }}
          </p>
          <button
            type="button"
            class="mt-3 inline-flex items-center gap-1.5 text-[11px] font-medium text-brand-300 hover:text-brand-200"
            :disabled="health.loading"
            @click="loadHealth"
          >
            <AppIcon
              name="refresh"
              :size="13"
              :class="{ 'animate-spin': health.loading }"
            />
            刷新服务状态
          </button>
        </div>
        <p class="mt-4 text-center text-[10px] leading-relaxed text-slate-600">
          本地优先 · 数据不离开设备
        </p>
      </div>
    </aside>

    <div class="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
      <header
        class="sticky top-0 z-20 shrink-0 border-b border-slate-200/80 bg-slate-100/80 backdrop-blur"
      >
        <div class="flex items-center gap-3 px-4 py-3 sm:px-6 lg:px-8">
          <button
            type="button"
            class="icon-btn lg:hidden"
            aria-label="打开导航"
            @click="sidebarOpen = true"
          >
            <AppIcon name="menu" :size="20" />
          </button>

          <div class="hidden min-w-0 sm:block">
            <p class="text-xs font-medium uppercase tracking-wider text-slate-400">
              {{ pageTitle }}
            </p>
          </div>

          <form
            class="ml-auto flex min-w-0 flex-1 justify-end sm:max-w-md"
            role="search"
            @submit.prevent="submitGlobalSearch"
          >
            <label class="relative w-full">
              <span
                class="pointer-events-none absolute inset-y-0 left-3 flex items-center text-slate-400"
              >
                <AppIcon name="search" :size="16" />
              </span>
              <input
                v-model="searchText"
                class="input py-2 pl-9"
                type="search"
                placeholder="搜索知识库文档…"
                aria-label="搜索知识库文档"
              />
            </label>
          </form>

          <a
            class="icon-btn hidden sm:inline-flex"
            href="/api/docs"
            target="_blank"
            rel="noopener noreferrer"
            title="FastAPI 接口文档"
          >
            <AppIcon name="external" :size="18" />
          </a>

          <div
            class="hidden items-center gap-2 rounded-xl bg-white px-3 py-1.5 text-xs text-slate-600 ring-1 ring-slate-200 md:flex"
            title="本地模式，无登录"
          >
            <span class="flex size-6 items-center justify-center rounded-full bg-slate-900 text-white">
              <AppIcon name="robot" :size="14" />
            </span>
            本地模式
          </div>
        </div>
      </header>

      <main
        class="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6 lg:px-8 lg:py-7"
        :class="{ 'xl:overflow-hidden': route.meta.fixedLayout }"
      >
        <RouterView />
      </main>
    </div>

    <ToastStack />
  </div>
</template>
