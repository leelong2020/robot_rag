<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import AppIcon from "../components/AppIcon.vue";
import DocumentModal from "../components/DocumentModal.vue";
import ImportModal from "../components/ImportModal.vue";
import { getJson, postJson } from "../lib/api";
import { formatTime, statusClass, statusLabel } from "../lib/format";
import { useHealth } from "../composables/useHealth";
import { useToast } from "../composables/useToast";

const route = useRoute();
const { toast } = useToast();
const { loadHealth } = useHealth();

const documents = ref([]);
const loading = ref(true);
const error = ref("");
const query = ref(route.query.q ? String(route.query.q) : "");
const statusFilter = ref("all");
const selectedSource = ref("");
const showImport = ref(false);
const indexTask = ref({ state: "idle", progress: {}, message: "" });

let pollTimer = null;
let pollToken = 0;

const statuses = [
  { value: "all", label: "全部" },
  { value: "verified", label: "已验证" },
  { value: "draft", label: "草稿" },
  { value: "unmarked", label: "未标记" },
];

const filtered = computed(() => {
  const keyword = query.value.trim().toLowerCase();
  return documents.value.filter((doc) => {
    if (statusFilter.value !== "all" && doc.status !== statusFilter.value) {
      return false;
    }
    if (!keyword) return true;
    const haystack = [
      doc.title,
      doc.source,
      doc.category,
      ...(doc.tags || []),
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(keyword);
  });
});

const counts = computed(() => {
  const result = { all: documents.value.length };
  for (const doc of documents.value) {
    result[doc.status] = (result[doc.status] || 0) + 1;
  }
  return result;
});

const running = computed(() => indexTask.value.state === "running");
const progressPercent = computed(() => {
  const progress = indexTask.value.progress || {};
  if (indexTask.value.state === "done") return 100;
  if (progress.stage === "embed" && progress.total) {
    return Math.min(99, Math.round((progress.done / progress.total) * 100));
  }
  return null;
});

async function loadDocuments() {
  loading.value = true;
  error.value = "";
  try {
    const payload = await getJson("/api/documents");
    documents.value = payload.documents || [];
  } catch (exc) {
    error.value = exc.message || "读取文档目录失败";
  } finally {
    loading.value = false;
  }
}

async function refreshStatus() {
  try {
    const payload = await getJson("/api/index/status");
    indexTask.value = payload;
    if (payload.state === "running") startPolling();
  } catch {
    // 状态接口失败不影响文档浏览。
  }
}

function stopPolling() {
  pollToken += 1;
  window.clearTimeout(pollTimer);
  pollTimer = null;
}

function startPolling() {
  stopPolling();
  const token = pollToken;
  const tick = async () => {
    if (token !== pollToken) return;
    try {
      const payload = await getJson("/api/index/status");
      if (token !== pollToken) return;
      indexTask.value = payload;
      if (payload.state === "running") {
        pollTimer = window.setTimeout(tick, 1000);
        return;
      }
      if (payload.state === "done") {
        toast("索引已更新", "success");
        await loadDocuments();
        loadHealth();
      } else if (payload.state === "error") {
        toast(payload.error || "重建索引失败", "error");
      }
    } catch {
      if (token === pollToken) {
        pollTimer = window.setTimeout(tick, 2000);
      }
    }
  };
  tick();
}

async function rebuild() {
  if (running.value) return;
  try {
    const payload = await postJson("/api/index/rebuild", {});
    indexTask.value = payload;
    startPolling();
    toast("已开始重建索引", "info");
  } catch (exc) {
    if (exc.status === 409) {
      toast("已有索引重建任务正在进行", "warn");
      startPolling();
    } else {
      toast(exc.message || "重建索引失败", "error");
    }
  }
}

function handleChanged(reindex) {
  loadDocuments();
  loadHealth();
  if (reindex && reindex.state === "running") {
    indexTask.value = reindex;
    startPolling();
  }
}

function handleReindex(snapshot) {
  if (!snapshot) return;
  indexTask.value = snapshot;
  if (snapshot.state === "running") startPolling();
}

function handleImported(payload) {
  loadDocuments();
  loadHealth();
  if (payload.reindex?.state === "running") {
    indexTask.value = payload.reindex;
    startPolling();
  } else if ((payload.imported || []).length) {
    toast(`已导入 ${payload.imported.length} 个文档`, "success");
  }
}

function openDocument(source) {
  selectedSource.value = source;
}

watch(
  () => route.query.q,
  (value) => {
    query.value = value ? String(value) : "";
    if (query.value) statusFilter.value = "all";
  }
);

onMounted(async () => {
  await Promise.all([loadDocuments(), loadHealth(), refreshStatus()]);
});

onUnmounted(stopPolling);
</script>

<template>
  <div class="mx-auto max-w-[1400px]">
    <div class="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div class="flex items-center gap-3">
        <span class="flex size-11 items-center justify-center rounded-2xl bg-white text-brand-600 shadow-sm ring-1 ring-slate-200">
          <AppIcon name="library" :size="22" />
        </span>
        <div>
          <h1 class="text-xl font-semibold tracking-tight text-slate-900">知识库管理</h1>
          <p class="text-sm text-slate-500">
            浏览、编辑或删除已索引文档，也可以导入 PDF、DOCX、TXT、Markdown 等资料
          </p>
        </div>
      </div>
      <div class="flex items-center gap-2">
        <button type="button" class="btn" :disabled="running" @click="rebuild">
          <AppIcon name="refresh" :size="15" :class="{ 'animate-spin': running }" />
          {{ running ? "重建中…" : "重建索引" }}
        </button>
        <button type="button" class="btn btn-primary" @click="showImport = true">
          <AppIcon name="upload" :size="15" />导入文档
        </button>
      </div>
    </div>

    <div class="card mb-4 p-3 sm:p-4">
      <div class="flex flex-col gap-3 lg:flex-row lg:items-center">
        <label class="relative min-w-0 flex-1">
          <span class="pointer-events-none absolute inset-y-0 left-3 flex items-center text-slate-400">
            <AppIcon name="search" :size="16" />
          </span>
          <input
            v-model="query"
            class="input pl-9"
            type="search"
            placeholder="按标题、路径、标签或分类筛选…"
          />
        </label>

        <div class="flex flex-wrap items-center gap-1.5">
          <button
            v-for="item in statuses"
            :key="item.value"
            type="button"
            class="rounded-lg px-2.5 py-1.5 text-xs font-medium transition"
            :class="
              statusFilter === item.value
                ? 'bg-slate-900 text-white'
                : 'bg-slate-50 text-slate-600 ring-1 ring-slate-200 hover:bg-slate-100'
            "
            @click="statusFilter = item.value"
          >
            {{ item.label }}
            <span class="ml-1 opacity-60">{{ counts[item.value] || 0 }}</span>
          </button>
        </div>

        <span class="shrink-0 text-xs text-slate-400">
          共 {{ filtered.length }} / {{ documents.length }} 篇
        </span>
      </div>

      <div v-if="running || indexTask.state === 'error' || indexTask.state === 'done'" class="mt-3">
        <div class="flex items-center gap-2 text-xs">
          <AppIcon
            :name="indexTask.state === 'error' ? 'circle-alert' : indexTask.state === 'done' ? 'check' : 'loader'"
            :size="14"
            :class="{ 'animate-spin': running }"
            :style="{
              color:
                indexTask.state === 'error'
                  ? '#dc2626'
                  : indexTask.state === 'done'
                    ? '#059669'
                    : '#059669',
            }"
          />
          <span
            class="min-w-0 flex-1 truncate"
            :class="indexTask.state === 'error' ? 'text-red-700' : 'text-slate-600'"
          >
            {{ indexTask.state === "error" ? indexTask.error : indexTask.message || "正在重建索引…" }}
          </span>
          <span v-if="progressPercent !== null" class="font-mono text-[11px] text-slate-400">
            {{ progressPercent }}%
          </span>
        </div>
        <div class="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-100">
          <div
            class="h-full rounded-full transition-all"
            :class="[
              indexTask.state === 'error' ? 'bg-red-400' : 'bg-brand-500',
              { indeterminate: progressPercent === null && running },
            ]"
            :style="
              progressPercent === null
                ? 'width:35%'
                : `width:${progressPercent}%`
            "
          />
        </div>
        <p v-if="indexTask.finished_at" class="mt-1 text-[10px] text-slate-400">
          完成时间：{{ formatTime(indexTask.finished_at) }}
        </p>
      </div>
    </div>

    <p v-if="error" class="mb-4 rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700">
      {{ error }}
    </p>

    <div v-if="loading" class="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
      <div v-for="index in 6" :key="index" class="card h-44 animate-pulse p-4">
        <div class="h-4 w-2/3 rounded bg-slate-100" />
        <div class="mt-3 h-3 w-1/2 rounded bg-slate-100" />
        <div class="mt-6 h-3 rounded bg-slate-100" />
        <div class="mt-2 h-3 w-5/6 rounded bg-slate-100" />
      </div>
    </div>

    <div
      v-else-if="!filtered.length"
      class="card flex flex-col items-center justify-center px-6 py-16 text-center"
    >
      <span class="flex size-14 items-center justify-center rounded-2xl bg-slate-50 text-slate-400">
        <AppIcon name="folder" :size="28" />
      </span>
      <h2 class="mt-3 text-base font-semibold text-slate-700">
        {{ documents.length ? "没有匹配的文档" : "知识库为空" }}
      </h2>
      <p class="mt-1 max-w-sm text-sm text-slate-500">
        {{ documents.length ? "试试更换关键词或状态筛选。" : "导入 PDF、DOCX 或 Markdown 文档后即可检索和问答。" }}
      </p>
      <button
        v-if="!documents.length"
        type="button"
        class="btn btn-primary mt-4"
        @click="showImport = true"
      >
        <AppIcon name="upload" :size="15" />导入文档
      </button>
    </div>

    <div v-else class="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
      <button
        v-for="doc in filtered"
        :key="doc.source"
        type="button"
        class="card group flex h-full flex-col p-4 text-left transition hover:-translate-y-0.5 hover:shadow-md hover:ring-brand-200"
        @click="openDocument(doc.source)"
      >
        <div class="flex items-start gap-2">
          <span class="mt-0.5 flex size-9 shrink-0 items-center justify-center rounded-xl bg-brand-50 text-brand-600">
            <AppIcon name="doc" :size="18" />
          </span>
          <div class="min-w-0 flex-1">
            <h2 class="truncate text-sm font-semibold text-slate-800 group-hover:text-brand-700">
              {{ doc.title }}
            </h2>
            <p class="mt-0.5 truncate font-mono text-[10px] text-slate-400">{{ doc.source }}</p>
          </div>
          <span class="badge shrink-0" :class="statusClass(doc.status)">
            {{ statusLabel(doc.status) }}
          </span>
        </div>

        <p class="mt-3 line-clamp-3 min-h-[3.4rem] text-xs leading-relaxed text-slate-500">
          {{ doc.excerpt || "（暂无摘要）" }}
        </p>

        <div class="mt-3 flex flex-wrap gap-1">
          <span v-for="tag in doc.tags || []" :key="tag" class="rounded-full bg-slate-50 px-2 py-0.5 text-[10px] text-slate-500 ring-1 ring-slate-100">
            #{{ tag }}
          </span>
        </div>

        <div class="mt-auto flex items-center gap-3 pt-3 text-[10px] text-slate-400">
          <span>{{ doc.lines }} 行</span>
          <span>{{ doc.chunks }} 个片段</span>
          <span v-if="doc.category" class="truncate">{{ doc.category }}</span>
          <span class="ml-auto text-brand-600 opacity-0 transition group-hover:opacity-100">
            <AppIcon name="arrow" :size="14" />
          </span>
        </div>
      </button>
    </div>

    <DocumentModal
      v-if="selectedSource"
      :source="selectedSource"
      @close="selectedSource = ''"
      @changed="handleChanged"
      @reindex="handleReindex"
    />

    <ImportModal
      v-if="showImport"
      @close="showImport = false"
      @imported="handleImported"
      @reindex="handleReindex"
      @open-document="
        (source) => {
          showImport = false;
          openDocument(source);
        }
      "
    />
  </div>
</template>
