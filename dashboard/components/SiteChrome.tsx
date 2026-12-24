import Link from "next/link";

import { Logo } from "@/components/Logo";
import { ThemeToggle } from "@/components/ThemeToggle";
import { buttonPrimary } from "@/components/ui";
import { SIGN_IN_URL } from "@/lib/config";

/** The public pages' header, the same on the landing page and /benchmarks. Sticky from tablet width up; on phones it wraps to three rows, too tall to keep on screen. */
export function SiteHeader() {
  return (
    <header className="z-40 border-b border-line/80 bg-card/85 backdrop-blur-md md:sticky md:top-0">
      <nav aria-label="Site" className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-6 gap-y-3 px-4 py-3.5">
        <Link href="/" aria-label="Warden home" className="rounded">
          <Logo />
        </Link>
        <ul className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm font-medium text-muted">
          <li><Link href="/#how" className="hover:text-ink">How it works</Link></li>
          <li><Link href="/benchmarks" className="hover:text-ink">Benchmarks</Link></li>
          <li><a href="https://github.com/adityaxxz/warden" className="hover:text-ink">Docs</a></li>
          <li><ThemeToggle /></li>
          <li><a href={SIGN_IN_URL} className={buttonPrimary}>Sign in with GitHub</a></li>
        </ul>
      </nav>
    </header>
  );
}

export function SiteFooter() {
  return (
    <footer className="border-t border-line bg-card">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-4 py-8 text-sm text-muted">
        <p className="flex items-center gap-3">
          <span className="font-heading font-semibold uppercase tracking-[0.14em] text-ink">Warden</span>
          <span>Public repositories only during the beta.</span>
        </p>
        <p className="flex gap-5">
          <Link href="/privacy" className="hover:text-ink">Privacy</Link>
          <Link href="/terms" className="hover:text-ink">Terms</Link>
          <a href="https://github.com/adityaxxz/warden/blob/main/LICENSE" className="hover:text-ink">MIT licence</a>
        </p>
      </div>
    </footer>
  );
}
