import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

// In development the page is served by Vite on 5173 and the API runs on its own port. The proxy lets the page call
// "/api/..." and "/ws/..." on its own address, so the login cookie is a same-site cookie and no CORS is involved.
// The API is expected on port 8000. If something else uses that port, start the API on another one and tell Vite:
//   API_PORT=8001 npm run dev
export default defineConfig(({ mode }) => {
  const apiPort = loadEnv(mode, ".", "").API_PORT || "8000";
  return {
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        "/ws": { target: `ws://localhost:${apiPort}`, ws: true },
        "/health": `http://localhost:${apiPort}`,
        "/api": `http://localhost:${apiPort}`,
      },
    },
    test: {
      environment: "node",
      include: ["src/**/*.test.ts"],
    },
  };
});
