import { defineConfig } from "vite";
import react from "@vitejs/plugin-react-swc";
import path from "path";

// https://vitejs.dev/config/
export default defineConfig(() => ({
  server: {
    host: "::",
    port: 8080,
  },
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        // Group libraries into a few cacheable bundles instead of many tiny
        // per-icon / per-module files that each cost a round trip.
        manualChunks(id: string) {
          if (!id.includes("node_modules")) return;
          if (/[\/]node_modules[\/](leaflet|react-leaflet|@react-leaflet|leaflet\.heat)[\/]/.test(id)) return "map";
          if (/[\/]node_modules[\/](recharts|recharts-scale|d3-[^\/]+|victory-vendor|internmap|decimal\.js-light)[\/]/.test(id)) return "charts";
          if (/[\/]node_modules[\/](framer-motion|motion-dom|motion-utils)[\/]/.test(id)) return "motion";
          if (/[\/]node_modules[\/]lucide-react[\/]/.test(id)) return "icons";
        },
      },
    },
  },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
}));
