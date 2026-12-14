import { Card, Notice, Pill } from "@/components/ui";
import type { Tone } from "@/lib/format";
import type { PolicyRule, Repo, RepoPolicy } from "@/lib/types";

const GROUPS: { decision: PolicyRule["decision"]; title: string; tone: Tone; border: string; blurb: string }[] = [
  { decision: "deny", title: "Never", tone: "red", border: "border-red-ink/40", blurb: "Refused, whatever the agent says." },
  { decision: "ask", title: "Ask a person first", tone: "amber", border: "border-amber-ink/40", blurb: "The job waits for an approval on the dashboard." },
  { decision: "allow", title: "Allowed", tone: "green", border: "border-green-ink/40", blurb: "Runs without asking." },
];

function conditions(rule: PolicyRule): string[] {
  const out: string[] = [];
  if (rule.branches?.length) out.push(`branch ${rule.branches.join(", ")}`);
  if (rule.paths?.length) out.push(`files ${rule.paths.join(", ")}`);
  if (rule.bump?.length) out.push(`${rule.bump.join(" or ")} upgrades`);
  if (rule.files_changed_over != null) out.push(`more than ${rule.files_changed_over} files changed`);
  return out;
}

// The rules a job on the selected repo would follow, grouped the way the gate reads them.
export function PolicyCard({ repo, policy, error }: { repo: Repo | null; policy: RepoPolicy | null; error: string | null }) {
  return (
    <Card className="h-full">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">
          Effective policy{repo ? <> for <span className="font-mono">{repo.full_name}</span></> : null}
        </h2>
        {policy ? (
          <Pill tone="teal">{policy.source === "file" ? policy.path : `${policy.preset[0].toUpperCase()}${policy.preset.slice(1)} preset`}</Pill>
        ) : null}
      </div>
      {!repo ? (
        <p className="mt-2 text-sm text-muted">Press <strong className="text-ink">View policy</strong> on a repository above to see the rules a job on it would follow.</p>
      ) : error ? (
        <p className="mt-2 text-sm text-red-ink">{error}</p>
      ) : !policy ? (
        <p className="mt-2 text-sm text-muted">Loading…</p>
      ) : (
        <div className="mt-2 space-y-4">
          <p className="text-sm text-muted">
            {policy.source === "file"
              ? "From the file committed on the default branch; it replaces the preset."
              : "No .warden/policy.yaml is committed, so the preset applies."}{" "}
            The first matching rule decides: never, then ask, then allowed. A change no rule allows is refused.
          </p>
          {policy.error ? (
            <Notice tone="red">This policy file does not parse, so jobs on this repository would stop at the start: {policy.error}</Notice>
          ) : null}
          {GROUPS.map((g) => {
            const rules = policy.rules.filter((r) => r.decision === g.decision);
            if (rules.length === 0) return null;
            return (
              <section key={g.decision} aria-label={g.title} className={`border-l-4 pl-3 ${g.border}`}>
                <h3 className="flex items-center gap-2 text-sm font-semibold">
                  <Pill tone={g.tone}>{g.decision}</Pill> {g.title}
                  <span className="font-normal text-muted">· {g.blurb}</span>
                </h3>
                <ul className="mt-2 space-y-2">
                  {rules.map((rule) => {
                    const when = conditions(rule);
                    return (
                      <li key={rule.id} className="text-sm">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <code className="font-mono text-xs font-semibold">{rule.id}</code>
                          {rule.tools.map((t) => (
                            <span key={t} className="rounded bg-grey-ground px-1.5 py-0.5 font-mono text-xs text-grey-ink">{t}</span>
                          ))}
                          {when.length ? <span className="text-xs text-muted">when {when.join("; ")}</span> : null}
                        </div>
                        {rule.reason ? <p className="mt-0.5 text-muted">{rule.reason}</p> : null}
                      </li>
                    );
                  })}
                </ul>
              </section>
            );
          })}
          {policy.budget && Object.keys(policy.budget).length ? (
            <p className="text-sm text-muted">
              Budget: {Object.entries(policy.budget).map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`).join(", ")}
            </p>
          ) : null}
          <details className="text-sm">
            <summary className="cursor-pointer font-semibold text-accent">View the YAML</summary>
            <pre className="mt-2 max-h-96 overflow-auto rounded-md bg-side p-3 font-mono text-xs text-gray-100">{policy.text}</pre>
          </details>
        </div>
      )}
    </Card>
  );
}
