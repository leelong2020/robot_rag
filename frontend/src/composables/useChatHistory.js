/**
 * 对话页本地持久化。
 *
 * 只保存在当前浏览器，不上传后端。刷新页面后恢复最近一次对话，
 * “新会话”会清空该缓存。
 */

const STORAGE_KEY = "robot-docs.chat.v1";
const STORAGE_VERSION = 1;
const MAX_MESSAGES = 50;
const MAX_CHARS = 1_500_000;
const INTERRUPTED_MESSAGE = "上次回答在页面刷新时中断，请重新发送。";

function storage() {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function normalizeMessage(item, index) {
  if (!item || typeof item !== "object") return null;
  if (item.role !== "user" && item.role !== "assistant") return null;

  const message = {
    id: Number.isInteger(item.id) ? item.id : index + 1,
    role: item.role,
    content: typeof item.content === "string" ? item.content : "",
  };

  if (item.role === "assistant") {
    message.loading = false;
    message.error = typeof item.error === "string" ? item.error : "";
    message.payload =
      item.payload && typeof item.payload === "object" ? item.payload : null;
    message.feedback =
      item.feedback === "up" || item.feedback === "down" ? item.feedback : "";
  }

  return message;
}

export function loadChatHistory() {
  const store = storage();
  if (!store) return null;

  try {
    const raw = store.getItem(STORAGE_KEY);
    if (!raw) return null;

    const data = JSON.parse(raw);
    if (
      !data ||
      data.version !== STORAGE_VERSION ||
      !Array.isArray(data.messages)
    ) {
      return null;
    }

    const messages = data.messages
      .map(normalizeMessage)
      .filter(Boolean)
      .slice(-MAX_MESSAGES);
    if (!messages.length) return null;

    return {
      messages,
      topK: Number.isInteger(data.topK) ? data.topK : 5,
      lastPayload:
        data.lastPayload && typeof data.lastPayload === "object"
          ? data.lastPayload
          : null,
    };
  } catch {
    return null;
  }
}

function persist(store, payload) {
  let messages = payload.messages;
  let serialized = JSON.stringify({ ...payload, messages });

  // 超出长度时从最早的一轮对话开始丢弃。
  while (messages.length > 1 && serialized.length > MAX_CHARS) {
    messages = messages.slice(1);
    while (messages.length && messages[0].role !== "user") {
      messages = messages.slice(1);
    }
    serialized = JSON.stringify({ ...payload, messages });
  }

  store.setItem(STORAGE_KEY, serialized);
}

export function saveChatHistory({ messages, topK, lastPayload }) {
  const store = storage();
  if (!store) return;

  const normalized = messages
    .map((message, index) => {
      if (message.role === "assistant" && message.loading) {
        // 刷新发生在请求过程中时，恢复成明确的中断提示。
        return {
          id: message.id ?? index + 1,
          role: "assistant",
          content: "",
          error: INTERRUPTED_MESSAGE,
          payload: null,
          feedback: "",
        };
      }
      return normalizeMessage(message, index);
    })
    .filter(Boolean)
    .slice(-MAX_MESSAGES);

  if (!normalized.length) {
    clearChatHistory();
    return;
  }

  while (normalized.length && normalized[0].role !== "user") {
    normalized.shift();
  }
  if (!normalized.length) {
    clearChatHistory();
    return;
  }

  try {
    persist(store, {
      version: STORAGE_VERSION,
      updatedAt: new Date().toISOString(),
      topK,
      lastPayload: lastPayload ?? null,
      messages: normalized,
    });
  } catch {
    // 浏览器禁用了存储或配额不足时，对话仍可正常使用。
  }
}

export function clearChatHistory() {
  const store = storage();
  if (!store) return;
  try {
    store.removeItem(STORAGE_KEY);
  } catch {
    // 忽略隐私模式下的存储异常。
  }
}
