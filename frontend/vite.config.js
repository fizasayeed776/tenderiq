import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const target = process.env.BACKEND_URL || "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    allowedHosts: [".ngrok-free.dev", ".ngrok-free.app", ".ngrok.app"],
    watch: { usePolling: true },
    proxy: {
      "/api": { target },
      "/ws": { target, ws: true },
    },
  },
});
