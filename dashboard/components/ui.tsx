import type { ReactNode } from "react";

import { statusOf, type Tone } from "@/lib/format";

const TONES: Record<Tone, string> = {
  amber: "bg-amber-ground text-amber-ink",
  green: "bg-green-ground text-green-ink",
  red: "bg-red-ground text-red-ink",
  grey: "bg-grey-ground text-grey-ink",
  teal: "bg-cyan-50 text-accent-dark",
};

export function Pill({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold ${TONES[tone]}`}>
      {children}
    </span>
  );
}

export function StatusPill({ status }: { status: string }) {
  const s = statusOf(status);
  return <Pill tone={s.tone}>{s.label}</Pill>;
}

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <section className={`rounded-lg border border-line bg-card p-5 ${className}`}>{children}</section>;
}

export function PageTitle({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <header className="mb-6">
      <h1 className="text-2xl font-semibold">{title}</h1>
      {children ? <p className="mt-1 text-muted">{children}</p> : null}
    </header>
  );
}

export function Notice({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <div role="status" className={`rounded-lg px-4 py-3 text-sm ${TONES[tone]}`}>
      {children}
    </div>
  );
}

export const buttonPrimary =
  "inline-flex items-center justify-center rounded-md bg-accent px-4 py-2 text-sm font-semibold text-on-accent hover:bg-accent-dark disabled:opacity-60";
export const buttonSecondary =
  "inline-flex items-center justify-center rounded-md border border-line bg-card px-4 py-2 text-sm font-semibold text-ink hover:bg-ground disabled:opacity-60";
export const buttonDanger =
  "inline-flex items-center justify-center rounded-md bg-red-ink px-4 py-2 text-sm font-semibold text-white hover:bg-red-800 dark:text-red-ground dark:hover:bg-red-300 disabled:opacity-60";
