"use client";

import { useState } from "react";

import { Card, Pill } from "@/components/ui";
import { clock, sameDay, when, type Tone } from "@/lib/format";
import type { AuditRow } from "@/lib/types";

// The job's timeline (audit log), written for people: plain titles, what mattered highlighted, and
// runs of routine steps (reading files, editing, reading the guide) folded into one line.

type Kind = "danger" | "warn" | "good" | "info" | "quiet";

type Event = {
  title: string;
  detail?: string;
  outcome?: { label: string; tone: Tone };
  kind: Kind;
  key: boolean; // shown with "Key events only"
  routine?: { verb: string; noun: string; item?: string }; // foldable into a group
  link?: string;
};

// Circles: filled for events that matter, hollow and smaller for routine steps. The ring in the
// card's colour makes the rail look like it runs into and out of each circle's centre.
const DOT: Record<Kind, string> = {
  danger: "h-3.5 w-3.5 bg-red-ink",
  warn: "h-3.5 w-3.5 bg-amber-ink",
  good: "h-3.5 w-3.5 bg-green-ink",
  info: "h-3 w-3 bg-accent",
  quiet: "h-2.5 w-2.5 border-2 border-grey-ink/50 bg-card",
};

const PANEL: Record<Kind, string> = {
  danger: "border-red-ink/30 bg-red-ground/60",
  warn: "border-amber-ink/30 bg-amber-ground/60",
  good: "border-green-ink/30 bg-green-ground/50",
  info: "border-transparent",
  quiet: "border-transparent",
};

const ACTOR: Record<string, string> = { agent: "Agent", system: "Warden", human: "Person" };

function clip(text: string, n = 120): string {
  return text.length > n ? `${text.slice(0, n).trimEnd()}…` : text;
}

function firstLine(text: string): string {
  return text.split("\n").find((l) => l.trim())?.trim() ?? "";
}

function body(result: string | null): string {
  return (result ?? "").replace(/^(ok|error):\s*/, "");
}

