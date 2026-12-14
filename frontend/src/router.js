import { createRouter, createWebHistory } from "vue-router";
import ChatView from "./views/ChatView.vue";
import DebugView from "./views/DebugView.vue";
import KnowledgeView from "./views/KnowledgeView.vue";
import SettingsView from "./views/SettingsView.vue";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: "/",
      redirect: "/chat",
    },
    {
      path: "/chat",
      name: "chat",
      component: ChatView,
      meta: { title: "对话问答", fixedLayout: true },
    },
    {
      path: "/knowledge",
      name: "knowledge",
      component: KnowledgeView,
      meta: { title: "知识库管理" },
    },
    {
      path: "/debug",
      name: "debug",
      component: DebugView,
      meta: { title: "检索调试" },
    },
    {
      path: "/settings",
      name: "settings",
      component: SettingsView,
      meta: { title: "系统设置" },
    },
    {
      path: "/:pathMatch(.*)*",
      redirect: "/chat",
    },
  ],
  scrollBehavior() {
    return { top: 0 };
  },
});

export default router;
