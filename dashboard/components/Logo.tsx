// Warden logo, option B "The gate" (chosen 2026-12-09). Source files: assets/brand/.
// The gate is the policy gate every action passes through; the amber dot is the agent waiting at it (the "ask" state).
export function LogoMark({ light = false, size = 28 }: { light?: boolean; size?: number }) {
  return (
    <svg aria-hidden="true" width={size} height={size} viewBox="2 2 28 28" className="shrink-0">
      <rect x="2" y="2" width="28" height="28" rx="8" fill={light ? "#0891B2" : "#0E7490"} />
      <path d="M9.5 24V13.5M22.5 24V13.5" stroke="#FFFFFF" strokeWidth="3" strokeLinecap="round" />
      <path d="M8 13.5Q16 5.5 24 13.5" fill="none" stroke="#FFFFFF" strokeWidth="3" strokeLinecap="round" />
      <circle cx="16" cy="19.5" r="2.6" fill="#FCD34D" />
    </svg>
  );
}

export function Logo({ light = false }: { light?: boolean }) {
  return (
    <span
      className={`inline-flex items-center gap-2.5 font-heading text-lg font-semibold uppercase tracking-[0.14em] ${
        light ? "text-white" : "text-ink"
      }`}
    >
      <LogoMark light={light} />
      Warden
    </span>
  );
}
