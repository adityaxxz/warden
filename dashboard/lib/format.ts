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

// Every time on the dashboard is shown in India Standard Time (UTC+5:30, no daylight saving).
const IST_OFFSET_MS = (5 * 60 + 30) * 60 * 1000;

function ist(iso: string): Date {
  // Shift the instant, then read it with the UTC getters: the same text on the server and in
  // every browser (locale formatting differs between Node and browsers and breaks hydration).
  return new Date(new Date(iso).getTime() + IST_OFFSET_MS);
}

const pad = (n: number) => String(n).padStart(2, "0");

/** "9 Dec, 15:10 IST" */
export function when(iso: string | null): string {
  if (!iso) return "not yet";
  const d = ist(iso);
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}, ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} IST`;
}

/** "15:10 IST", for events on a day already shown. */
export function clock(iso: string): string {
  const d = ist(iso);
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} IST`;
}

/** Whether two instants fall on the same calendar day in IST. */
export function sameDay(a: string, b: string): boolean {
  const x = ist(a);
  const y = ist(b);
  return x.getUTCFullYear() === y.getUTCFullYear() && x.getUTCMonth() === y.getUTCMonth() && x.getUTCDate() === y.getUTCDate();
}

/** "9 Dec 2026, 15:10 IST", for snapshots and other dates that may be older than this year. */
export function whenFull(iso: string): string {
  const d = ist(iso);
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}, ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} IST`;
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
