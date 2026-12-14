<script setup>
import { computed, onMounted, onUnmounted, ref } from "vue";
import { api, getJson, postJson } from "../lib/api";
import { formatBytes } from "../lib/format";
import { useToast } from "../composables/useToast";
import AppIcon from "./AppIcon.vue";

const emit = defineEmits(["close", "imported", "reindex", "open-document"]);
const { toast } = useToast();

const caps = ref(null);
const capsError = ref("");
const files = ref([]);
const status = ref("unmarked");
const tags = ref("");
const category = ref("");
const ocrMode = ref("auto");
const ocrPages = ref("");
const autoReindex = ref(true);
const classifyHint = ref("");
const classifyBusy = ref(false);
const busy = ref(false);
const result = ref(null);
const progressText = ref("");
const progressPercent = ref(null);
const dragOver = ref(false);
const input = ref(null);
const rebuilding = ref(false);
const tasks = ref([]);
const pendingDuplicates = ref([]);
const pendingFailed = ref([]);

const CHUNK_THRESHOLD = 8 * 1024 * 1024;

let counter = 0;
let previewTimer = null;
let previewToken = 0;
let taskTimer = null;
let activeBatch = "";

function newBatchId() {
  return `batch_${Date.now().toString(36)}${Math.random()
    .toString(36)
    .slice(2, 10)}`;
}

function importOptions() {
  return {
    status: status.value,
    tags: tags.value,
    category: category.value,
    ocr_mode: ocrMode.value,
    ocr_pages: ocrPages.value,
    auto_reindex: autoReindex.value,
  };
}

const statusLabels = {
  unmarked: "未标记",
  draft: "草稿",
  verified: "已验证",
};
const ocrLabels = {
  off: "关闭 OCR",
  auto: "自动（无文字层才 OCR）",
  ocr: "强制 OCR",
  compare: "双引擎对比",
};
const fileStateLabels = {
  pending: "待解析",
  parsing: "解析中",
  ready: "可导入",
  error: "解析失败",
};
const fileStateClasses = {
  pending: "badge-unmarked",
  parsing: "badge-unmarked",
  ready: "badge-verified",
  error: "badge-deprecated",
};
const stageLabels = {
  uploaded: "排队中",
  validating: "校验文件",
  parsing: "解析 PDF",
  ocr: "OCR 识别",
  chunking: "文本切片",
  committing: "写入知识库",
  indexing: "更新索引",
  completed: "已完成",
  failed: "失败",
};
const taskStatusClasses = {
  queued: "badge-unmarked",
  running: "badge-draft",
  completed: "badge-verified",
  failed: "badge-deprecated",
  cancelled: "badge-deprecated",
};

const accept = computed(() =>
  (caps.value?.supported_extensions || [".md", ".txt", ".pdf", ".docx"]).join(",")
);

const readyCount = computed(
  () => files.value.filter((item) => item.status === "ready").length
);
const parsing = computed(() =>
  files.value.some((item) => item.status === "parsing")
);
const canSubmit = computed(
  () => !busy.value && !parsing.value && readyCount.value > 0
);

function addFiles(fileList) {
  if (caps.value && caps.value.enabled === false) {
    toast("文档导入功能已禁用", "warn");
    return;
  }
  const maxBytes = caps.value?.limits?.max_file_bytes ?? 20 * 1024 * 1024;
  const maxPdfBytes = caps.value?.limits?.max_pdf_bytes ?? maxBytes;
  const maxFiles = caps.value?.limits?.max_files_per_batch ?? 10;

  for (const file of Array.from(fileList || [])) {
    const extension = file.name.includes(".")
      ? `.${file.name.split(".").pop().toLowerCase()}`
      : "";
    if (!accept.value.split(",").includes(extension)) {
      toast(`不支持 ${file.name} 的格式${extension ? `（${extension}）` : ""}`, "warn");
      continue;
    }
    const perFileLimit = extension === ".pdf" ? maxPdfBytes : maxBytes;
    if (file.size > perFileLimit) {
      toast(`${file.name} 超过单文件 ${formatBytes(perFileLimit)} 限制`, "warn");
      continue;
    }
    if (files.value.length >= maxFiles) {
      toast(`单批最多导入 ${maxFiles} 个文件`, "warn");
      break;
    }
    if (
      files.value.some(
        (item) =>
          item.file.name === file.name &&
          item.file.size === file.size &&
          item.file.lastModified === file.lastModified
      )
    ) {
      continue;
    }
    files.value.push({
      id: (counter += 1),
      file,
      relativePath: file.webkitRelativePath || "",
      status: "pending",
      title: "",
      chars: 0,
      preview: "",
      warnings: [],
      error: "",
      ocrPending: false,
    });
  }

  if (files.value.length) {
    schedulePreview();
  }
}

