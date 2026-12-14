import Link from "next/link";

import { Logo } from "@/components/Logo";
import { buttonPrimary, buttonSecondary } from "@/components/ui";
import bench from "@/lib/benchmarks.json";
import { SIGN_IN_URL } from "@/lib/config";

const TERMINAL: [string, string, string][] = [
  ["triage", "zod 3.25.76 → 4.6.7 · major", "ok"],
  ["policy", "loaded .warden/policy.yaml · sha 3f9a…", "ok"],
  ["sandbox", "cloned at the Renovate head · npm ci", "ok"],
  ["codemod", "zod-v3-to-v4 · 3 files under src/", "ok"],
  ["write_file", "src/errors.ts", "allow"],
  ["git_push", "main", "deny · no-push-main"],
  ["git_push", "warden/zod-v4", "allow"],
  ["wait_for_ci", "CI success", "ok"],
  ["open_pr", "Fix zod v4 breaks", "ask · waiting for you"],
];

const ARCH: [string, string][] = [
  ["Model proposes", "Gemini suggests the next tool call; the repository's rules are pinned in its context."],
  ["Policy gate", "Your .warden/policy.yaml decides: allow, ask a person, or deny. Deterministic, no model."],
  ["Runs once", "Allowed calls run in an E2B sandbox or on GitHub with an idempotency key."],
  ["Recorded", "The decision, the result and any approval go to the audit log you see on the job page."],
];

const STEPS = [
  ["Sign in with GitHub", "One GitHub screen signs you in and installs the Warden app on the public repos you pick."],
  ["Renovate opens a major bump", "When its CI fails, a signed webhook starts one durable job for that exact commit."],
  ["Warden fixes it inside your rules", "A codemod first, then an agent in a sandbox. Every tool call passes a deterministic policy gate."],
  ["You approve the pull request", "Warden asks before it opens the fix PR. No answer in 24 hours counts as a no."],
];

const GUARANTEES = [
  ["Never acts twice", "Every push, PR and comment carries an idempotency key, so a crash or redeploy never repeats it."],
  ["Rules are pinned", "Your policy is read once from the default branch and pinned for the whole job."],
  ["A gate, not a prompt", "allow / ask / deny is decided by code, not by asking the model to behave."],
  ["Every step on record", "Each attempt, decision and result is in an append-only audit log you can read."],
];

