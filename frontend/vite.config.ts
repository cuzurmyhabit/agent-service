import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev only: 127.0.0.1:5173, /api proxied to the FastAPI server on 8765.
export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@": "/src" } },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: { "/api": { target: "http://127.0.0.1:8765", changeOrigin: false } },
  },
  build: { outDir: "dist", sourcemap: false, assetsInlineLimit: 0 },
});
