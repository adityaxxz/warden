import type { MetadataRoute } from "next";

// Installed-app and home-screen icons: the "gate" mark (assets/brand, chosen 2026-12-09).
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "Warden",
    short_name: "Warden",
    description: "Major upgrades, fixed by an agent that follows your rules.",
    start_url: "/jobs",
    display: "standalone",
    background_color: "#F6F7F9",
    theme_color: "#111827",
    icons: [
      { src: "/icons/warden-mark-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icons/warden-mark-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
      { src: "/icons/warden-icon-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  };
}
