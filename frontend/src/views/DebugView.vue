<script setup>
import { ref } from "vue";
import AppIcon from "../components/AppIcon.vue";
import DocumentModal from "../components/DocumentModal.vue";
import { api } from "../lib/api";
import {
  clampTopK,
  formatDuration,
  sourceLocation,
  statusClass,
  statusLabel,
} from "../lib/format";

const question = ref("");
const topK = ref(5);
const busy = ref(false);
const payload = ref(null);
const error = ref("");
const selectedSource = ref("");

const examples = [
  "RFID 没有数据，应该如何排查？",
  "服务未启动",
  "烧录工具识别不到设备",
  "系统日志位置",
];

function useExample(text) {
  question.value = text;
}

async function submit() {
  const text = question.value.trim();
  if (!text || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    payload.value = await api("/api/search", {
      method: "POST",
      body: { question: text, top_k: clampTopK(topK.value) },
    });
  } catch (exc) {
    error.value = exc.message || "检索失败";
    payload.value = null;
  } finally {
    busy.value = false;
  }
}

function scoreWidth(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "0%";
  return `${Math.max(0, Math.min(1, number)) * 100}%`;
}
</script>

<template>
  <div class="mx-auto max-w-[1100px]">
    <div class="mb-5 flex items-center gap-3">
      <span class="flex size-11 items-center justify-center rounded-2xl bg-white text-brand-600 shadow-sm ring-1 ring-slate-200">
        <AppIcon name="search" :size="22" />
      </span>
      <div>
        <h1 class="text-xl font-semibold tracking-tight text-slate-900">检索调试</h1>
        <p class="text-sm text-slate-500">只执行向量检索和相关性过滤，不调用对话模型</p>
      </div>
    </div>

    <form class="card p-4 sm:p-5" @submit.prevent="submit">
      <textarea
        v-model="question"
        rows="3"
        maxlength="2000"
        class="input resize-none leading-relaxed"
        placeholder="输入要检索的问题…"
      />
      <div class="mt-3 flex flex-wrap items-center gap-2">
        <label class="flex items-center gap-1.5 text-xs text-slate-500">
          片段数
          <input
            v-model.number="topK"
            class="w-16 rounded-lg border-0 bg-slate-50 px-2 py-1.5 text-center text-xs ring-1 ring-slate-200 outline-none focus:ring-brand-500"
            type="number"
            min="1"
            max="20"
          />
        </label>
        <div class="hidden flex-wrap gap-1.5 sm:flex">
          <button
            v-for="item in examples"
            :key="item"
            type="button"
            class="rounded-full bg-slate-50 px-2.5 py-1 text-[11px] text-slate-600 ring-1 ring-slate-200 hover:bg-brand-50 hover:text-brand-700"
            @click="useExample(item)"
          >
            {{ item }}
          </button>
        </div>
        <button type="submit" class="btn btn-primary ml-auto" :disabled="busy || !question.trim()">
          <AppIcon :name="busy ? 'loader' : 'search'" :size="15" :class="{ 'animate-spin': busy }" />
          {{ busy ? "检索中…" : "开始检索" }}
        </button>
      </div>
    </form>

    <p v-if="error" class="mt-4 rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700">
      {{ error }}
    </p>

    <div v-if="payload" class="mt-4 space-y-4">
      <div class="card flex flex-wrap items-center gap-4 px-4 py-3 text-xs text-slate-500">
        <span class="badge" :class="payload.no_result ? 'badge-draft' : 'badge-verified'">
          {{ payload.no_result ? "无命中" : `命中 ${payload.sources.length} 个片段` }}
        </span>
        <span>总耗时 {{ formatDuration(payload.timings?.total_ms) }}</span>
        <span class="hidden sm:inline">向量 {{ formatDuration(payload.timings?.vector_ms) }}</span>
        <span class="hidden sm:inline">重排 {{ formatDuration(payload.timings?.rerank_ms) }}</span>
      </div>

      <div v-if="payload.no_result" class="card px-5 py-8 text-center">
        <span class="mx-auto flex size-12 items-center justify-center rounded-2xl bg-amber-50 text-amber-600">
          <AppIcon name="search" :size="24" />
        </span>
        <h2 class="mt-3 text-base font-semibold text-slate-700">没有检索到相关片段</h2>
        <ul class="mx-auto mt-2 max-w-md space-y-1 text-sm text-slate-500">
          <li v-for="item in payload.guidance || []" :key="item">· {{ item }}</li>
        </ul>
      </div>

      <div v-else class="space-y-3">
        <article
          v-for="(item, index) in payload.sources"
          :key="`${item.source}-${index}`"
          class="card p-4"
        >
          <div class="flex flex-wrap items-start gap-2">
            <span class="rounded-lg bg-brand-50 px-2 py-1 font-mono text-[11px] font-semibold text-brand-700 ring-1 ring-brand-100">
              S{{ index + 1 }}
            </span>
            <div class="min-w-0 flex-1">
              <h2 class="truncate text-sm font-semibold text-slate-800">
                {{ item.title || item.source }}
              </h2>
              <p class="mt-0.5 truncate font-mono text-[10px] text-slate-400">
                {{ item.source }}
              </p>
            </div>
            <span class="badge" :class="statusClass(item.status)">{{ statusLabel(item.status) }}</span>
            <button type="button" class="btn btn-sm" @click="selectedSource = item.source">
              <AppIcon name="doc" :size="13" />查看原文
            </button>
          </div>

          <div class="mt-3 grid gap-2 sm:grid-cols-2">
            <div>
              <div class="flex items-center justify-between text-[10px] text-slate-500">
                <span>向量相似度</span>
                <span class="font-mono">{{ Number(item.similarity || 0).toFixed(3) }}</span>
              </div>
              <div class="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100">
                <div class="h-full rounded-full bg-brand-500" :style="{ width: scoreWidth(item.similarity) }" />
              </div>
            </div>
            <div>
              <div class="flex items-center justify-between text-[10px] text-slate-500">
                <span>关键词覆盖度</span>
                <span class="font-mono">{{ Number(item.lexical_score || 0).toFixed(3) }}</span>
              </div>
              <div class="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100">
                <div class="h-full rounded-full bg-sky-500" :style="{ width: scoreWidth(item.lexical_score) }" />
              </div>
            </div>
          </div>

          <div class="mt-3 flex flex-wrap items-center gap-2 text-[10px] text-slate-400">
            <span v-if="sourceLocation(item)">{{ sourceLocation(item) }}</span>
            <span v-for="term in item.matched_terms || []" :key="term" class="rounded-full bg-slate-50 px-2 py-0.5 text-slate-500 ring-1 ring-slate-100">
              {{ term }}
            </span>
          </div>

          <pre class="mt-3 max-h-64 overflow-auto whitespace-pre-wrap rounded-xl bg-slate-50 p-3 font-mono text-[12px] leading-relaxed text-slate-700 ring-1 ring-slate-100">{{ item.text }}</pre>
        </article>
      </div>
    </div>

    <div v-else-if="!busy" class="card mt-4 px-6 py-14 text-center">
      <span class="mx-auto flex size-14 items-center justify-center rounded-2xl bg-slate-50 text-slate-400">
        <AppIcon name="search" :size="28" />
      </span>
      <p class="mt-3 text-sm text-slate-500">
        输入问题后开始检索，结果会显示相似度、关键词覆盖度和命中的词项。
      </p>
    </div>

    <DocumentModal
      v-if="selectedSource"
      :source="selectedSource"
      @close="selectedSource = ''"
    />
  </div>
</template>