function onPick(event) {
  addFiles(event.target.files);
  event.target.value = "";
}

function onDrop(event) {
  dragOver.value = false;
  addFiles(event.dataTransfer?.files);
}

function removeFile(id) {
  if (busy.value) return;
  previewToken += 1;
  files.value = files.value.filter((item) => item.id !== id);
  if (files.value.length) schedulePreview();
}

function schedulePreview() {
  window.clearTimeout(previewTimer);
  previewTimer = window.setTimeout(previewFiles, 300);
}

function buildForm({ async = false, entries = files.value, batchId = "" } = {}) {
  const form = new FormData();
  for (const entry of entries) {
    form.append("files", entry.file, entry.file.name);
  }
  form.append("status", status.value);
  form.append("tags", tags.value);
  form.append("category", category.value);
  form.append("ocr_mode", ocrMode.value);
  form.append("ocr_pages", ocrPages.value);
  form.append("auto_reindex", autoReindex.value ? "true" : "false");
  if (async) {
    form.append("sync", "false");
  }
  if (batchId) {
    form.append("batch_id", batchId);
  }
  return form;
}

async function previewFiles() {
  if (!files.value.length || busy.value) return;
  const token = (previewToken += 1);
  files.value.forEach((entry) => {
    entry.status = "parsing";
    entry.error = "";
  });

  try {
    const payload = await api("/api/import/preview", {
      method: "POST",
      body: buildForm(),
    });
    if (token !== previewToken) return;
    const ready = new Map((payload.files || []).map((item) => [item.index, item]));
    const failed = new Map(
      (payload.failed || []).map((item) => [item.index, item])
    );
    files.value.forEach((entry, position) => {
      const item = ready.get(position);
      const failure = failed.get(position);
      if (item) {
        entry.status = "ready";
        entry.title = item.title || entry.file.name;
        entry.chars = item.chars || 0;
        entry.preview = item.preview || "";
        entry.warnings = item.warnings || [];
        entry.ocrPending = Boolean(item.ocr_pending);
        entry.error = "";
      } else {
        entry.status = "error";
        entry.error = failure?.error || "解析失败，请检查文件内容。";
        entry.warnings = [];
      }
    });
  } catch (exc) {
    if (token !== previewToken) return;
    files.value.forEach((entry) => {
      entry.status = "error";
      entry.error = exc.message || "预览失败";
    });
  }
}

async function suggestCategory() {
  const entry = files.value.find((item) => item.status === "ready");
  if (!entry) {
    toast("请先选择一个解析成功的文件", "warn");
    return;
  }
  if (classifyBusy.value) return;
  if (caps.value?.classification?.enabled === false) {
    toast("自动分类已禁用", "warn");
    return;
  }

  classifyBusy.value = true;
  classifyHint.value = "正在调用分类模型…";
  try {
    const payload = await api("/api/classify", {
      method: "POST",
      body: {
        title: entry.title || entry.file.name,
        excerpt: entry.preview || "",
      },
    });
    category.value = payload.category || "";
    const confidence = Number(payload.confidence || 0);
    classifyHint.value = `建议：${payload.label}（${payload.category}，置信度 ${confidence.toFixed(
      2
    )}）。请确认或直接修改分类。`;
  } catch (exc) {
    classifyHint.value = `分类失败：${exc.message}`;
  } finally {
    classifyBusy.value = false;
  }
}

