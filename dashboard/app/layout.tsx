import type { Metadata } from "next";
import { Inter, JetBrains_Mono, Space_Grotesk } from "next/font/google";
import { THEME_SCRIPT } from "@/components/ThemeToggle";
import { SITE_URL } from "@/lib/config";

import "./globals.css";

const inter = Inter({ variable: "--font-inter", subsets: ["latin"] });
const grotesk = Space_Grotesk({ variable: "--font-space-grotesk", subsets: ["latin"] });
const mono = JetBrains_Mono({ variable: "--font-jetbrains-mono", subsets: ["latin"] });

// The preview picture for shared links is opengraph-image.jpg in this folder.
export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: "Warden: major upgrades, fixed by an agent that follows your rules",
  description:
    "Warden fixes the breaking changes in Renovate and Dependabot major-version pull requests, inside a policy gate that never acts twice.",
  openGraph: { type: "website", siteName: "Warden" },
  twitter: { card: "summary_large_image" },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    // data-theme is set by THEME_SCRIPT before React hydrates, hence suppressHydrationWarning.
    <html lang="en" suppressHydrationWarning className={`${inter.variable} ${grotesk.variable} ${mono.variable} antialiased`}>
      <head>
        {/* The site has its own dark theme: Dark Reader leaves it alone (no double darkening, no
            attributes injected into the SVGs before hydration). */}
        <meta name="darkreader-lock" />
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body className="min-h-screen">{children}</body>
    </html>
  );
}
