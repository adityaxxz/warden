import Link from "next/link";
import type { ReactNode } from "react";

import { SiteFooter, SiteHeader } from "@/components/SiteChrome";
import { buttonPrimary, buttonSecondary } from "@/components/ui";
import { bench, headline } from "@/lib/bench";
import { SIGN_IN_URL } from "@/lib/config";

import { Flow } from "./_landing/Flow";
import { JobLog } from "./_landing/JobLog";

const GUARANTEES: { title: string; text: string; icon: ReactNode }[] = [
  {
    title: "Never acts twice",
    text: "Every push, PR and comment carries an idempotency key, so a crash or redeploy never repeats it.",
    icon: <path d="M4 12a8 8 0 0 1 14-5.3M20 12a8 8 0 0 1-14 5.3M18 3v4h-4M6 21v-4h4" />,
  },
  {
    title: "Rules are pinned",
    text: "Your policy is read once from the default branch and fixed for the whole job.",
    icon: <path d="M12 17v4M8 3h8l-1 6 3 3H6l3-3-1-6Z" />,
  },
  {
    title: "A gate, not a prompt",
    text: "allow / ask / deny is decided by code, not by asking the model to behave.",
    icon: <path d="M12 3 5 6v5c0 4.5 3 8 7 10 4-2 7-5.5 7-10V6l-7-3Zm-3 9 2 2 4-4" />,
  },
  {
    title: "Every step on record",
    text: "Each attempt, decision and result is in an append-only audit log you can read.",
    icon: <path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01" />,
  },
];

function Icon({ children }: { children: ReactNode }) {
  return (
    <span className="flex h-10 w-10 items-center justify-center rounded-lg bg-card text-accent shadow-sm ring-1 ring-line">
      <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-5 w-5">
        {children}
      </svg>
    </span>
  );
}

function SectionTitle({ eyebrow, title, children }: { eyebrow: string; title: string; children?: ReactNode }) {
  return (
    <div className="max-w-2xl">
      <p className="font-mono text-xs font-semibold uppercase tracking-[0.18em] text-accent">{eyebrow}</p>
      <h2 className="mt-2 text-3xl font-semibold tracking-tight">{title}</h2>
      {children ? <p className="mt-3 text-base leading-relaxed text-muted">{children}</p> : null}
    </div>
  );
}