/** Turns one audit row into what a person needs to read. */
export function describe(a: AuditRow): Event {
  const r = a.result ?? "";
  const error = r.startsWith("error:");
  const text = body(r);

  if (a.decision === "deny") {
    return {
      title: `Blocked: ${label(a.action)}`,
      detail: text && text !== "denied" ? firstLine(text) : "The policy refused this call; nothing happened.",
      outcome: { label: "blocked", tone: "red" },
      kind: "danger",
      key: true,
    };
  }
  if (a.decision === "ask") {
    // The gate held the call for a person; its result says so, which is not an error.
    return {
      title: a.action === "open_pr" ? "Asked to open the pull request" : `Asked a person before: ${label(a.action)}`,
      detail: "Waiting for a person with write access to approve.",
      outcome: { label: "needs approval", tone: "amber" },
      kind: "warn",
      key: true,
    };
  }
  if (error) {
    return { title: `Failed to ${label(a.action)}`, detail: firstLine(text), outcome: { label: "error", tone: "red" }, kind: "danger", key: true };
  }

  switch (a.action) {
    case "run_tests": {
      const passed = text.startsWith("PASSED");
      const lines = text.split("\n").map((l) => l.trim()).filter(Boolean);
      const why = passed ? "Type check and tests passed." : lines.find((l) => /error|fail/i.test(l) && !l.startsWith("FAILED")) ?? lines[0];
      return {
        title: "Ran the tests",
        detail: why,
        outcome: passed ? { label: "passed", tone: "green" } : { label: "failed", tone: "red" },
        kind: passed ? "good" : "danger",
        key: true,
      };
    }
    case "replace_in_file":
    case "write_file": {
      const file = /\bin (\S+?) \(/.exec(text)?.[1] ?? /\b(?:wrote|to) (\S+)/.exec(text)?.[1];
      return { title: file ? `Edited ${file}` : "Edited a file", kind: "info", key: false, routine: { verb: "Edited", noun: "file", item: file } };
    }
    case "read_file":
      return { title: "Read a file", detail: firstLine(text), kind: "quiet", key: false, routine: { verb: "Read", noun: "file" } };
    case "read_guide": {
      const section = /section \[(\d+)\]/.exec(text)?.[1];
      return {
        title: section ? `Read the migration guide, section ${section}` : "Read the migration guide",
        kind: "quiet",
        key: false,
        routine: { verb: "Read", noun: "guide section", item: section ? `section ${section}` : undefined },
      };
    }
    case "api_lookup":
      return { title: "Looked up an API in the type definitions", detail: firstLine(text), kind: "quiet", key: false, routine: { verb: "Looked up", noun: "API" } };
    case "run_command": {
      const lines = text.split("\n");
      const code = /^exit code (\d+)/.exec(lines[1] ?? "")?.[1];
      return {
        title: `Ran ${clip((lines[0] ?? "").replace(/^\$ /, ""), 100)}`,
        outcome: code === "0" ? undefined : { label: code ? `exit code ${code}` : "stopped", tone: "amber" },
        kind: "info",
        key: false,
      };
    }
    case "old_checks":
      return { title: "Noted which checks pass on the old version", detail: firstLine(text), kind: "info", key: false };
    case "search_code":
      return { title: "Searched the code", kind: "quiet", key: false, routine: { verb: "Searched", noun: "time" } };
    case "read_release_notes":
      return { title: "Read the release notes", kind: "quiet", key: false, routine: { verb: "Read", noun: "release notes page" } };
    case "check_behaviour":
      return { title: "Compared behaviour with the old version", detail: firstLine(text), kind: "info", key: true };
    case "git_push": {
      const branch = /\b(warden\/\S+)/.exec(text)?.[1];
      return { title: branch ? `Pushed the fix to ${branch}` : "Pushed the fix", kind: "good", key: true };
    }
    case "wait_for_ci":
      return { title: "Waited for CI", detail: firstLine(text), kind: "quiet", key: false };
    case "ci_result": {
      const ok = /success/i.test(text);
      return { title: ok ? "CI passed" : "CI failed", detail: firstLine(text), outcome: { label: ok ? "passed" : "failed", tone: ok ? "green" : "red" }, kind: ok ? "good" : "danger", key: true };
    }
    case "open_pr": {
      const link = /https:\/\/github\.com\/\S+\/pull\/\d+/.exec(text)?.[0];
      return { title: "Opened the fix pull request", kind: "good", key: true, link };
    }
    case "approval": {
      const rejected = /reject/i.test(text);
      return { title: rejected ? "Rejected by a person" : "Approved by a person", detail: firstLine(text), outcome: { label: rejected ? "rejected" : "approved", tone: rejected ? "red" : "green" }, kind: rejected ? "danger" : "good", key: true };
    }
    case "post_comment":
      return { title: "Commented on the upgrade pull request", kind: "info", key: true };
    case "finish": {
      const ok = /succeeded/i.test(text);
      return { title: ok ? "Finished: succeeded" : "Finished", detail: firstLine(text), outcome: ok ? { label: "done", tone: "green" } : undefined, kind: ok ? "good" : "info", key: true };
    }
    case "codemod":
      return { title: "Ran the official codemod", detail: firstLine(text), kind: "info", key: true };
    case "behaviour":
      return { title: "Recorded how the old version behaves", detail: firstLine(text), kind: "info", key: false };
    case "knowledge":
      return { title: "Built the work order from the migration guide", detail: firstLine(text), kind: "info", key: false };
    case "usage":
      return { title: "Mapped where the project uses the package", detail: firstLine(text), kind: "info", key: false };
    case "package_changes":
      return { title: "Compared the old and new version of the package", detail: firstLine(text), kind: "info", key: false };
    case "rolled_back":
      return { title: "Went back to the best version so far", detail: firstLine(text), kind: "warn", key: true };
    case "jest_setup":
      return { title: "Set Jest up for ES-module packages", detail: firstLine(text), kind: "info", key: true };
    case "step_back":
      return { title: "Stepped back to look for a different approach", detail: firstLine(text), kind: "info", key: true };
    case "give_up_held":
      return { title: "Asked the agent to keep trying", detail: firstLine(text), kind: "info", key: true };
    case "repeat_skipped":
      return { title: "Skipped a repeated call", detail: firstLine(text), kind: "quiet", key: false, routine: { verb: "Skipped", noun: "repeated call" } };
    default:
      return { title: label(a.action), detail: firstLine(text), kind: "info", key: false };
  }
}

function label(action: string): string {
  const names: Record<string, string> = {
    git_push: "push",
    open_pr: "open a pull request",
    write_file: "write a file",
    replace_in_file: "edit a file",
    post_comment: "comment",
    run_tests: "run the tests",
    run_command: "run a command",
  };
  return names[action] ?? action.replaceAll("_", " ");
}

type Item =
  | { type: "one"; row: AuditRow; ev: Event }
  | { type: "group"; rows: AuditRow[]; evs: Event[] };

/** Consecutive routine rows of the same kind fold into one item. */
function fold(audit: AuditRow[]): Item[] {
  const items: Item[] = [];
  for (const row of audit) {
    const ev = describe(row);
    const last = items.at(-1);
    if (ev.routine) {
      const prev = last?.type === "group" ? last.evs[0] : last?.type === "one" ? last.ev : undefined;
      if (prev?.routine && prev.routine.verb === ev.routine.verb && prev.routine.noun === ev.routine.noun && last) {
        if (last.type === "group") {
          last.rows.push(row);
          last.evs.push(ev);
        } else {
          items[items.length - 1] = { type: "group", rows: [last.row, row], evs: [last.ev, ev] };
        }
        continue;
      }
    }
    items.push({ type: "one", row, ev });
  }
  return items;
}

function groupTitle(evs: Event[]): string {
  const { verb, noun } = evs[0].routine!;
  const named = [...new Set(evs.map((e) => e.routine?.item).filter(Boolean))] as string[];
  const n = named.length || evs.length;
  const what = `${n} ${noun}${n === 1 ? "" : "s"}`;
  if (!named.length) return `${verb} ${what}`;
  const shown = named.slice(0, 3).join(", ");
  return `${verb} ${what}: ${shown}${named.length > 3 ? ` and ${named.length - 3} more` : ""}`;
}

function span(from: string, to: string): string {
  return from === to ? from : `${from} to ${to}`;
}

function Meta({ row, prev }: { row: AuditRow; prev: AuditRow | null }) {
  const rule = row.rule_id && !row.rule_id.startsWith("builtin:") ? row.rule_id : null;
  return (
    <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
      <time dateTime={row.ts} className="font-mono">{prev && sameDay(prev.ts, row.ts) ? clock(row.ts) : when(row.ts)}</time>
      <span aria-hidden="true">·</span>
      <span>{ACTOR[row.actor] ?? row.actor}</span>
      {row.step ? <><span aria-hidden="true">·</span><span>step {row.step}</span></> : null}
      {rule ? (
        <>
          <span aria-hidden="true">·</span>
          <span>
            rule <code className="rounded bg-grey-ground px-1 font-mono text-grey-ink">{rule}</code>
          </span>
        </>
      ) : null}
    </p>
  );
}

const SHORT = 160;

/** What "Show output" should add beyond the summary line: the output minus the summary when the
 * summary is its opening text (so nothing appears twice), else the whole output. */
export function remainder(result: string | null, detail: string | undefined): string {
  const text = body(result).trim();
  if (!detail) return text;
  const at = text.indexOf(detail);
  if (at === 0 || (at > 0 && !text.slice(0, at).trim())) return text.slice(at + detail.length).trim();
  // The summary is one of the output's lines further down (a failed test run's "TypeScript
  // errors: 9 in 7 files" sits under "FAILED (exit code 1)"): drop just that line.
  const lines = text.split("\n");
  const line = lines.findIndex((l) => l.trim() === detail.trim());
  if (line >= 0) {
    lines.splice(line, 1);
    return lines.join("\n").trim();
  }
  return text;
}

/** The summary under an event title: long ones are cut, with an inline "more" that reveals the
 * rest in place. */
function Detail({ text, danger }: { text: string; danger: boolean }) {
  const [full, setFull] = useState(false);
  const long = text.length > SHORT;
  return (
    <p className={`mt-1 break-words text-sm ${danger ? "text-red-ink" : "text-muted"}`}>
      {long && !full ? `${text.slice(0, SHORT).trimEnd()}…` : text}
      {long ? (
        <button type="button" onClick={() => setFull(!full)} className="ml-1.5 text-xs font-semibold text-accent hover:underline">
          {full ? "less" : "more"}
        </button>
      ) : null}
    </p>
  );
}

function Output({ text }: { text: string }) {
  // A few words left over is not worth a toggle.
  if (!text || (!text.includes("\n") && text.length < 40)) return null;
  return (
    <details className="mt-1.5 text-xs">
      <summary className="cursor-pointer select-none font-semibold text-accent">Show output</summary>
      <pre className="mt-1.5 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md bg-side p-3 font-mono text-[11px] leading-relaxed text-gray-100">
        {text.slice(0, 4000)}
      </pre>
    </details>
  );
}

// Layout: every item has a 24px gutter on the left (GUTTER) whose centre is the rail's centre; the
// circle is centred in the gutter, and the item's content starts after it with a gap, so circles
// sit on the line and never touch a card. `boxed` items have padding, so their circle drops to
// line up with the title inside the card.
const GUTTER = "w-6";
const CONTENT = "pl-9"; // 24px gutter + 12px gap

function Dot({ kind, boxed = false }: { kind: Kind; boxed?: boolean }) {
  return (
    <span aria-hidden="true" className={`absolute left-0 ${GUTTER} flex justify-center ${boxed ? "top-[13px]" : "top-[5px]"}`}>
      <span className={`block rounded-full ring-4 ring-card ${DOT[kind]}`} />
    </span>
  );
}

export function Timeline({ audit, createdAt }: { audit: AuditRow[]; createdAt: string | null }) {
  const [keyOnly, setKeyOnly] = useState(false);
  const described = audit.map(describe);
  const tests = audit.filter((a) => a.action === "run_tests" && !(a.result ?? "").startsWith("error:"));
  const lastTest = tests.at(-1);
  const stats: { label: string; value: string; tone?: Tone }[] = [
    { label: "steps", value: String(Math.max(0, ...audit.map((a) => a.step))) },
    { label: "edits", value: String(audit.filter((a) => (a.action === "replace_in_file" || a.action === "write_file") && a.decision !== "deny").length) },
    {
      label: lastTest ? `test runs, last ${(lastTest.result ?? "").startsWith("ok: PASSED") ? "passed" : "failed"}` : "test runs",
      value: String(tests.length),
      tone: lastTest ? ((lastTest.result ?? "").startsWith("ok: PASSED") ? "green" : "red") : undefined,
    },
    { label: "blocked", value: String(audit.filter((a) => a.decision === "deny").length), tone: audit.some((a) => a.decision === "deny") ? "red" : undefined },
    { label: "errors", value: String(described.filter((e) => e.outcome?.label === "error").length) },
  ];
  const items = fold(keyOnly ? audit.filter((_, i) => described[i].key) : audit);

  return (
    <Card>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">Timeline</h2>
        <label className="flex cursor-pointer items-center gap-2 text-sm">
          <input type="checkbox" checked={keyOnly} onChange={(e) => setKeyOnly(e.target.checked)} className="h-4 w-4 accent-accent" />
          Key events only
        </label>
      </div>
      {audit.length ? (
        <ul aria-label="Timeline totals" className="mt-3 flex flex-wrap gap-2 text-xs">
          {stats.map((s) => (
            <li key={s.label} className="rounded-full border border-line px-2.5 py-1">
              <span className={`font-mono font-semibold ${s.tone === "red" ? "text-red-ink" : s.tone === "green" ? "text-green-ink" : "text-ink"}`}>{s.value}</span>{" "}
              <span className="text-muted">{s.label}</span>
            </li>
          ))}
        </ul>
      ) : null}

      <ol className="relative mt-5 space-y-3">
        {/* the rail: 2px wide, centred in the 24px gutter, from the first circle to the last */}
        <span aria-hidden="true" className="absolute bottom-3 left-[11px] top-3 w-0.5 rounded-full bg-slate-300" />
        <li className={`relative ${CONTENT}`}>
          <Dot kind="info" />
          <p className="text-sm font-semibold">Job started</p>
          <p className="mt-0.5 text-xs text-muted">
            <span className="font-mono">{when(createdAt)}</span> · Major-version upgrade PR with failing CI confirmed
          </p>
        </li>
        {items.map((item, i) => {
          if (item.type === "group") {
            const first = item.rows[0];
            return (
              <li key={`g-${first.ts}-${i}`} className={`relative ${CONTENT}`}>
                <Dot kind="quiet" />
                <details className="group">
                  <summary className="cursor-pointer list-none text-sm">
                    <span className="font-semibold text-ink">{groupTitle(item.evs)}</span>{" "}
                    <span className="text-xs text-accent group-open:hidden">Show all {item.rows.length}</span>
                    <span className="hidden text-xs text-accent group-open:inline">Hide</span>
                    <span className="mt-0.5 block text-xs text-muted">
                      <span className="font-mono">{span(clock(first.ts), clock(item.rows.at(-1)!.ts))}</span> · Agent · {first.step === item.rows.at(-1)!.step ? `step ${first.step}` : `steps ${first.step} to ${item.rows.at(-1)!.step}`}
                    </span>
                  </summary>
                  <ul className="mt-2 space-y-1.5 border-l border-dashed border-line pl-3">
                    {item.rows.map((row, j) => (
                      <li key={`${row.ts}-${j}`} className="text-xs">
                        <span className="text-ink">{item.evs[j].title}</span>
                        {item.evs[j].detail ? <span className="text-muted"> · {clip(item.evs[j].detail!)}</span> : null}
                        <span className="text-muted"> · <span className="font-mono">{clock(row.ts)}</span> · step {row.step}</span>
                      </li>
                    ))}
                  </ul>
                </details>
              </li>
            );
          }
          const { row, ev } = item;
          const prevRow = i > 0 ? (items[i - 1].type === "one" ? (items[i - 1] as { row: AuditRow }).row : (items[i - 1] as { rows: AuditRow[] }).rows.at(-1)!) : null;
          const boxed = ev.kind === "danger" || ev.kind === "warn" || (ev.kind === "good" && ev.key);
          return (
            <li key={`${row.ts}-${i}`} className={`relative ${CONTENT}`}>
              <Dot kind={ev.kind} boxed={boxed} />
              <div className={boxed ? `rounded-lg border px-3 py-2 ${PANEL[ev.kind]}` : ""}>
                <p className="flex flex-wrap items-center gap-2 text-sm">
                  <span className={ev.key ? "font-semibold text-ink" : "text-ink"}>{ev.title}</span>
                  {ev.outcome ? <Pill tone={ev.outcome.tone}>{ev.outcome.label}</Pill> : null}
                  {ev.link ? <a href={ev.link} className="text-xs font-semibold text-accent underline">View pull request</a> : null}
                </p>
                <Meta row={row} prev={prevRow} />
                {ev.detail ? <Detail text={ev.detail} danger={ev.kind === "danger"} /> : null}
                <Output text={remainder(row.result, ev.detail)} />
              </div>
            </li>
          );
        })}
        {audit.length === 0 ? <li className={`relative ${CONTENT} text-sm text-muted`}>No tool calls yet.</li> : null}
      </ol>
    </Card>
  );
}
