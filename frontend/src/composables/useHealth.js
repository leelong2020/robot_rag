import { computed, reactive } from "vue";
import { getJson } from "../lib/api";

const state = reactive({
  loading: false,
  loaded: false,
  data: null,
  error: "",
});

let pending = null;

async function loadHealth() {
  if (pending) return pending;
  state.loading = true;
  pending = getJson("/api/health")
    .then((payload) => {
      state.data = payload;
      state.error = "";
    })
    .catch((error) => {
      state.error = error.message || "无法读取服务状态";
      state.data = null;
    })
    .finally(() => {
      state.loading = false;
      state.loaded = true;
      pending = null;
    });
  return pending;
}

const status = computed(() => {
  if (state.error) return { kind: "offline", text: "后端未连接" };
  if (!state.data) return { kind: "loading", text: "正在检查服务…" };
  if (!state.data.index?.ready) {
    return { kind: "warn", text: "索引不可用" };
  }
  if (!state.data.models?.chat) {
    return { kind: "warn", text: "未配置对话模型" };
  }
  return { kind: "ready", text: "索引与配置就绪" };
});

export function useHealth() {
  return { health: state, healthStatus: status, loadHealth };
}
