import type { NextConfig } from "next";
import { PHASE_PRODUCTION_BUILD } from "next/constants";

const DEV_API_URL = "http://localhost:8001";

export default function config(phase: string): NextConfig {
  const apiUrl = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (!apiUrl && phase === PHASE_PRODUCTION_BUILD) {
    throw new Error(
      "NEXT_PUBLIC_API_URL is not set. It is inlined into the client bundle at build time, " +
        "so set it to the backend origin, e.g. NEXT_PUBLIC_API_URL=https://<your-api>.onrender.com npm run build",
    );
  }

  return {
    // Inline the resolved URL so dev works without a .env file.
    env: { NEXT_PUBLIC_API_URL: (apiUrl || DEV_API_URL).replace(/\/+$/, "") },
    cacheComponents: true,
    partialPrefetching: true,
    turbopack: {
      rules: {
        "*.css": { loaders: ["@tailwindcss/turbopack"], as: "*.css" },
      },
    },
  };
}
