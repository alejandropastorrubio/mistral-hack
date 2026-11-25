import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `npm run dev` serves the UI with hot reload and forwards the API to the Python server
// (python -m despatch.live, port 8080 unless DESPATCH_PORT says otherwise).
const api = `http://localhost:${process.env.DESPATCH_PORT || 8080}`;

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/live/audio": { target: api.replace("http", "ws"), ws: true },
      "/live": api,
      "/media": api,
      "/faces": api,
      "/hub": api,
    },
  },
  build: { outDir: "dist", sourcemap: true },
});
