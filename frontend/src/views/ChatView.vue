<script setup>
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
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
import { renderMarkdown } from "../lib/markdown";
import { useToast } from "../composables/useToast";
import {
  clearChatHistory,
  loadChatHistory,
  saveChatHistory,
} from "../composables/useChatHistory";

const router = useRouter();
const { toast } = useToast();

const messages = ref([]);
const question = ref("");
const topK = ref(5);
const busy = ref(false);
const lastPayload = ref(null);
const selectedSource = ref("");
const scroller = ref(null);
const input = ref(null);

let counter = 0;

const suggestions = [
  "RFID 没有数据，应该如何排查？",
  "开机后服务未启动怎么办？",
  "烧录工具识别不到设备怎么办？",
  "系统日志在哪里查看？",
  "IMB3588 如何烧录 Armbian？",
  "如何排查 AutoSSH 隧道故障？",
];

const timeline = [
  { key: "embed_ms", label: "问题向量化" },
  { key: "vector_ms", label: "向量检索" },
  { key: "rerank_ms", label: "结果重排序" },
  { key: "generate_ms", label: "生成回答" },
];

const timings = computed(() => lastPayload.value?.timings || {});
const sources = computed(() => lastPayload.value?.sources || []);
const tags = computed(() => {
  const seen = new Map();
  for (const source of sources.value) {
    for (const tag of source.tags || []) {
      if (!seen.has(tag)) seen.set(tag, 1);
      else seen.set(tag, seen.get(tag) + 1);
    }
  }
  return [...seen.entries()].sort((a, b) => b[1] - a[1]).slice(0, 12);
});

const status = computed(() => {
  if (busy.value) return { kind: "running", label: "正在检索…", text: "正在执行检索与生成" };
  if (!lastPayload.value) {
    return { kind: "idle", label: "等待提问", text: "提交问题后展示各阶段耗时" };
  }
  if (lastPayload.value.no_result) {
    return {
      kind: "warn",
      label: "无相关内容",
      text: "知识库中没有足够依据，已按兜底策略处理",
    };
  }
  return {
    kind: "ok",
    label: "已生成回答",
    text: `${sources.value.length} 个片段参与回答`,
  };
});

const statusPillClass = computed(() => {
  if (status.value.kind === "running") return "bg-brand-50 text-brand-700 ring-brand-200";
  if (status.value.kind === "warn") return "bg-amber-50 text-amber-700 ring-amber-200";
  if (status.value.kind === "ok") return "bg-brand-50 text-brand-700 ring-brand-200";
  return "bg-slate-50 text-slate-500 ring-slate-200";
});

function scrollToBottom() {
  nextTick(() => {
    if (scroller.value) {
      scroller.value.scrollTop = scroller.value.scrollHeight;
    }
  });
}

function useSuggestion(text) {
  question.value = text;
  input.value?.focus();
}

function insertNewline(textarea) {
  const start = textarea.selectionStart ?? textarea.value.length;
  const end = textarea.selectionEnd ?? start;
  textarea.value =
    textarea.value.slice(0, start) + "\n" + textarea.value.slice(end);
  textarea.setSelectionRange(start + 1, start + 1);
  // 同步 Vue 的 v-model。
  textarea.dispatchEvent(new Event("input", { bubbles: true }));
}

function handleComposerKeydown(event) {
  if (event.key !== "Enter") return;
  // 中文输入法选词时按 Enter 只确认候选词，不触发发送。
  if (event.isComposing || event.keyCode === 229) return;
  if (event.ctrlKey || event.metaKey) {
    // 不依赖浏览器默认行为，显式插入换行并保持光标位置。
    event.preventDefault();
    insertNewline(event.target);
    return;
  }
  // Shift + Enter 保留浏览器默认换行。
  if (event.shiftKey) return;
  event.preventDefault();
  submit();
}

async function submit() {
  const text = question.value.trim();
  if (!text || busy.value) return;

  const userMessage = { id: (counter += 1), role: "user", content: text };
  const assistant = {
    id: (counter += 1),
    role: "assistant",
    content: "",
    payload: null,
    error: "",
    loading: true,
    feedback: "",
  };

  messages.value.push(userMessage, assistant);
  question.value = "";
  busy.value = true;
  scrollToBottom();

  try {
    const payload = await api("/api/ask", {
      method: "POST",
      body: { question: text, top_k: clampTopK(topK.value) },
    });
    assistant.content = payload.answer || "";
    assistant.payload = payload;
    assistant.loading = false;
    lastPayload.value = payload;
  } catch (exc) {
    assistant.error = exc.message || "回答失败";
    assistant.loading = false;
    lastPayload.value = null;
  } finally {
    busy.value = false;
    scrollToBottom();
  }
}

