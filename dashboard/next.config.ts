import type { NextConfig } from "next";

// Read-only pages that Adra OS (os.adxra.me) shows in its Browser app.
const EMBEDDABLE_PAGES = ["/", "/demo/:path*", "/benchmarks/:path*", "/privacy", "/terms"];

const nextConfig: NextConfig = {
  // Dev only: keep the badge off the sidebar, and out of the README screenshots (SHOTS_DIR).
  devIndicators: process.env.SHOTS_DIR ? false : { position: "bottom-right" },
  cacheComponents: true,
  partialPrefetching: true,
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          // No other site may frame the app: a hidden frame could trick a signed-in user into clicking Approve.
          { key: "Content-Security-Policy", value: "frame-ancestors 'self'" },
        ],
      },
      // The last matching rule wins, so these replace the one above.
      ...EMBEDDABLE_PAGES.map((source) => ({
        source,
        headers: [{ key: "Content-Security-Policy", value: "frame-ancestors 'self' https://os.adxra.me" }],
      })),
    ];
  },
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
