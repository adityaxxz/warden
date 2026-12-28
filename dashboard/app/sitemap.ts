import type { MetadataRoute } from "next";

import { SITE_URL } from "@/lib/config";

export default function sitemap(): MetadataRoute.Sitemap {
  return ["", "/demo", "/benchmarks", "/privacy", "/terms"].map((path) => ({ url: `${SITE_URL}${path}` }));
}
