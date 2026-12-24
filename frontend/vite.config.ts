import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In development the API runs separately (uvicorn on :8765 by default).
const apiTarget = process.env.RC_API ?? "http://localhost:8765";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { "/api": { target: apiTarget, changeOrigin: false } },
  },
  build: {
    outDir: "dist",
    chunkSizeWarningLimit: 900,
    // the licences of the libraries in the bundle, made from what is really in it; the footer links to it
    // (components/AppFooter.tsx). ".txt": a browser shows it, a ".md" may be downloaded
    license: { fileName: "third-party-licenses.txt" },
  },
});
