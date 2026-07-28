import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "morpheus-pipeline-tester"),
    },
  },
  build: {
    // The `antd` vendor chunk (already tree-shaken) is legitimately
    // ~700 kB; app code is split out separately below and stays small.
    // Raise the advisory limit above the antd chunk so builds stay quiet
    // while the real win — independent caching of app vs. vendors — holds.
    chunkSizeWarningLimit: 800,
    rollupOptions: {
      output: {
        // Split large vendor libraries into their own chunks so app code
        // and each dependency cache independently, keeping the app chunk
        // well under the warning threshold.
        manualChunks: {
          react: ["react", "react-dom", "react-router-dom"],
          antd: ["antd", "@ant-design/icons"],
        },
      },
    },
  },
});