function stopTaskPolling() {
  window.clearTimeout(taskTimer);
  taskTimer = null;
}

function scheduleTaskPoll(delay = 800) {
  stopTaskPolling();
  taskTimer = window.setTimeout(pollTasks, delay);
}

function taskFailure(task) {
  return {
    original: task.filename || task.task_id,
    task_id: task.task_id,
    error: task.error_message || "导入失败，请查看任务详情。",
    code: "ingest_failed",
  };
}

async function finishBatch(summary) {
  stopTaskPolling();
  tasks.value = summary.tasks || tasks.value;
  const completed = tasks.value
    .filter((task) => task.status === "completed" && task.result)
    .map((task) => task.result);
  const imported = completed.filter((item) => !item.duplicate);
  const duplicates = [
    ...pendingDuplicates.value,
    ...completed.filter((item) => item.duplicate),
  ];
  const failed = [
    ...pendingFailed.value,
    ...tasks.value.filter((task) => task.status === "failed").map(taskFailure),
  ];
  let reindex = null;
  try {
    reindex = await getJson("/api/index/status");
  } catch {
    reindex = null;
  }
  if (autoReindex.value && imported.length && reindex?.state !== "running") {
    // Worker 在队列清空后才触发重建，给状态切换留一点时间。
    await new Promise((resolve) => window.setTimeout(resolve, 500));
    try {
      reindex = await getJson("/api/index/status");
    } catch {
      // 保持上一次状态
    }
  }
  if (autoReindex.value && imported.length && reindex?.state === "idle") {
    reindex = {
      ...(reindex || {}),
      state: "running",
      message: "导入完成，正在等待索引重建…",
    };
  }
  result.value = {
    imported,
    duplicates,
    failed,
    reindex,
  };
  progressText.value = "";
  progressPercent.value = 100;
  busy.value = false;
  emit("imported", result.value);
  if (reindex?.state === "running") {
    emit("reindex", reindex);
  }
}

async function pollTasks() {
  if (!activeBatch) return;
  try {
    const summary = await getJson(
      `/api/ingestion/batches/${encodeURIComponent(activeBatch)}`
    );
    tasks.value = summary.tasks || [];
    progressPercent.value = Number(summary.progress || 0);
    const pending = tasks.value.filter(
      (task) => task.status === "queued" || task.status === "running"
    );
    progressText.value = pending.length
      ? `正在处理 ${tasks.value.length - pending.length}/${tasks.value.length} 个文件…`
      : "正在写入知识库并更新索引…";
    if (!pending.length) {
      await finishBatch(summary);
      return;
    }
  } catch (exc) {
    progressText.value = `查询导入进度失败：${exc.message}`;
  }
  scheduleTaskPoll(1000);
}

async function uploadInChunks(entry) {
  const started = await postJson("/api/uploads/init", {
    filename: entry.file.name,
    size: entry.file.size,
    relative_path: entry.relativePath || "",
  });
  const chunkSize = Number(started.chunk_size || 8 * 1024 * 1024);
  const totalChunks = Number(started.total_chunks || 1);
  const uploadId = started.upload_id;

  try {
    for (let index = 0; index < totalChunks; index += 1) {
      const start = index * chunkSize;
      const end = Math.min(start + chunkSize, entry.file.size);
      const blob = entry.file.slice(start, end);
      await api(`/api/uploads/${uploadId}/parts/${index}`, {
        method: "PUT",
        headers: { "Content-Type": "application/octet-stream" },
        body: blob,
      });
      progressPercent.value = Math.round(((index + 1) / totalChunks) * 100);
      progressText.value = `正在分片上传 ${entry.file.name}：${index + 1}/${totalChunks}`;
    }
    await postJson(`/api/uploads/${uploadId}/complete`, {});
  } catch (exc) {
    await api(`/api/uploads/${uploadId}`, { method: "DELETE" }).catch(() => {});
    throw exc;
  }
  return uploadId;
}

async function submitChunked(entry, batchId) {
  const uploadId = await uploadInChunks(entry);
  return postJson("/api/import/from-upload", {
    upload_id: uploadId,
    batch_id: batchId,
    ...importOptions(),
  });
}

