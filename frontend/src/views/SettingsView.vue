<script setup>
import { computed, onMounted, ref } from "vue";
import AppIcon from "../components/AppIcon.vue";
import { getJson } from "../lib/api";
import { formatTime } from "../lib/format";

const config = ref(null);
const health = ref(null);
const caps = ref(null);
const loading = ref(true);
const error = ref("");

const storage = computed(
  () => config.value?.storage || health.value?.index?.storage || {}
);
const index = computed(() => health.value?.index || {});

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const [configPayload, healthPayload, capsPayload] = await Promise.all([
      getJson("/api/config"),
      getJson("/api/health"),
      getJson("/api/import/formats"),
    ]);
    config.value = configPayload;
    health.value = healthPayload;
    caps.value = capsPayload;
  } catch (exc) {
    error.value = exc.message || "读取配置失败";
  } finally {
    loading.value = false;
  }
}

const cards = computed(() => {
  if (!config.value || !health.value) return [];
  const cfg = config.value;
  const hlt = health.value;
  return [
    {
      title: "模型",
      icon: "robot",
      tone: "brand",
      rows: [
        ["Embedding 模型", cfg.embedding_model],
        ["对话模型", cfg.chat_model || "未配置（只能检索）"],
        ["Ollama 地址", hlt.models?.host || "—"],
        ["推理并发", String(cfg.scheduler?.max_active_inference_jobs ?? "—")],
        [
          "问答优先",
          cfg.scheduler?.pause_ingestion_during_chat ? "导入任务会为问答让路" : "不暂停导入",
        ],
      ],
    },
    {
      title: "索引",
      icon: "library",
      tone: "sky",
      rows: [
        ["状态", hlt.index?.ready ? "可用" : "不可用"],
        ["文件数", String(hlt.index?.files ?? "—")],
        ["片段数", String(hlt.index?.chunks ?? "—")],
        ["向量维度", String(hlt.index?.dimension ?? "—")],
        ["切块大小", `${hlt.index?.chunk_size ?? "—"} Token`],
        [
          "重叠比例",
          hlt.index?.chunk_overlap_ratio != null
            ? `${Math.round(hlt.index.chunk_overlap_ratio * 100)}%`
            : "—",
        ],
        ["创建时间", formatTime(hlt.index?.created_at)],
      ],
    },
    {
      title: "三层存储",
      icon: "database",
      tone: "violet",
      rows: [
        ["热层", `${storage.value.hot?.backend || "chroma"} · ${storage.value.hot?.mode || "embedded"}`],
        ["热层路径", storage.value.hot?.path || "—"],
        ["热层集合", hlt.vector?.collection || storage.value.hot?.collection || "—"],
        ["温层", storage.value.warm?.backend || "sqlite"],
        ["温层路径", storage.value.warm?.path || "—"],
        ["冷层", storage.value.cold?.backend || "filesystem"],
        ["冷层路径", storage.value.cold?.path || hlt.paths?.knowledge || "—"],
      ],
    },
    {
      title: "检索门槛",
      icon: "search",
      tone: "amber",
      rows: [
        ["MIN_SCORE", String(cfg.retrieval?.min_score ?? "—")],
        ["MIN_LEXICAL", String(cfg.retrieval?.min_lexical ?? "—")],
        ["SEMANTIC_ONLY_SCORE", String(cfg.retrieval?.semantic_only_score ?? "—")],
        ["候选池", String(cfg.retrieval?.candidate_pool ?? "—")],
        ["通用知识兜底", cfg.retrieval?.allow_general_fallback ? "已开启" : "已关闭"],
        ["最大片段数", String(cfg.limits?.max_top_k ?? "—")],
        ["问题长度上限", `${cfg.limits?.max_question_chars ?? "—"} 字符`],
      ],
    },
    {
      title: "导入与 OCR",
      icon: "upload",
      tone: "brand",
      rows: [
        ["导入功能", caps.value?.enabled ? "已启用" : "已禁用"],
        [
          "支持格式",
          (caps.value?.formats || [])
            .filter((item) => item.available)
            .map((item) => item.label)
            .join("、") || "—",
        ],
        [
          "单文件上限",
          `${Math.round((caps.value?.limits?.max_file_bytes ?? 0) / (1024 * 1024))} MB`,
        ],
        ["单批文件数", String(caps.value?.limits?.max_files_per_batch ?? "—")],
        ["OCR 主引擎", caps.value?.ocr?.primary_model || "—"],
        ["OCR 对比引擎", caps.value?.ocr?.secondary_model || "—"],
        ["页面渲染器", caps.value?.ocr?.renderer || "未检测到"],
      ],
    },
    {
      title: "路径与服务",
      icon: "server",
      tone: "slate",
      rows: [
        ["知识库目录", hlt.paths?.knowledge || "—"],
        ["索引目录", hlt.paths?.index || "—"],
        ["Web 监听", `${cfg.web?.host || "—"}:${cfg.web?.port ?? "—"}`],
        ["自动重建索引", caps.value?.auto_reindex ? "开启" : "关闭"],
        ["默认文档状态", caps.value?.default_status || "—"],
      ],
    },
  ];
});