async function copyAnswer(message) {
  try {
    await navigator.clipboard.writeText(message.content || "");
    toast("回答已复制到剪贴板", "success");
  } catch {
    toast("复制失败，请手动选择文本", "warn");
  }
}

function setFeedback(message, value) {
  message.feedback = message.feedback === value ? "" : value;
  toast(value === "up" ? "已标记为有帮助" : "已标记为需要改进", "info");
}

function openSource(source) {
  selectedSource.value = source;
}

function openTag(tag) {
  router.push({ name: "knowledge", query: { q: tag } });
}

function resetChat() {
  if (busy.value) return;
  clearChatHistory();
  messages.value = [];
  lastPayload.value = null;
  question.value = "";
}

onMounted(() => {
  const saved = loadChatHistory();
  if (!saved) return;

  messages.value = saved.messages;
  lastPayload.value = saved.lastPayload;
  topK.value = clampTopK(saved.topK);
  counter = messages.value.reduce(
    (max, message) => Math.max(max, Number(message.id) || 0),
    0
  );
  scrollToBottom();
});

watch(
  [messages, topK, lastPayload],
  () => {
    saveChatHistory({
      messages: messages.value,
      topK: topK.value,
      lastPayload: lastPayload.value,
    });
  },
  { deep: true }
);
</script>

