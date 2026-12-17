"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

import type { Repo } from "@/lib/types";

type Preset = Repo["preset"];

export const PRESET_INFO: Record<Preset, { name: string; blurb: string }> = {
  standard: {
    name: "Standard",
    blurb: "Push only to warden/ branches, never touch workflows or tests; a person approves every major-version PR.",
  },
  strict: { name: "Strict", blurb: "Everything in Standard, plus a person approves every push." },
};

// The dropdown's choices: the two presets, and Custom (a committed .warden/policy.yaml). Custom
// cannot be picked here (it comes from the repo's default branch); while it applies, the presets
// cannot be picked either (the file replaces them).
type Choice = Preset | "custom";
const OPTIONS: Choice[] = ["standard", "strict", "custom"];
const CUSTOM_INFO = {
  name: "Custom",
  active: "Your committed .warden/policy.yaml. It replaces the presets.",
  idle: "Commit .warden/policy.yaml to the default branch to use your own rules.",
};
const FILE_WINS = "Not used while .warden/policy.yaml is committed.";

function choiceName(c: Choice): string {
  return c === "custom" ? CUSTOM_INFO.name : PRESET_INFO[c].name;
}

function FileIcon({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className={className}>
      <path d="M5 2.5h6.5L15 6v11.5H5V2.5Z" strokeLinejoin="round" />
      <path d="M11.5 2.5V6H15M7.5 10h5M7.5 13h5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function ChoiceIcon({ choice, className }: { choice: Choice; className: string }) {
  if (choice === "custom") return <FileIcon className={`${className} text-ink`} />;
  return <ShieldIcon className={`${className} ${choice === "strict" ? "text-amber-ink" : "text-accent"}`} />;
}

export function ShieldIcon({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className={className}>
      <path d="M10 2.5 4 5v4.6c0 3.9 2.6 6.7 6 7.9 3.4-1.2 6-4 6-7.9V5l-6-2.5Z" strokeLinejoin="round" />
    </svg>
  );
}

function Chevron({ open }: { open: boolean }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className={`h-4 w-4 text-muted transition-transform ${open ? "rotate-180" : ""}`}>
      <path d="m5 8 5 5 5-5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function Check() {
  return (
    <svg aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2.2" className="h-4 w-4 text-accent">
      <path d="m4.5 10.5 3.5 3.5 7.5-8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

type Place = { left: number; minWidth: number; maxWidth: number; top?: number; bottom?: number };

/** A listbox-style dropdown for the repo's policy: Standard, Strict or Custom. It shows the policy
 * in effect; choices that cannot apply stay visible but dimmed, with the reason. The menu is
 * fixed-positioned, so the table's scroll container cannot clip it; it opens upwards when there
 * is no room below. */
export function PresetSelect({
  value,
  onChange,
  disabled,
  label,
  custom = false,
}: {
  value: Preset;
  onChange: (preset: Preset) => void;
  disabled?: boolean;
  label: string;
  /** A committed .warden/policy.yaml applies: Custom is selected and the presets are dimmed. */
  custom?: boolean;
}) {
  const current: Choice = custom ? "custom" : value;
  const usable = (c: Choice) => (custom ? c === "custom" : c !== "custom");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(OPTIONS.indexOf(current));
  const [place, setPlace] = useState<Place | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const id = useId();

  /** Where the menu goes: under the button, or above it when there is no room below; null when
   * the button has scrolled out of view. */
  function anchor(): Place | null {
    const r = button.current?.getBoundingClientRect();
    if (!r || r.bottom < 0 || r.top > window.innerHeight) return null;
    const minWidth = Math.min(Math.max(r.width, 300), window.innerWidth - 16);
    const left = Math.max(8, Math.min(r.left, window.innerWidth - minWidth - 8));
    const maxWidth = Math.min(360, window.innerWidth - left - 8); // never past the screen's edge
    return window.innerHeight - r.bottom > 200
      ? { left, minWidth, maxWidth, top: r.bottom + 6 }
      : { left, minWidth, maxWidth, bottom: window.innerHeight - r.top + 6 };
  }

  function show() {
    setPlace(anchor());
    setActive(OPTIONS.indexOf(current));
    setOpen(true);
  }

  function close(refocus = true) {
    setOpen(false);
    if (refocus) button.current?.focus();
  }

  function choose(choice: Choice) {
    if (!usable(choice)) return; // dimmed: its reason is shown, nothing changes
    close();
    if (choice !== "custom" && choice !== value) onChange(choice);
  }

  /** The next usable option from `from` in direction `step` (stays put at the ends). */
  function step(from: number, by: 1 | -1): number {
    for (let i = from + by; i >= 0 && i < OPTIONS.length; i += by) if (usable(OPTIONS[i])) return i;
    return from;
  }

  useEffect(() => {
    if (!open) return;
    list.current?.focus({ preventScroll: true });
    const outside = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!list.current?.contains(t) && !button.current?.contains(t)) setOpen(false);
    };
    // Follow the button when the page or the table scrolls (phones scroll around the tap);
    // close only once the button has left the screen.
    const follow = () => {
      const next = anchor();
      if (next) setPlace(next);
      else setOpen(false);
    };
    document.addEventListener("mousedown", outside);
    window.addEventListener("scroll", follow, true);
    window.addEventListener("resize", follow);
    return () => {
      document.removeEventListener("mousedown", outside);
      window.removeEventListener("scroll", follow, true);
      window.removeEventListener("resize", follow);
    };
  }, [open]);

  function onKey(e: KeyboardEvent<HTMLUListElement>) {
    if (e.key === "ArrowDown") setActive((i) => step(i, 1));
    else if (e.key === "ArrowUp") setActive((i) => step(i, -1));
    else if (e.key === "Home") setActive(step(-1, 1));
    else if (e.key === "End") setActive(step(OPTIONS.length, -1));
    else if (e.key === "Enter" || e.key === " ") choose(OPTIONS[active]);
    else if (e.key === "Escape") close();
    else if (e.key === "Tab") close(false);
    else return;
    e.preventDefault();
  }

  return (
    <>
      <button
        ref={button}
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={`${label}: ${choiceName(current)}`}
        disabled={disabled}
        onClick={() => (open ? close() : show())}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            show();
          }
        }}
        className="inline-flex min-w-36 items-center justify-between gap-2 rounded-md border border-line bg-card px-3 py-1.5 text-sm font-semibold text-ink shadow-sm hover:border-accent/50 hover:bg-ground focus-visible:outline-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:opacity-50"
      >
        <span className="inline-flex items-center gap-2">
          <ChoiceIcon choice={current} className="h-4 w-4" />
          {choiceName(current)}
        </span>
        <Chevron open={open} />
      </button>
      {open && place ? (
        <ul
          ref={list}
          id={id}
          role="listbox"
          tabIndex={-1}
          aria-label={label}
          aria-activedescendant={`${id}-${OPTIONS[active]}`}
          onKeyDown={onKey}
          // The highlighted option shows where keyboard focus is, so the box itself needs no outline
          // (inline, because the global :focus-visible rule outranks utility classes).
          style={{ position: "fixed", left: place.left, top: place.top, bottom: place.bottom, minWidth: place.minWidth, maxWidth: place.maxWidth, outline: "none" }}
          className="z-50 space-y-1 rounded-lg border border-line bg-card p-1.5 shadow-lg outline-none"
        >
          {OPTIONS.map((p, i) => {
            const ok = usable(p);
            const blurb =
              p === "custom" ? (custom ? CUSTOM_INFO.active : CUSTOM_INFO.idle) : ok ? PRESET_INFO[p].blurb : FILE_WINS;
            return (
              <li
                key={p}
                id={`${id}-${p}`}
                role="option"
                aria-selected={p === current}
                aria-disabled={!ok}
                onMouseEnter={() => ok && setActive(i)}
                onClick={() => choose(p)}
                className={`flex items-start gap-3 rounded-md px-3 py-2 ring-inset ${
                  ok ? "cursor-pointer" : "cursor-not-allowed opacity-50"
                } ${ok && i === active ? "bg-cyan-50 ring-1 ring-accent/40" : ""}`}
              >
                <ChoiceIcon choice={p} className="mt-0.5 h-4 w-4 shrink-0" />
                <span className="flex-1">
                  <span className="block text-sm font-semibold text-ink">{choiceName(p)}</span>
                  <span className="mt-0.5 block text-xs leading-snug text-muted">{blurb}</span>
                </span>
                <span className="mt-0.5 w-4 shrink-0">{p === current ? <Check /> : null}</span>
              </li>
            );
          })}
        </ul>
      ) : null}
    </>
  );
}
