import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    cors: false,
    proxy: {
      "^/api(?:/|$)": {
        target: process.env.API_ORIGIN || "http://127.0.0.1:8000",
        changeOrigin: false,
        configure(proxy) {
          proxy.on("proxyReq", (upstream, req) => {
            upstream.removeHeader("forwarded");
            upstream.removeHeader("x-forwarded-for");
            upstream.setHeader("x-real-ip", req.socket.remoteAddress!);
          });
        },
      },
    },
  },
});
