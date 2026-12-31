import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    setupFiles: "./src/test/setup.ts",
    // e2e/ 由 Playwright 跑（需要真实后端），vitest 不收集
    exclude: ["e2e/**", "node_modules/**", "test-results/**", "playwright/**"],
  },
  build: {
    rollupOptions: {
      output: {
        // T-FIX：单 chunk 2.6 MB 超过 500 KB 警告阈值；按依赖体积拆分为
        // 独立 vendor chunk（echarts ~1 MB、antd ~1 MB），利用浏览器长期缓存。
        manualChunks(id: string): string | undefined {
          if (!id.includes("node_modules")) return undefined;
          if (id.includes("/echarts/") || id.includes("/zrender/")) return "vendor-echarts";
          if (id.includes("/antd/") || id.includes("/@ant-design/")) return "vendor-antd";
          if (id.includes("/react") || id.includes("/scheduler/")) return "vendor-react";
          return "vendor";
        },
      },
    },
    chunkSizeWarningLimit: 1200, // echarts 单包约 1.1 MB，属预期
  },
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://localhost:8000", changeOrigin: true },
    },
  },
});