const toneStyles = {
  brand: "bg-brand-50 text-brand-600",
  sky: "bg-sky-50 text-sky-600",
  violet: "bg-violet-50 text-violet-600",
  amber: "bg-amber-50 text-amber-600",
  slate: "bg-slate-100 text-slate-500",
};

onMounted(load);
</script>

<template>
  <div class="mx-auto max-w-[1400px]">
    <div class="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div class="flex items-center gap-3">
        <span class="flex size-11 items-center justify-center rounded-2xl bg-white text-brand-600 shadow-sm ring-1 ring-slate-200">
          <AppIcon name="settings" :size="22" />
        </span>
        <div>
          <h1 class="text-xl font-semibold tracking-tight text-slate-900">系统设置</h1>
          <p class="text-sm text-slate-500">当前生效的配置来自 config.toml，环境变量可以临时覆盖</p>
        </div>
      </div>
      <button type="button" class="btn" :disabled="loading" @click="load">
        <AppIcon name="refresh" :size="15" :class="{ 'animate-spin': loading }" />
        刷新配置
      </button>
    </div>

    <p v-if="error" class="mb-4 rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700">
      {{ error }}
    </p>

    <div v-if="loading && !config" class="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
      <div v-for="index in 6" :key="index" class="card h-56 animate-pulse p-5">
        <div class="h-4 w-1/3 rounded bg-slate-100" />
        <div class="mt-5 space-y-3">
          <div class="h-3 rounded bg-slate-100" />
          <div class="h-3 w-5/6 rounded bg-slate-100" />
          <div class="h-3 w-2/3 rounded bg-slate-100" />
        </div>
      </div>
    </div>

    <div v-else class="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
      <section v-for="card in cards" :key="card.title" class="card p-5">
        <div class="mb-4 flex items-center gap-2">
          <span class="flex size-8 items-center justify-center rounded-xl" :class="toneStyles[card.tone]">
            <AppIcon :name="card.icon" :size="17" />
          </span>
          <h2 class="text-sm font-semibold text-slate-800">{{ card.title }}</h2>
        </div>
        <dl class="space-y-2.5">
          <div v-for="[label, value] in card.rows" :key="label" class="flex items-start gap-3 text-xs">
            <dt class="w-28 shrink-0 text-slate-500">{{ label }}</dt>
            <dd class="min-w-0 flex-1 break-words text-right font-mono text-[11px] leading-relaxed text-slate-700">
              {{ value }}
            </dd>
          </div>
        </dl>
      </section>
    </div>

    <div v-if="!loading && health && !health.index?.ready" class="mt-4 flex items-start gap-3 rounded-2xl bg-amber-50 px-4 py-3 text-sm text-amber-800 ring-1 ring-amber-100">
      <AppIcon name="warning" :size="18" class="mt-0.5 shrink-0" />
      <div>
        <p class="font-medium">索引不可用</p>
        <p class="mt-0.5 text-xs">{{ health.index?.error || "请先建立索引。" }}</p>
        <code class="mt-1 inline-block rounded bg-white/60 px-2 py-1 font-mono text-[11px]">uv run python src/rag.py index</code>
      </div>
    </div>
  </div>
</template>