<template>
  <div class="mx-auto flex max-w-[1400px] flex-col xl:h-full xl:min-h-0">
    <div class="mb-5 flex shrink-0 flex-wrap items-end justify-between gap-3">
      <div class="flex items-center gap-3">
        <span class="flex size-11 items-center justify-center rounded-2xl bg-white text-brand-600 shadow-sm ring-1 ring-slate-200">
          <AppIcon name="chat" :size="22" />
        </span>
        <div>
          <h1 class="text-xl font-semibold tracking-tight text-slate-900">对话问答</h1>
          <p class="text-sm text-slate-500">基于机器人运维知识库，提供有来源的专业解答</p>
        </div>
      </div>
      <button type="button" class="btn btn-sm" :disabled="busy || !messages.length" @click="resetChat">
        <AppIcon name="plus" :size="14" />新会话
      </button>
    </div>

    <div class="grid min-h-0 gap-5 xl:flex-1 xl:grid-cols-[minmax(0,1fr)_340px]">
      <section
        class="card flex h-[calc(100dvh-12rem)] min-h-[30rem] flex-col overflow-hidden xl:h-auto xl:min-h-0"
      >
        <div
          ref="scroller"
          class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-5 sm:px-6"
        >
          <div v-if="!messages.length" class="flex min-h-[46vh] flex-col items-center justify-center text-center">
            <span class="flex size-16 items-center justify-center rounded-3xl bg-brand-50 text-brand-600 ring-1 ring-brand-100">
              <AppIcon name="robot" :size="34" :stroke-width="1.5" />
            </span>
            <h2 class="mt-4 text-lg font-semibold text-slate-900">有什么可以帮你？</h2>
            <p class="mt-2 max-w-md text-sm leading-relaxed text-slate-500">
              我会先在知识库中检索相关片段，再基于这些资料回答。
              资料不足时会明确说明，不会猜测设备参数。
            </p>
            <div class="mt-5 flex max-w-2xl flex-wrap justify-center gap-2">
              <button
                v-for="item in suggestions"
                :key="item"
                type="button"
                class="rounded-full bg-slate-50 px-3.5 py-1.5 text-xs font-medium text-slate-600 ring-1 ring-slate-200 transition hover:bg-brand-50 hover:text-brand-700 hover:ring-brand-200"
                @click="useSuggestion(item)"
              >
                {{ item }}
              </button>
            </div>
          </div>

          <div v-else class="space-y-5">
            <div
              v-for="message in messages"
              :key="message.id"
              class="animate-fade-up"
              :class="message.role === 'user' ? 'flex justify-end' : 'flex justify-start'"
            >
              <div v-if="message.role === 'user'" class="max-w-[85%] rounded-2xl rounded-br-md bg-brand-600 px-4 py-2.5 text-sm leading-relaxed text-white shadow-sm">
                {{ message.content }}
              </div>

              <div v-else class="flex w-full max-w-3xl gap-3">
                <span class="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-xl bg-slate-900 text-brand-300">
                  <AppIcon name="robot" :size="17" />
                </span>
                <div class="min-w-0 flex-1 rounded-2xl rounded-tl-md bg-slate-50/80 px-4 py-3 ring-1 ring-slate-100">
                  <div v-if="message.loading" class="flex items-center gap-2 py-1 text-sm text-slate-500">
                    <span class="flex gap-1">
                      <span class="size-1.5 animate-bounce rounded-full bg-brand-500 [animation-delay:-0.2s]" />
                      <span class="size-1.5 animate-bounce rounded-full bg-brand-500 [animation-delay:-0.1s]" />
                      <span class="size-1.5 animate-bounce rounded-full bg-brand-500" />
                    </span>
                    正在检索知识库并组织回答…
                  </div>

                  <div v-else-if="message.error" class="flex items-start gap-2 text-sm text-red-700">
                    <AppIcon name="circle-alert" :size="17" class="mt-0.5 shrink-0" />
                    <div>
                      <p>{{ message.error }}</p>
                      <p class="mt-1 text-xs text-red-500">请确认后端与 Ollama 服务正常，或稍后重试。</p>
                    </div>
                  </div>

                  <template v-else>
                    <div class="markdown" v-html="renderMarkdown(message.content)" />

                    <div v-if="message.payload?.fallback" class="mt-2 rounded-xl bg-amber-50 px-3 py-2 text-xs leading-relaxed text-amber-800 ring-1 ring-amber-100">
                      {{ message.payload.notice || "以上回答由模型通用知识生成。" }}
                    </div>

                    <div v-if="message.payload?.no_result && message.payload?.guidance?.length" class="mt-2 rounded-xl bg-slate-100/70 px-3 py-2 text-xs leading-relaxed text-slate-600">
                      <p v-for="item in message.payload.guidance" :key="item">· {{ item }}</p>
                    </div>

                    <div v-if="message.payload" class="mt-3 flex flex-wrap items-center gap-3 border-t border-slate-200/70 pt-2 text-[11px] text-slate-400">
                      <span>{{ message.payload.chat_model }}</span>
                      <span>{{ formatDuration(message.payload.timings?.total_ms) }}</span>
                      <span>{{ message.payload.sources?.length || 0 }} 个片段</span>
                      <div class="ml-auto flex items-center gap-1">
                        <button
                          type="button"
                          class="rounded-lg p-1.5 hover:bg-white hover:text-slate-700"
                          :class="{ 'text-brand-600': message.feedback === 'up' }"
                          title="有帮助"
                          @click="setFeedback(message, 'up')"
                        >
                          <AppIcon name="thumbs-up" :size="14" />
                        </button>
                        <button
                          type="button"
                          class="rounded-lg p-1.5 hover:bg-white hover:text-slate-700"
                          :class="{ 'text-red-600': message.feedback === 'down' }"
                          title="需要改进"
                          @click="setFeedback(message, 'down')"
                        >
                          <AppIcon name="warning" :size="14" />
                        </button>
                        <button
                          type="button"
                          class="rounded-lg p-1.5 hover:bg-white hover:text-slate-700"
                          title="复制回答"
                          @click="copyAnswer(message)"
                        >
                          <AppIcon name="copy" :size="14" />
                        </button>
                      </div>
                    </div>
                  </template>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="shrink-0 border-t border-slate-100 bg-white/90 p-3 sm:p-4">
          <div class="rounded-2xl bg-white p-2 ring-1 ring-slate-200 focus-within:ring-2 focus-within:ring-brand-500">
            <textarea
              ref="input"
              v-model="question"
              rows="2"
              maxlength="2000"
              class="w-full resize-none border-0 bg-transparent px-2 py-1.5 text-sm leading-relaxed text-slate-800 outline-none placeholder:text-slate-400"
              placeholder="请输入你的问题，支持自然语言提问…（Enter 发送，Ctrl/⌘ + Enter 换行）"
              aria-label="输入问题"
              @keydown="handleComposerKeydown"
            />
            <div class="flex items-center gap-2 px-1 pb-1">
              <label class="flex items-center gap-1.5 text-[11px] text-slate-500">
                片段数
                <input
                  v-model.number="topK"
                  class="w-14 rounded-lg border-0 bg-slate-50 px-2 py-1 text-center text-xs text-slate-700 ring-1 ring-slate-200 outline-none focus:ring-brand-500"
                  type="number"
                  min="1"
                  max="20"
                  step="1"
                />
              </label>
              <span class="text-[11px] text-slate-400">Enter 发送 · Ctrl/⌘ + Enter 换行</span>
              <button
                type="button"
                class="btn btn-primary ml-auto px-4 py-1.5"
                :disabled="busy || !question.trim()"
                @click="submit"
              >
                <AppIcon :name="busy ? 'loader' : 'send'" :size="15" :class="{ 'animate-spin': busy }" />
                {{ busy ? "生成中…" : "发送" }}
              </button>
            </div>
          </div>
        </div>
      </section>

      <aside class="space-y-4 xl:min-h-0 xl:overflow-y-auto xl:pr-1">
        <section class="card p-4">
          <div class="mb-3 flex items-center gap-2">
            <span class="flex size-7 items-center justify-center rounded-lg bg-brand-50 text-brand-600">
              <AppIcon name="check" :size="15" />
            </span>
            <h2 class="text-sm font-semibold text-slate-800">检索状态</h2>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <span class="badge" :class="statusPillClass">{{ status.label }}</span>
            <span class="text-[11px] text-slate-500">{{ status.text }}</span>
          </div>
          <ol class="mt-4 space-y-2.5">
            <li v-for="step in timeline" :key="step.key" class="flex items-center gap-2 text-xs">
              <span
                class="size-2 rounded-full"
                :class="timings[step.key] !== undefined ? 'bg-brand-500' : 'bg-slate-200'"
              />
              <span class="text-slate-600">{{ step.label }}</span>
              <span class="ml-auto font-mono text-[11px] text-slate-400">
                {{ formatDuration(timings[step.key]) }}
              </span>
            </li>
          </ol>
        </section>

        <section class="card p-4">
          <div class="mb-3 flex items-center gap-2">
            <span class="flex size-7 items-center justify-center rounded-lg bg-sky-50 text-sky-600">
              <AppIcon name="doc" :size="15" />
            </span>
            <h2 class="text-sm font-semibold text-slate-800">参考文档</h2>
            <span class="ml-auto rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-500">
              {{ sources.length }} 篇
            </span>
          </div>

          <p v-if="!sources.length" class="rounded-xl bg-slate-50 px-3 py-6 text-center text-xs leading-relaxed text-slate-400">
            检索完成后，这里会显示实际使用的文档片段。
          </p>

          <div v-else class="space-y-2">
            <button
              v-for="(source, index) in sources"
              :key="`${source.source}-${index}`"
              type="button"
              class="block w-full rounded-xl bg-slate-50/80 px-3 py-2.5 text-left ring-1 ring-slate-100 transition hover:bg-brand-50/60 hover:ring-brand-200"
              @click="openSource(source.source)"
            >
              <div class="flex items-start gap-2">
                <span class="mt-0.5 shrink-0 rounded bg-white px-1.5 py-0.5 font-mono text-[10px] font-semibold text-brand-700 ring-1 ring-brand-100">
                  S{{ index + 1 }}
                </span>
                <span class="min-w-0 flex-1 truncate text-xs font-medium text-slate-700">
                  {{ source.title || source.source }}
                </span>
                <span
                  v-if="source.similarity !== null && source.similarity !== undefined"
                  class="shrink-0 font-mono text-[10px] text-slate-400"
                >
                  {{ (Number(source.similarity) * 100).toFixed(0) }}%
                </span>
              </div>
              <div class="mt-1 flex items-center gap-1.5 pl-7 text-[10px] text-slate-400">
                <span class="badge px-1.5 py-0" :class="statusClass(source.status)">
                  {{ statusLabel(source.status) }}
                </span>
                <span v-if="sourceLocation(source)">{{ sourceLocation(source) }}</span>
              </div>
              <p class="mt-1.5 line-clamp-2 pl-7 text-[11px] leading-relaxed text-slate-500">
                {{ source.text }}
              </p>
            </button>
          </div>
        </section>

        <section class="card p-4">
          <div class="mb-3 flex items-center gap-2">
            <span class="flex size-7 items-center justify-center rounded-lg bg-violet-50 text-violet-600">
              <AppIcon name="tag" :size="15" />
            </span>
            <h2 class="text-sm font-semibold text-slate-800">相关标签</h2>
          </div>
          <div v-if="tags.length" class="flex flex-wrap gap-1.5">
            <button
              v-for="[tag, count] in tags"
              :key="tag"
              type="button"
              class="rounded-full bg-slate-50 px-2.5 py-1 text-[11px] text-slate-600 ring-1 ring-slate-200 transition hover:bg-brand-50 hover:text-brand-700 hover:ring-brand-200"
              @click="openTag(tag)"
            >
              #{{ tag }}<span class="ml-1 text-slate-400">{{ count }}</span>
            </button>
          </div>
          <p v-else class="text-xs text-slate-400">暂无标签</p>
        </section>
      </aside>
    </div>

    <DocumentModal
      v-if="selectedSource"
      :source="selectedSource"
      @close="selectedSource = ''"
    />
  </div>
</template>
