import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Backend proxy: defaults to the port running the FINAL backend code.
// Set VITE_PROXY_TARGET=http://127.0.0.1:8000 after restarting your own
// backend on 8000 (the process that was already listening there predates
// the outcome-adjudication fix and cannot be restarted from this session).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // Permanent local UI port (2026-12-15 user preference): always 5176,
    // fail loudly instead of drifting to 5177+ when it is busy.
    port: 5176,
    strictPort: true,
    proxy: {
      "/api": {
        target: process.env.VITE_PROXY_TARGET || "http://127.0.0.1:8001",
        changeOrigin: true,
      },
    },
  },
});
