// Flat ESLint config.
//
// Next 16 removed `next lint`, so eslint runs directly. eslint-config-next
// v16 already ships flat configs, so they are spread in as-is -- no
// FlatCompat bridge needed (and FlatCompat in fact fails on them).

import nextCoreWebVitals from "eslint-config-next/core-web-vitals";
import nextTypeScript from "eslint-config-next/typescript";

const config = [
  {
    ignores: [".next/**", "node_modules/**", "out/**", "next-env.d.ts"],
  },
  ...nextCoreWebVitals,
  ...nextTypeScript,
  {
    rules: {
      // Node configs are user-authored JSON, so `any` is honest at those
      // boundaries; the backend validates the shape. Flagged, not fatal.
      "@typescript-eslint/no-explicit-any": "warn",
    },
  },
];

export default config;