function absorb(payload) {
  pendingDuplicates.value.push(...(payload.duplicates || []));
  pendingFailed.value.push(...(payload.failed || []));
  tasks.value.push(...(payload.tasks || []));
}

async function submit() {
  if (!canSubmit.value) return;
  busy.value = true;
  result.value = null;
  tasks.value = [];
  pendingDuplicates.value = [];
  pendingFailed.value = [];
  activeBatch = "";
  progressPercent.value = null;
  progressText.value = "正在上传文件…";

  const batchId = newBatchId();
  activeBatch = batchId;
  const large = files.value.filter((entry) => entry.file.size > CHUNK_THRESHOLD);
  const small = files.value.filter((entry) => entry.file.size <= CHUNK_THRESHOLD);

  try {
    for (const entry of large) {
      try {
        const payload = await submitChunked(entry, batchId);
        absorb(payload);
      } catch (exc) {
        pendingFailed.value.push({
          original: entry.file.name,
          error: exc.message || "分片上传失败",
          code: "upload_failed",
        });
      }
    }

    if (small.length) {
      const payload = await api("/api/import", {
        method: "POST",
        body: buildForm({ async: true, entries: small, batchId }),
      });
      absorb(payload);
    }

    if (!tasks.value.length) {
      result.value = {
        imported: [],
        duplicates: pendingDuplicates.value,
        failed: pendingFailed.value,
        reindex: null,
      };
      progressText.value = "";
      busy.value = false;
      emit("imported", result.value);
      return;
    }

    progressText.value = `已登记 ${tasks.value.length} 个导入任务，等待处理…`;
    progressPercent.value = null;
    scheduleTaskPoll(400);
  } catch (exc) {
    result.value = {
      imported: [],
      duplicates: pendingDuplicates.value,
      failed: [
        ...pendingFailed.value,
        { original: "导入请求", error: exc.message },
      ],
      reindex: null,
    };
    progressText.value = "";
    busy.value = false;
  }
}

function openDocument(source) {
  emit("open-document", source);
}

async function rebuildNow() {
  if (rebuilding.value) return;
  rebuilding.value = true;
  try {
    const payload = await postJson("/api/index/rebuild", {});
    emit("reindex", payload);
    toast("已开始重建索引", "info");
  } catch (exc) {
    if (exc.status === 409) {
      toast("已有索引重建任务正在进行", "warn");
    } else {
      toast(exc.message || "重建索引失败", "error");
    }
  } finally {
    rebuilding.value = false;
  }
}

function close() {
  if (busy.value && !tasks.value.length) {
    toast("文件仍在上传，请等待上传完成", "warn");
    return;
  }
  if (busy.value && tasks.value.length) {
    toast("导入任务已转入后台处理，可稍后刷新知识库", "info");
  }
  stopTaskPolling();
  emit("close");
}

function onKeydown(event) {
  if (event.key === "Escape") close();
}

onMounted(async () => {
  document.body.style.overflow = "hidden";
  window.addEventListener("keydown", onKeydown);
  try {
    caps.value = await getJson("/api/import/formats");
    status.value = caps.value.default_status || "unmarked";
    ocrMode.value = caps.value.ocr?.default_mode || "auto";
    if (caps.value.ocr?.enabled === false) {
      ocrMode.value = "off";
    }
    autoReindex.value = caps.value.auto_reindex !== false;
  } catch (exc) {
    capsError.value = exc.message;
  }
});

onUnmounted(() => {
  document.body.style.overflow = "";
  window.removeEventListener("keydown", onKeydown);
  window.clearTimeout(previewTimer);
  stopTaskPolling();
});
</script>

