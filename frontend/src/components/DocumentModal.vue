<script setup>
import { onMounted, onUnmounted, ref, watch } from "vue";
import { api, getJson } from "../lib/api";
import { formatBytes, statusClass, statusLabel } from "../lib/format";
import { useToast } from "../composables/useToast";
import AppIcon from "./AppIcon.vue";

const props = defineProps({
  source: { type: String, required: true },
});

const emit = defineEmits(["close", "changed", "reindex"]);
const { toast } = useToast();

const loading = ref(true);
const busy = ref(false);
const error = ref("");
const doc = ref(null);
const editing = ref(false);
const content = ref("");
const editor = ref(null);

function syncEditorFocus() {
  if (!editing.value) return;
  requestAnimationFrame(() => editor.value?.focus());
}

async function load() {
  loading.value = true;
  error.value = "";
  editing.value = false;
  try {
    doc.value = await getJson(
      `/api/document?source=${encodeURIComponent(props.source)}`
    );
    content.value = doc.value.content || "";
  } catch (exc) {
    error.value = exc.message || "读取文档失败";
  } finally {
    loading.value = false;
  }
}

function startEdit() {
  content.value = doc.value?.content || "";
  editing.value = true;
  syncEditorFocus();
}

function cancelEdit() {
  editing.value = false;
  content.value = doc.value?.content || "";
  error.value = "";
}

function applyReindex(reindex) {
  emit("changed", reindex);
  if (reindex && reindex.state === "running") {
    emit("reindex", reindex);
  }
}

async function save() {
  if (busy.value) return;
  if (!content.value.trim()) {
    error.value = "文档内容不能为空。";
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const payload = await api("/api/document", {
      method: "PUT",
      body: { source: props.source, content: content.value },
    });
    doc.value = payload;
    editing.value = false;
    toast("文档已保存，已保留编辑前版本", "success");
    applyReindex(payload.reindex);
  } catch (exc) {
    error.value = exc.message || "保存文档失败";
  } finally {
    busy.value = false;
  }
}

async function remove() {
  if (busy.value) return;
  const title = doc.value?.title || props.source;
  if (!window.confirm(`确定删除「${title}」吗？文件会移入 storage/trash。`)) {
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const payload = await api(
      `/api/document?source=${encodeURIComponent(props.source)}`,
      { method: "DELETE" }
    );
    toast("文档已移入回收目录", "success");
    emit("changed", payload.reindex);
    if (payload.reindex && payload.reindex.state === "running") {
      emit("reindex", payload.reindex);
    }
    emit("close");
  } catch (exc) {
    error.value = exc.message || "删除文档失败";
  } finally {
    busy.value = false;
  }
}

function close() {
  if (busy.value) return;
  emit("close");
}

function onKeydown(event) {
  if (event.key === "Escape") close();
}

watch(() => props.source, load);

onMounted(() => {
  document.body.style.overflow = "hidden";
  window.addEventListener("keydown", onKeydown);
  load();
});

onUnmounted(() => {
  document.body.style.overflow = "";
  window.removeEventListener("keydown", onKeydown);
});
</script>

<template>
  <div class="fixed inset-0 z-50 flex items-end justify-center p-0 sm:items-center sm:p-6">
    <div class="absolute inset-0 bg-slate-950/50 backdrop-blur-sm" @click="close" />

    <section
      class="relative flex max-h-[92vh] w-full max-w-4xl flex-col overflow-hidden rounded-t-3xl bg-white shadow-2xl sm:rounded-3xl"
      role="dialog"
      aria-modal="true"
      aria-labelledby="document-title"
    >
      <header class="flex items-start gap-3 border-b border-slate-100 px-5 py-4 sm:px-6">
        <span class="mt-0.5 flex size-10 items-center justify-center rounded-xl bg-brand-50 text-brand-700">
          <AppIcon name="doc" :size="20" />
        </span>
        <div class="min-w-0 flex-1">
          <h2 id="document-title" class="truncate text-base font-semibold text-slate-900">
            {{ doc?.title || (loading ? "正在加载…" : "文档") }}
          </h2>
          <p class="truncate font-mono text-[11px] text-slate-400">{{ source }}</p>
        </div>
        <div class="flex items-center gap-2">
          <template v-if="!editing">
            <button type="button" class="btn btn-sm" :disabled="busy || loading" @click="startEdit">
              <AppIcon name="edit" :size="14" />编辑
            </button>
            <button
              type="button"
              class="btn btn-danger btn-sm"
              :disabled="busy || loading"
              @click="remove"
            >
              <AppIcon name="trash" :size="14" />删除
            </button>
          </template>
          <template v-else>
            <button type="button" class="btn btn-sm" :disabled="busy" @click="cancelEdit">
              取消
            </button>
            <button type="button" class="btn btn-primary btn-sm" :disabled="busy" @click="save">
              <AppIcon :name="busy ? 'loader' : 'check'" :size="14" :class="{ 'animate-spin': busy }" />
              保存
            </button>
          </template>
          <button type="button" class="icon-btn" aria-label="关闭" @click="close">
            <AppIcon name="close" :size="18" />
          </button>
        </div>
      </header>

      <div class="flex-1 overflow-y-auto px-5 py-4 sm:px-6">
        <div v-if="loading" class="flex items-center justify-center gap-2 py-20 text-sm text-slate-500">
          <AppIcon name="loader" :size="18" class="animate-spin" />正在读取文档内容…
        </div>

        <p
          v-else-if="error && !doc"
          class="rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700"
        >
          {{ error }}
        </p>

        <template v-else-if="doc">
          <div class="mb-4 flex flex-wrap items-center gap-2 text-xs text-slate-500">
            <span class="badge" :class="statusClass(doc.status)">{{ statusLabel(doc.status) }}</span>
            <span v-if="doc.category" class="badge badge-unmarked">{{ doc.category }}</span>
            <span v-for="tag in doc.tags || []" :key="tag" class="badge badge-draft">#{{ tag }}</span>
            <span class="ml-auto">{{ doc.lines }} 行 · {{ formatBytes(doc.size) }}</span>
          </div>

          <p v-if="error" class="mb-3 rounded-xl bg-red-50 px-3 py-2 text-sm text-red-700">
            {{ error }}
          </p>

          <div
            v-if="doc.backup"
            class="mb-3 flex items-start gap-2 rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-800"
          >
            <AppIcon name="clock" :size="15" class="mt-0.5 shrink-0" />
            <span>备份已保存：<code class="font-mono">{{ doc.backup }}</code></span>
          </div>

          <textarea
            v-if="editing"
            ref="editor"
            v-model="content"
            class="h-[55vh] w-full resize-none rounded-2xl bg-slate-950 p-4 font-mono text-[13px] leading-relaxed text-slate-100 outline-none ring-1 ring-slate-800 focus:ring-2 focus:ring-brand-500"
            spellcheck="false"
            aria-label="编辑文档内容"
          />
          <pre
            v-else
            class="whitespace-pre-wrap break-words rounded-2xl bg-slate-50 p-4 font-mono text-[13px] leading-relaxed text-slate-700 ring-1 ring-slate-100"
          >{{ doc.content }}</pre>
        </template>
      </div>
    </section>
  </div>
</template>
