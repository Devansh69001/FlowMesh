import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        canvas: "#0b1020",
        surface: "#121a2f",
        surfaceAlt: "#18223d",
        edge: "#2a3757",
        ink: "#e6ecff",
        muted: "#8ea0c8",
        accent: "#5b8cff",
        // Node-type accents, mirrored by NODE_STYLES in lib/nodeStyles.ts
        node: {
          input: "#38bdf8",
          llm: "#a78bfa",
          http: "#f59e0b",
          transform: "#34d399",
          condition: "#f472b6",
          logic: "#22d3ee",
          output: "#94a3b8",
        },
        state: {
          queued: "#64748b",
          running: "#38bdf8",
          waiting: "#f59e0b",
          completed: "#34d399",
          failed: "#f87171",
          cancelled: "#a1a1aa",
          skipped: "#6b7280",
        },
      },
      fontFamily: {
        sans: ["ui-sans-serif", "system-ui", "Segoe UI", "Roboto", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Consolas", "monospace"],
      },
      boxShadow: {
        node: "0 6px 24px rgba(3, 8, 24, 0.55)",
      },
    },
  },
  plugins: [],
};

export default config;