<template>
  <div class="fixed inset-0 z-50 flex items-end justify-center p-0 sm:items-center sm:p-6">
    <div class="absolute inset-0 bg-slate-950/50 backdrop-blur-sm" @click="close" />

    <section
      class="relative flex max-h-[92vh] w-full max-w-3xl flex-col overflow-hidden rounded-t-3xl bg-white shadow-2xl sm:rounded-3xl"
      role="dialog"
      aria-modal="true"
      aria-labelledby="import-title"
    >
      <header class="flex items-start gap-3 border-b border-slate-100 px-5 py-4 sm:px-6">
        <span class="mt-0.5 flex size-10 items-center justify-center rounded-xl bg-brand-50 text-brand-700">
          <AppIcon name="upload" :size="20" />
        </span>
        <div class="min-w-0 flex-1">
          <h2 id="import-title" class="text-base font-semibold text-slate-900">
            导入知识库文档
          </h2>
          <p class="mt-0.5 text-xs text-slate-500">
            {{
              caps?.enabled === false
                ? "导入功能已禁用，请检查 [import] enabled 配置"
                : "选择文件后自动提取文字预览；OCR 与分类在确认后执行"
            }}
          </p>
        </div>
        <button type="button" class="icon-btn" aria-label="关闭" @click="close">
          <AppIcon name="close" :size="18" />
        </button>
      </header>

      <div class="flex-1 overflow-y-auto px-5 py-4 sm:px-6">
        <p v-if="capsError" class="rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700">
          无法读取导入配置：{{ capsError }}
        </p>

        <template v-if="result">
          <div class="mb-4 flex flex-wrap items-center gap-2 text-sm">
            <span class="badge badge-verified">成功 {{ result.imported.length }}</span>
            <span class="badge badge-draft">重复 {{ result.duplicates.length }}</span>
            <span class="badge badge-deprecated">失败 {{ result.failed.length }}</span>
          </div>

          <div class="space-y-2">
            <div
              v-for="item in result.imported"
              :key="`ok-${item.source}`"
              class="flex items-start gap-3 rounded-xl bg-brand-50/70 px-4 py-3 ring-1 ring-brand-100"
            >
              <span class="badge badge-verified shrink-0">已导入</span>
              <div class="min-w-0 flex-1">
                <p class="truncate text-sm font-medium text-slate-800">
                  {{ item.title || item.source }}
                </p>
                <p class="truncate font-mono text-[11px] text-slate-500">{{ item.source }}</p>
                <p v-if="item.warnings?.length" class="mt-1 text-xs text-amber-700">
                  {{ item.warnings.join("；") }}
                </p>
                <details
                  v-if="item.ocr?.comparisons?.length"
                  class="mt-2 rounded-lg bg-white/70 px-3 py-2 ring-1 ring-brand-100"
                >
                  <summary class="cursor-pointer text-xs text-slate-600">
                    双 OCR 对比 · {{ item.ocr.comparisons.length }} 页
                    <span v-if="item.ocr.differences">
                      · {{ item.ocr.differences }} 页存在差异
                    </span>
                  </summary>
                  <p class="mt-1.5 text-[10px] leading-relaxed text-slate-500">
                    输出不一致只表示需要人工核对，不代表任一引擎错误；以原始页面为准。
                  </p>
                  <div
                    v-for="page in item.ocr.comparisons"
                    :key="page.page_number"
                    class="mt-2 border-t border-slate-100 pt-2"
                  >
                    <div class="flex items-center gap-2 text-xs">
                      <strong class="text-slate-700">第 {{ page.page_number }} 页</strong>
                      <span
                        class="badge"
                        :class="page.identical === true ? 'badge-verified' : 'badge-draft'"
                      >
                        {{ page.identical === true ? "文本一致" : page.identical === false ? "存在差异" : "未完成对比" }}
                      </span>
                    </div>
                    <div class="mt-1.5 grid gap-2 sm:grid-cols-2">
                      <div>
                        <p class="text-[10px] text-slate-500">
                          {{ page.primary_model || "主引擎" }}
                          <span v-if="Number.isFinite(page.primary_elapsed_ms)">
                            · {{ (page.primary_elapsed_ms / 1000).toFixed(1) }}s
                          </span>
                        </p>
                        <pre class="mt-1 max-h-40 overflow-auto whitespace-pre-wrap rounded bg-slate-950 p-2 font-mono text-[10px] leading-relaxed text-slate-200">{{ page.primary_text || "（未返回文本）" }}</pre>
                      </div>
                      <div>
                        <p class="text-[10px] text-slate-500">
                          {{ page.secondary_model || "对比引擎" }}
                          <span v-if="Number.isFinite(page.secondary_elapsed_ms)">
                            · {{ (page.secondary_elapsed_ms / 1000).toFixed(1) }}s
                          </span>
                        </p>
                        <pre class="mt-1 max-h-40 overflow-auto whitespace-pre-wrap rounded bg-slate-950 p-2 font-mono text-[10px] leading-relaxed text-slate-200">{{ page.secondary_text || "（未返回文本）" }}</pre>
                      </div>
                    </div>
                    <p v-if="page.error" class="mt-1 text-xs text-amber-700">{{ page.error }}</p>
                  </div>
                </details>
              </div>
              <button type="button" class="btn btn-sm shrink-0" @click="openDocument(item.source)">
                查看
              </button>
            </div>

            <div
              v-for="item in result.duplicates"
              :key="`dup-${item.source}`"
              class="flex items-start gap-3 rounded-xl bg-amber-50/70 px-4 py-3 ring-1 ring-amber-100"
            >
              <span class="badge badge-draft shrink-0">已存在</span>
              <div class="min-w-0">
                <p class="truncate text-sm font-medium text-slate-800">
                  {{ item.title || item.source }}
                </p>
                <p class="truncate text-[11px] text-slate-500">
                  {{ item.source }}（内容相同，已跳过）
                </p>
              </div>
            </div>

            <div
              v-for="(item, index) in result.failed"
              :key="`fail-${index}`"
              class="flex items-start gap-3 rounded-xl bg-red-50/70 px-4 py-3 ring-1 ring-red-100"
            >
              <span class="badge badge-deprecated shrink-0">失败</span>
              <div class="min-w-0">
                <p class="truncate text-sm font-medium text-slate-800">
                  {{ item.original || "未知文件" }}
                </p>
                <p class="text-xs text-red-700">
                  {{ item.error }}<span v-if="item.code">（{{ item.code }}）</span>
                </p>
              </div>
            </div>
          </div>

          <p
            v-if="result.reindex?.state === 'running'"
            class="mt-4 flex items-center gap-2 rounded-xl bg-slate-50 px-4 py-3 text-sm text-slate-600"
          >
            <AppIcon name="loader" :size="16" class="animate-spin" />
            {{ result.reindex.message || "正在后台重建索引…" }}
          </p>
        </template>

        <template v-else>
          <div
            class="grid gap-3 sm:grid-cols-2"
            :class="{ 'pointer-events-none opacity-60': busy }"
          >
            <label class="block">
              <span class="mb-1 block text-xs font-medium text-slate-500">文档状态</span>
              <select v-model="status" class="input">
                <option v-for="item in caps?.statuses || ['unmarked', 'draft', 'verified']" :key="item" :value="item">
                  {{ statusLabels[item] || item }}
                </option>
              </select>
            </label>

            <label class="block">
              <span class="mb-1 block text-xs font-medium text-slate-500">分类</span>
              <div class="flex gap-2">
                <input v-model="category" class="input" maxlength="40" placeholder="例如 troubleshooting" />
                <button
                  type="button"
                  class="btn btn-sm shrink-0"
                  :disabled="classifyBusy || caps?.classification?.enabled === false"
                  @click="suggestCategory"
                >
                  <AppIcon :name="classifyBusy ? 'loader' : 'sparkles'" :size="14" :class="{ 'animate-spin': classifyBusy }" />
                  自动建议
                </button>
              </div>
            </label>

            <label class="block sm:col-span-2">
              <span class="mb-1 block text-xs font-medium text-slate-500">标签</span>
              <input v-model="tags" class="input" maxlength="200" placeholder="用逗号分隔，例如 rfid, 排查" />
            </label>

            <label class="block">
              <span class="mb-1 block text-xs font-medium text-slate-500">PDF OCR 模式</span>
              <select v-model="ocrMode" class="input" :disabled="caps?.ocr?.enabled === false">
                <option v-for="item in caps?.ocr?.modes || ['off', 'auto', 'ocr', 'compare']" :key="item" :value="item">
                  {{ ocrLabels[item] || item }}
                </option>
              </select>
            </label>

            <label class="block">
              <span class="mb-1 block text-xs font-medium text-slate-500">OCR 页码</span>
              <input v-model="ocrPages" class="input" maxlength="200" placeholder="留空=全部；例如 3,7-9" />
            </label>
          </div>

          <p class="mt-2 text-[11px] leading-relaxed text-slate-500">
            {{ caps?.ocr?.enabled === false
              ? "OCR 已禁用，只能导入带文字层的 PDF。"
              : `主引擎 ${caps?.ocr?.primary_model || "-"} · 对比引擎 ${caps?.ocr?.secondary_model || "-"} · 单次最多 OCR ${caps?.ocr?.max_pages ?? "-"} 页` }}
          </p>
          <p v-if="classifyHint" class="mt-2 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">
            {{ classifyHint }}
          </p>

          <div
            class="mt-4 flex cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed px-6 py-8 text-center transition"
            :class="dragOver ? 'border-brand-400 bg-brand-50' : 'border-slate-200 bg-slate-50/60 hover:border-brand-300'"
            role="button"
            tabindex="0"
            @click="input?.click()"
            @keydown.enter.prevent="input?.click()"
            @dragover.prevent="dragOver = true"
            @dragleave.prevent="dragOver = false"
            @drop.prevent="onDrop"
          >
            <span class="flex size-12 items-center justify-center rounded-2xl bg-white text-brand-600 shadow-sm ring-1 ring-slate-200">
              <AppIcon name="upload" :size="24" />
            </span>
            <p class="mt-3 text-sm font-medium text-slate-700">
              拖拽文件到这里，或
              <span class="text-brand-700 underline decoration-brand-300">选择文件</span>
            </p>
            <p class="mt-1 text-xs text-slate-500">
              支持 {{ (caps?.formats || []).filter((item) => item.available).map((item) => item.label).join("、") || "PDF、DOCX、文本" }}；
              PDF ≤ {{ formatBytes(caps?.limits?.max_pdf_bytes ?? caps?.limits?.max_file_bytes ?? 0) }}，
              其他文件 ≤ {{ formatBytes(caps?.limits?.max_file_bytes ?? 0) }}，单批最多 {{ caps?.limits?.max_files_per_batch ?? 10 }} 个
            </p>
            <input
              ref="input"
              class="hidden"
              type="file"
              multiple
              :accept="accept"
              @change="onPick"
            />
          </div>

          <div v-if="files.length" class="mt-4 space-y-2">
            <div
              v-for="entry in files"
              :key="entry.id"
              class="rounded-xl bg-white px-4 py-3 ring-1 ring-slate-200"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="min-w-0 flex-1 truncate text-sm font-medium text-slate-800">
                  {{ entry.file.name }}
                </span>
                <span class="text-[11px] text-slate-400">{{ formatBytes(entry.file.size) }}</span>
                <span class="badge" :class="fileStateClasses[entry.status]">
                  {{ fileStateLabels[entry.status] || entry.status }}
                </span>
                <span v-if="entry.ocrPending" class="badge badge-draft">待 OCR</span>
                <button
                  type="button"
                  class="text-xs font-medium text-slate-500 hover:text-red-600"
                  :disabled="busy"
                  @click="removeFile(entry.id)"
                >
                  移除
                </button>
              </div>
              <p v-if="entry.error" class="mt-1.5 text-xs text-red-700">{{ entry.error }}</p>
              <p v-if="entry.warnings.length" class="mt-1.5 text-xs text-amber-700">
                {{ entry.warnings.join("；") }}
              </p>
              <details v-if="entry.preview" class="mt-2">
                <summary class="cursor-pointer text-xs text-slate-500 hover:text-slate-700">
                  查看提取预览（{{ entry.chars }} 字符）
                </summary>
                <pre class="mt-2 max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-slate-950 p-3 font-mono text-[11px] leading-relaxed text-slate-200">{{ entry.preview }}</pre>
              </details>
            </div>
          </div>

          <label class="mt-3 flex items-center gap-2 text-xs text-slate-600">
            <input v-model="autoReindex" type="checkbox" class="size-4 rounded border-slate-300 text-brand-600 focus:ring-brand-500" />
            写入后自动重建索引
          </label>

          <div v-if="progressText" class="mt-3">
            <div class="h-1.5 overflow-hidden rounded-full bg-slate-100">
              <div
                class="h-full rounded-full bg-brand-500 transition-all"
                :class="{ indeterminate: progressPercent === null }"
                :style="progressPercent === null ? 'width:35%' : `width:${progressPercent}%`"
              />
            </div>
            <p class="mt-1.5 flex items-center gap-1.5 text-xs text-slate-500">
              <AppIcon name="loader" :size="13" class="animate-spin" />{{ progressText }}
            </p>
          </div>

          <div v-if="tasks.length" class="mt-3 space-y-2">
            <div
              v-for="task in tasks"
              :key="task.task_id"
              class="rounded-xl bg-white px-4 py-3 ring-1 ring-slate-200"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="min-w-0 flex-1 truncate text-sm font-medium text-slate-800">
                  {{ task.filename }}
                </span>
                <span class="badge" :class="taskStatusClasses[task.status] || 'badge-unmarked'">
                  {{ stageLabels[task.stage] || task.stage || task.status }}
                </span>
                <span class="text-[11px] tabular-nums text-slate-500">
                  {{ Math.round(task.progress || 0) }}%
                </span>
              </div>
              <div class="mt-2 h-1 overflow-hidden rounded-full bg-slate-100">
                <div
                  class="h-full rounded-full bg-brand-500 transition-all"
                  :style="`width:${Math.max(2, Number(task.progress || 0))}%`"
                />
              </div>
              <p v-if="task.details?.total_pages" class="mt-1 text-[11px] text-slate-500">
                已处理 {{ task.details.parsed_pages || 0 }}/{{ task.details.total_pages }} 页
                <span v-if="task.retry_count"> · 重试 {{ task.retry_count }} 次</span>
              </p>
              <p v-if="task.error_message" class="mt-1 text-xs text-red-700">
                {{ task.error_message }}
              </p>
            </div>
          </div>
        </template>
      </div>

      <footer class="flex items-center justify-between gap-3 border-t border-slate-100 px-5 py-3 sm:px-6">
        <span class="text-xs text-slate-500">
          <template v-if="result">
            成功 {{ result.imported.length }} 个 · 重复 {{ result.duplicates.length }} 个 · 失败 {{ result.failed.length }} 个
          </template>
          <template v-else-if="tasks.length">
            正在处理 {{ tasks.filter((task) => task.status === "completed").length }}/{{ tasks.length }} 个文件
          </template>
          <template v-else-if="files.length">
            {{ parsing ? `正在解析 ${files.length} 个文件…` : `${readyCount} 个文件可导入，共 ${files.length} 个` }}
          </template>
        </span>
        <div class="flex items-center gap-2">
          <button v-if="!result" type="button" class="btn" :disabled="busy" @click="close">
            取消
          </button>
          <template v-else>
            <button
              v-if="result.imported.length && result.reindex?.state !== 'running'"
              type="button"
              class="btn"
              :disabled="rebuilding"
              @click="rebuildNow"
            >
              <AppIcon name="refresh" :size="14" :class="{ 'animate-spin': rebuilding }" />
              重建索引
            </button>
            <button type="button" class="btn btn-primary" @click="close">完成</button>
          </template>
          <button
            v-if="!result"
            type="button"
            class="btn btn-primary"
            :disabled="!canSubmit"
            @click="submit"
          >
            <AppIcon :name="busy ? 'loader' : 'upload'" :size="15" :class="{ 'animate-spin': busy }" />
            {{ busy ? "正在导入…" : "开始导入" }}
          </button>
        </div>
      </footer>
    </section>
  </div>
</template>
