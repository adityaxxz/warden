import type { MetadataRoute } from "next";

import { SITE_URL } from "@/lib/config";

// Only the public pages are worth crawling: the rest need a sign-in.
export default function robots(): MetadataRoute.Robots {
  return {
    rules: { userAgent: "*", allow: "/", disallow: ["/admin", "/connect", "/jobs", "/repos", "/settings"] },
    sitemap: `${SITE_URL}/sitemap.xml`,
  };
}
