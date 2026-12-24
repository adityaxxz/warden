"use client";

import { useSyncExternalStore } from "react";

// Light / dark switch. The theme lives on <html data-theme>, set before the first paint by
// THEME_SCRIPT (app/layout.tsx) from the saved choice, else the system setting; this button flips
// it and saves the choice. The icon is chosen in CSS (`dark:`), so it is right before hydration.

const KEY = "warden-theme";

/** Runs in <head> before anything paints, so a dark page never flashes light. */
export const THEME_SCRIPT = `(function(){try{var t=localStorage.getItem("${KEY}");if(t!=="light"&&t!=="dark"){t=matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"}document.documentElement.dataset.theme=t}catch(e){}})()`;

function subscribe(onChange: () => void) {
  const watch = new MutationObserver(onChange);
  watch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  return () => watch.disconnect();
}
const current = () => document.documentElement.dataset.theme === "dark";

export function ThemeToggle({ onDark = false }: { onDark?: boolean }) {
  // null while rendering on the server: the label then names the action without a state.
  const dark = useSyncExternalStore(subscribe, current, () => null);

  function flip() {
    const next = current() ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try {
      localStorage.setItem(KEY, next);
    } catch {
      // Private mode or storage off: the switch still works for this page.
    }
  }

  return (
    <button
      type="button"
      onClick={flip}
      aria-label="Dark mode"
      aria-pressed={dark ?? undefined}
      title={dark ? "Switch to light mode" : "Switch to dark mode"}
      className={`inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-md border transition-colors ${
        onDark ? "border-white/15 text-gray-300 hover:bg-white/10 hover:text-white" : "border-line bg-card text-muted hover:text-ink"
      }`}
    >
      {/* Moon in light mode (go dark), sun in dark mode (go light). */}
      <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-[18px] w-[18px] dark:hidden">
        <path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z" />
      </svg>
      <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="hidden h-[18px] w-[18px] dark:block">
        <circle cx="12" cy="12" r="4" />
        <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
      </svg>
    </button>
  );
}