export default function Landing() {
  const h = headline();
  const stats: [string, string][] = [
    [String(h.duplicates), `duplicate side effects in ${h.chaosJobs} crash-tested jobs`],
    [h.gatedCalls.toLocaleString("en-US"), `agent tool calls through the gate in ${h.upgradeJobs} development and eval jobs`],
    ...(h.promptOnlyBroke ? [[h.promptOnlyBroke, "of hard rules broken with prompts alone; the gate makes those calls never run"] as [string, string]] : []),
  ];

  return (
    <div className="bg-ground">
      <SiteHeader />

      <main>
        {/* Hero */}
        <section className="relative overflow-hidden border-b border-line bg-card">
          <div aria-hidden="true" className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_top_right,rgb(14_116_144_/_0.08),transparent_60%)]" />
          <div className="relative mx-auto grid max-w-6xl gap-12 px-4 py-16 md:py-24 lg:grid-cols-[1.05fr_1fr] lg:items-center">
            <div>
              <p className="inline-flex items-center gap-2 rounded-full border border-line bg-ground px-3 py-1 text-xs font-medium text-muted">
                <span className="h-1.5 w-1.5 rounded-full bg-amber-400" aria-hidden="true" />
                Beta · public npm/TypeScript repositories
              </p>
              <h1 className="mt-5 text-4xl font-semibold leading-[1.1] tracking-tight md:text-[3.25rem]">
                Major upgrades, fixed by an agent that follows your rules
              </h1>
              <p className="mt-6 max-w-xl text-lg leading-relaxed text-muted">
                When a Renovate or Dependabot major-version PR breaks your build, Warden fixes it in a
                sandbox, pushes to a <code className="rounded bg-ground px-1 font-mono text-[0.9em] text-ink">warden/</code> branch
                and asks you before it opens the pull request.
              </p>
              <div className="mt-8 flex flex-wrap gap-3">
                <a href={SIGN_IN_URL} className={`${buttonPrimary} px-5 py-2.5`}>Sign in with GitHub</a>
                <Link href="/demo" className={`${buttonSecondary} px-5 py-2.5`}>Watch a recorded run</Link>
              </div>
            </div>
            <JobLog />
          </div>
        </section>

        {/* How a job flows */}
        <section id="how" className="mx-auto max-w-6xl scroll-mt-20 px-4 py-20">
          <div className="grid gap-12 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] lg:gap-16">
            <div>
              <SectionTitle eyebrow="How it works" title="From a failing PR to a fix you approve">
                One durable job per PR, from the webhook to the pull request. You set the rules once;
                Warden asks you only where your policy says to.
              </SectionTitle>
              <p className="mt-6 text-sm text-muted">
                <Link href="/demo" className="font-semibold text-accent hover:underline">See every step of a real job</Link>
              </p>
            </div>
            <Flow />
          </div>
        </section>

        {/* Guarantees */}
        <section className="border-y border-line bg-card">
          <div className="mx-auto max-w-6xl px-4 py-20">
            <SectionTitle eyebrow="Guarantees" title="Built so an agent can't go off script" />
            <ul className="mt-10 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {GUARANTEES.map((g) => (
                <li key={g.title} className="rounded-xl border border-line bg-ground/70 p-6">
                  <Icon>{g.icon}</Icon>
                  <h3 className="mt-5 text-base font-semibold">{g.title}</h3>
                  <p className="mt-2 text-sm leading-relaxed text-muted">{g.text}</p>
                </li>
              ))}
            </ul>
          </div>
        </section>

        {/* Results */}
        <section id="benchmarks" className="mx-auto max-w-6xl scroll-mt-20 px-4 py-20">
          <SectionTitle eyebrow="Measured" title="Results, with their setup named">
            Ranges over repeated runs, never best runs.
          </SectionTitle>
          <dl className="mt-10 grid gap-4 md:grid-cols-3">
            {stats.map(([value, label]) => (
              <div key={label} className="rounded-xl border border-line bg-card p-6">
                <dt className="sr-only">{label}</dt>
                <dd className="font-heading text-4xl font-semibold tracking-tight text-accent">{value}</dd>
                <dd className="mt-2 text-sm leading-relaxed text-muted">{label}</dd>
              </div>
            ))}
          </dl>

          <div className="mt-6 overflow-x-auto rounded-xl border border-line bg-card">
            <table className="w-full text-left text-[15px]">
              <caption className="px-6 pt-5 text-left text-sm text-muted">
                Breaking changes fixed on the demo repositories, scored on hidden tests the agent never sees.
              </caption>
              <thead>
                <tr className="border-b border-line text-xs uppercase tracking-wide text-muted">
                  <th scope="col" className="px-6 py-3 font-semibold">Upgrade</th>
                  <th scope="col" className="px-6 py-3 font-semibold">Official codemod alone</th>
                  <th scope="col" className="px-6 py-3 font-semibold">Warden, three runs</th>
                </tr>
              </thead>
              <tbody>
                {bench.upgrade.repos.map((r) => (
                  <tr key={r.repo} className="border-t border-line">
                    <td className="px-6 py-3.5 font-medium">
                      {r.repo}
                      {r.held_out ? <span className="ml-2 rounded-full bg-cyan-50 px-2 py-0.5 text-xs font-semibold text-accent-dark">held out</span> : null}
                    </td>
                    <td className="px-6 py-3.5 font-mono text-muted">{r.codemod === null ? "none exists" : `${r.codemod} of ${r.breaks}`}</td>
                    <td className="px-6 py-3.5 font-mono">{r.runs.join(", ")} of {r.breaks}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-4 text-sm text-muted">
            <Link href="/benchmarks" className="font-semibold text-accent hover:underline">All results</Link>, including real
            open-source projects, crash and reboot tests, and the rule-retention eval.
          </p>
        </section>

      </main>

      <SiteFooter />
    </div>
  );
}