export default function Landing() {
  return (
    <div className="bg-ground">
      <header className="border-b border-line bg-card">
        <nav aria-label="Site" className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-4 py-4">
          <Logo />
          <ul className="flex flex-wrap items-center gap-5 text-sm text-muted">
            <li><a href="#how" className="hover:text-ink">How it works</a></li>
            <li><Link href="/benchmarks" className="hover:text-ink">Benchmarks</Link></li>
            <li><a href="https://github.com/adityaxxz/warden" className="hover:text-ink">Docs</a></li>
            <li><a href={SIGN_IN_URL} className={buttonPrimary}>Sign in with GitHub</a></li>
          </ul>
        </nav>
      </header>

      <main>
        <section className="mx-auto grid max-w-6xl gap-10 px-4 py-16 lg:grid-cols-2 lg:items-center">
          <div>
            <h1 className="text-4xl font-semibold leading-tight md:text-5xl">
              Major upgrades, fixed by an agent that follows your rules
            </h1>
            <p className="mt-5 text-lg text-muted">
              When a Renovate major-version PR breaks your npm/TypeScript build, Warden fixes it in a
              sandbox, pushes to a <code className="font-mono">warden/</code> branch, and asks you
              before it opens the pull request. The model only proposes; Warden gates, runs, records,
              and never does anything twice.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <a href={SIGN_IN_URL} className={buttonPrimary}>Sign in with GitHub</a>
              <Link href="/demo" className={buttonSecondary}>Watch a recorded run</Link>
            </div>
          </div>
          <figure aria-label="A Warden job's steps" className="rounded-lg bg-side p-5 font-mono text-sm text-gray-200 shadow-lg">
            <ol className="space-y-1.5">
              {TERMINAL.map(([tool, arg, outcome]) => (
                <li key={tool + arg} className="flex flex-wrap gap-x-2">
                  <span className="text-cyan-300">{tool}</span>
                  <span className="text-gray-300">{arg}</span>
                  <span
                    className={
                      outcome.startsWith("deny")
                        ? "text-red-300"
                        : outcome.startsWith("ask")
                          ? "text-amber-300"
                          : "text-emerald-300"
                    }
                  >
                    · {outcome}
                  </span>
                </li>
              ))}
            </ol>
          </figure>
        </section>

        <section id="how" className="mx-auto max-w-6xl px-4 py-12">
          <h2 className="text-2xl font-semibold">How it works</h2>
          <ol className="mt-6 grid gap-4 md:grid-cols-4">
            {STEPS.map(([title, text], i) => (
              <li key={title} className="rounded-lg border border-line bg-card p-5">
                <span className="font-mono text-sm text-accent">{i + 1}</span>
                <h3 className="mt-2 font-semibold">{title}</h3>
                <p className="mt-2 text-sm text-muted">{text}</p>
              </li>
            ))}
          </ol>
          <figure className="mt-8 rounded-lg border border-line bg-card p-5">
            <figcaption className="text-sm font-semibold">Every tool call takes the same path</figcaption>
            <ol className="mt-4 flex flex-col gap-2 text-sm md:flex-row md:items-stretch">
              {ARCH.map(([title, text], i) => (
                <li key={title} className="flex flex-1 items-stretch gap-2">
                  <div className="flex-1 rounded-md border border-line bg-ground p-3">
                    <p className="font-semibold">{title}</p>
                    <p className="mt-1 text-muted">{text}</p>
                  </div>
                  {i < ARCH.length - 1 ? (
                    <span aria-hidden="true" className="hidden self-center text-accent md:block">→</span>
                  ) : null}
                </li>
              ))}
            </ol>
            <p className="mt-4 text-sm text-muted">
              Each step is a durable DBOS workflow step in Postgres: after a crash or deploy the job resumes
              from its last finished step, and side effects carry an idempotency key, so nothing runs twice.
            </p>
          </figure>
        </section>

        <section className="mx-auto max-w-6xl px-4 py-12">
          <h2 className="text-2xl font-semibold">Guarantees</h2>
          <ul className="mt-6 grid gap-4 md:grid-cols-4">
            {GUARANTEES.map(([title, text]) => (
              <li key={title} className="rounded-lg border border-line bg-card p-5">
                <h3 className="font-semibold">{title}</h3>
                <p className="mt-2 text-sm text-muted">{text}</p>
              </li>
            ))}
          </ul>
        </section>

        <section id="benchmarks" className="mx-auto max-w-6xl px-4 py-12">
          <h2 className="text-2xl font-semibold">Benchmarks</h2>
          <div className="mt-6 relative overflow-x-auto rounded-lg border border-line bg-card">
            <table className="w-full text-left text-sm">
              <caption className="px-5 pt-4 text-left text-muted">
                Breaking changes fixed, scored on hidden tests the agent never sees.
              </caption>
              <thead>
                <tr className="border-b border-line text-muted">
                  <th scope="col" className="px-5 py-3 font-semibold">Repository</th>
                  <th scope="col" className="px-5 py-3 font-semibold">Codemod alone</th>
                  <th scope="col" className="px-5 py-3 font-semibold">Warden</th>
                </tr>
              </thead>
              <tbody>
                {bench.upgrade.repos.map((r) => (
                  <tr key={r.repo} className="border-t border-line">
                    <td className="px-5 py-3">
                      {r.repo}
                      {r.held_out ? <span className="ml-2 text-xs text-muted">held out</span> : null}
                    </td>
                    <td className="px-5 py-3 font-mono">{r.codemod === null ? "none exists" : `${r.codemod} of ${r.breaks}`}</td>
                    <td className="px-5 py-3 font-mono">{r.runs.join(", ")} of {r.breaks}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-3 text-sm text-muted">
            Three runs per repository on one frozen setup.{" "}
            <Link href="/benchmarks" className="text-accent underline">All results</Link>, including crash tests and the rule-retention eval.
          </p>
        </section>
      </main>

      <footer className="border-t border-line bg-card">
        <div className="mx-auto flex max-w-6xl flex-wrap justify-between gap-4 px-4 py-6 text-sm text-muted">
          <p>Public repositories only during the beta: Warden runs on a free model tier.</p>
          <p className="flex gap-4">
            <Link href="/privacy">Privacy</Link>
            <Link href="/terms">Terms</Link>
            <a href="https://github.com/adityaxxz/warden/blob/main/LICENSE">MIT</a>
          </p>
        </div>
      </footer>
    </div>
  );
}
