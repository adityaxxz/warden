// How a job flows: five numbered stages down a plain timeline, each with a tag for what it touches.
// Static on purpose. What the gate guarantees is said once, in the Guarantees section below.

type Stage = { title: string; text: string; tag: string };

const STAGES: Stage[] = [
  {
    title: "A major bump breaks CI",
    text: "Renovate or Dependabot opens a major-version PR and its CI fails. A signed webhook starts one durable job for that exact commit.",
    tag: "Your PR",
  },
  {
    title: "Warden fixes it in a sandbox",
    text: "The package's official codemod runs first. Then an agent reads the migration guide, edits the code and runs your tests, in an isolated sandbox with no secrets.",
    tag: "Sandbox",
  },
  {
    title: "Every tool call passes your rules",
    text: "Before anything runs, a deterministic gate checks it against .warden/policy.yaml, or the preset you picked.",
    tag: "Your policy",
  },
  {
    title: "You approve the pull request",
    text: "Opening the PR is an ask rule, so the job waits for someone with write access to approve it on the dashboard. No answer in 24 hours counts as a no.",
    tag: "You",
  },
  {
    title: "A working fix, or nothing",
    text: "The PR opens only when the tests pass and CI is green on the warden/ branch. A crash or deploy along the way resumes from the last finished step.",
    tag: "Fix PR",
  },
];

export function Flow() {
  return (
    <ol className="relative">
      {STAGES.map((s, i) => (
        <li key={s.title} className="relative flex gap-5 pb-10 last:pb-0">
          {/* The timeline: a number on a plain line that runs to the next stage. */}
          {i < STAGES.length - 1 ? <span aria-hidden="true" className="absolute left-[19px] top-11 bottom-1 w-px bg-line" /> : null}
          <span className="relative flex h-10 w-10 shrink-0 items-center justify-center rounded-full border border-line bg-card font-mono text-sm font-semibold text-accent shadow-sm">
            {i + 1}
          </span>
          <div className="min-w-0 flex-1 pt-1.5">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <h3 className="text-lg font-semibold tracking-tight">{s.title}</h3>
              <span className="rounded-full bg-cyan-50 px-2.5 py-0.5 text-xs font-semibold text-accent-dark">{s.tag}</span>
            </div>
            <p className="mt-2 text-[15px] leading-relaxed text-muted">{s.text}</p>
          </div>
        </li>
      ))}
    </ol>
  );
}
