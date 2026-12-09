export type Tone = "amber" | "green" | "red" | "grey" | "teal";

const STATUS: Record<string, { label: string; tone: Tone }> = {
  waiting_approval: { label: "Needs approval", tone: "amber" },
  succeeded: { label: "Succeeded", tone: "green" },
  failed: { label: "Failed", tone: "red" },
  budget_exhausted: { label: "Budget used up", tone: "red" },
  skipped: { label: "Skipped", tone: "grey" },
  cancelled: { label: "Cancelled", tone: "grey" },
  running: { label: "Running", tone: "teal" },
  starting: { label: "Starting", tone: "teal" },
  pending: { label: "Starting", tone: "teal" },
  queued: { label: "Queued", tone: "grey" },
};

export function statusOf(status: string): { label: string; tone: Tone } {
  return STATUS[status] ?? { label: status.replace(/_/g, " "), tone: "grey" };
}

export const LIVE_STATUSES = new Set(["running", "starting", "pending", "waiting_approval", "queued"]);
export const FINISHED_STATUSES = new Set(["succeeded", "failed", "skipped", "budget_exhausted", "cancelled"]);

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "9 Dec, 09:40 UTC". Formatted by hand so the server and every browser print the same text
 * (locale data differs between Node and browsers, which breaks hydration). */
export function when(iso: string | null): string {
  if (!iso) return "not yet";
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}, ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} UTC`;
}

/** "zod 3.25.76 -> 4.6.7" becomes "zod 3 → 4". */
export function upgradeLabel(packages: string | null, title: string | null): string {
  const first = packages?.split(";")[0]?.trim();
  const m = first?.match(/^(\S+)\s+(\d+)[^\s]*\s*->\s*(\d+)/);
  if (m) return `${m[1]} ${m[2]} → ${m[3]}`;
  return title ?? "Upgrade";
}

export function shortId(id: string): string {
  return id.length > 18 ? `${id.slice(0, 18)}…` : id;
}
