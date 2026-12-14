import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import tailwindcss from "@tailwindcss/vite";

const backend = process.env.VITE_BACKEND_URL || "http://127.0.0.1:8000";
const devPort = Number(process.env.VITE_DEV_PORT) || 5173;

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  server: {
    port: devPort,
    // 端口被占用时自动尝试下一个可用端口，而不是直接退出。
    strictPort: false,
    proxy: {
      "/api": { target: backend, changeOrigin: false },
      "/health": { target: backend, changeOrigin: false },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
