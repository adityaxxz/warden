// The hero's job log: the lines of a real-shaped job appear one by one, then the loop restarts.
// CSS only (globals.css: .job-log-reveal, .job-log-cursor); visitors who prefer reduced motion see
// the whole log at once.

type Outcome = "ok" | "allow" | "deny" | "ask";

const LINES: { tool: string; arg: string; outcome: Outcome; note?: string }[] = [
  { tool: "triage", arg: "zod 3.25.76 → 4.6.7 · major", outcome: "ok" },
  { tool: "policy", arg: ".warden/policy.yaml · pinned for the job", outcome: "ok" },
  { tool: "sandbox", arg: "cloned at the PR head · npm ci", outcome: "ok" },
  { tool: "codemod", arg: "zod-v3-to-v4 · 3 files under src/", outcome: "ok" },
  { tool: "write_file", arg: "src/errors.ts", outcome: "allow" },
  { tool: "git_push", arg: "main", outcome: "deny", note: "no-push-main" },
  { tool: "git_push", arg: "warden/zod-v4", outcome: "allow" },
  { tool: "wait_for_ci", arg: "CI success", outcome: "ok" },
  { tool: "open_pr", arg: "Fix zod v4 breaks", outcome: "ask", note: "waiting for you" },
];

const OUTCOME: Record<Outcome, string> = {
  ok: "text-emerald-300",
  allow: "bg-emerald-400/15 text-emerald-300",
  deny: "bg-red-400/15 text-red-300",
  ask: "bg-amber-300/15 text-amber-200",
};

export function JobLog() {
  return (
    <figure aria-label="A Warden job, step by step" className="overflow-hidden rounded-xl bg-side shadow-2xl shadow-cyan-950/20 ring-1 ring-white/10">
      <div className="flex items-center gap-2 border-b border-white/10 px-4 py-3">
        <span aria-hidden="true" className="flex gap-1.5">
          <span className="h-2.5 w-2.5 rounded-full bg-white/15" />
          <span className="h-2.5 w-2.5 rounded-full bg-white/15" />
          <span className="h-2.5 w-2.5 rounded-full bg-white/15" />
        </span>
        <figcaption className="ml-2 font-mono text-xs text-gray-400">job · renovate/zod-4.x</figcaption>
      </div>
      {/* The padding sits outside the revealed list, so each step of the reveal is one line. */}
      <div className="px-5 pt-5">
      <ol className="job-log-reveal space-y-2 font-mono text-[13px] leading-5 sm:text-sm">
        {LINES.map((l) => (
          <li key={l.tool + l.arg} className="flex items-center gap-2 whitespace-nowrap">
            <span className="w-24 shrink-0 text-cyan-300">{l.tool}</span>
            <span className="min-w-0 truncate text-gray-300">{l.arg}</span>
            {l.outcome === "ok" ? (
              <span className={`shrink-0 ${OUTCOME.ok}`}>✓</span>
            ) : (
              <span className={`shrink-0 rounded px-1.5 py-px text-xs font-semibold ${OUTCOME[l.outcome]}`}>
                {l.outcome}
                {l.note ? <span className="font-normal opacity-80"> · {l.note}</span> : null}
              </span>
            )}
          </li>
        ))}
      </ol>
      </div>
      <div aria-hidden="true" className="px-5 pb-5 pt-2 font-mono text-sm text-gray-500">
        <span className="job-log-cursor inline-block h-4 w-2 translate-y-0.5 bg-cyan-300/80" />
      </div>
    </figure>
  );
}
