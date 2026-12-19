import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const local = {
  host: "127.0.0.1",
  strictPort: true,
  proxy: { "/api": "http://127.0.0.1:8000" },
};
export default defineConfig({ plugins: [react()], server: local, preview: local });
