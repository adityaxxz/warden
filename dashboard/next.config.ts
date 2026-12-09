import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Dev only: keep the badge off the sidebar, and out of the README screenshots (SHOTS_DIR).
  devIndicators: process.env.SHOTS_DIR ? false : { position: "bottom-right" },
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
