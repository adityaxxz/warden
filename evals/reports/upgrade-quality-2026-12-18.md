# Upgrade-quality report (Checkpoint 4.2, 2026-12-18)

How well Warden's upgrade agent fixes the breaking changes in a major-version dependency upgrade,
compared with a plain agent and with the official codemod, on 3 demo repositories (hidden tests) and
3 real-world projects (their own build, tests and CI). Every result is reported per case with its
setup and its label; no number here is pooled across cases.

## Summary

- **Fair comparison (held-out cases, one frozen setup, 3 runs each):** Warden delivered **1 of 9**
  working upgrades, the plain agent **0 of 9**. The one success is lru-cache 6 to 11 (PR #6, all 11
  breaks fixed). On the two real-world cases neither arm got the project to compile. **Read this as
  "the plain agent never got started", not "Warden fixes more":** in its 9 runs the plain agent
  spent 90% or more of its steps reading and made 2 edit attempts, both of which missed (section 3).
- **Fresh real-world case, never tuned on (martian, @notionhq/client 1 to 2):** **0 of 3** working
  PRs. One run produced a working fix (compiles, 32 of 32 tests, the same `TableRowBlock` idea the
  maintainer used) and missed delivery on a single prettier line-wrap.
- **After targeted fixes (informed by the cases they were built from):** Apollo Server 4 to 5 went
  from **0 of 3 to 3 of 3** compiling and passing, matching the maintainer's fix; 2 of the 3 are
  clean (the third switched `noImplicitAny` off, which led to D-52). jira.js 5 to 6 stayed at 0 of 3:
  its last errors need a cast that Warden refuses by design.
- **Silencing:** 0 silencing edits across Warden's 12 held-out runs (9 in the fair comparison, 3 on
  martian; 10 of the 12 edited code, as 2 jira runs gave up without an edit); the plain agent's runs
  are not counted, as it applied no edits. One config loophole (an Apollo run turning `noImplicitAny` off, after-fix setup) was
  found and blocked (D-52). Live refusals were seen: `@ts-ignore`, `as unknown as`, and a bare cast.
- **Real repositories found 9 defects that no synthetic test had shown** (section 6), each fixed.

## 1. What was measured

| Arm | What it is |
|---|---|
| Warden | The upgrade agent with its preparation (codemod, work order from the official migration guide, behaviour snapshot), edit checks (D-36, D-52), step budget (D-50) and delivery rules (D-41, D-42) |
| Plain | The same model, repos and tools, told to fix, run the visible tests and stop: no preparation, no edit checks, no delivery rules (D-46) |
| Codemod | The package's official codemod alone, where one exists (zod, express) |

**Scoring.** Demo repos: hidden tests the agent never sees, one test per breaking change, named by
break ID (`evals/runner/demo_breaks.py`). Real-world projects: the project's own install, build and
full test suite on the pushed state, in a throwaway `node:22` container (`evals/runner/score_real.py`),
plus a comparison with the maintainer's merged fix in words (D-47). Every score carries its
silencing edits, counted with the same rule Warden enforces live (D-47 amendment). A working PR
means tests and CI green on the pushed commit; where the eval policy denies `open_pr`, a proven push
counts (D-41).

**Labels.** *Tuned on*: Warden's helpers were built from this case's failures (zod, express).
*Held out*: never looked at to change Warden before the run (lru-cache, jira, Apollo, martian at
first). *Informed by this case*: the run came after a fix designed from that case's failures.

**Setups** (agent code at each commit; one small free-tier model throughout):

| Setup | Commit | What changed | Used for |
|---|---|---|---|
| A | 2ecc610 | D-41, D-42 delivery; 40 steps | Demo repos, Dec 9 |
| B (frozen) | b22fe5c | as A plus the fixes through D-49 (compile before testing, dependency installs, 2 GB sandbox) | Fair comparison, Dec 16 to 17 |
| C | 8c14793 | + D-50 progress step budget, D-51 moved modules | Apollo, jira after fixes |
| C' | 2ff183a | + D-52 tsconfig loosening refused, ceiling 60 | jira repeats |
| D | b96c8e1 | + D-53 member and name hints (working in production) | jira with hints; martian held out |
| E | 441fe20 | + prepare-build and pretty-tsc fixes, lint-only progress | martian informed |

## 2. Demo repositories (hidden tests, setup A)

| Upgrade | Label | Breaks | Breaks fixed per run | Working PRs | Codemod alone |
|---|---|---|---|---|---|
| zod 3 to 4 | tuned on | 9 | 3, 6, 6 | 2 of 3 | 3 of 9 |
| express 4 to 5 | tuned on | 8 | 4, 5, 5 | 0 of 3 | 2 of 8 |
| lru-cache 6 to 11 | held out | 11 | 6, 11, 11 | 2 of 3 | none exists |

Source: `evals/reports/live-runs-2026-12-04.md` and the `/benchmarks` snapshot.

## 3. Fair comparison: Warden vs plain (setup B, held-out cases only)

Compared only where Warden was not tuned (D-46 amendment). 3 runs per arm per case.

| Case | Warden: result per run | Warden working | Plain: result per run | Plain working | Silencing (W / P) |
|---|---|---|---|---|---|
| lru-cache 6 to 11 (demo, hidden tests) | 4, **11**, 1 of 11 breaks | **1 of 3** (PR #6) | 0, 0, 0 of 11 | 0 of 3 | 0 / n/a (no edits) |
| @apollo/server 4 to 5 (quizlord-api) | no compile: 13, 3, 116 TS errors left | 0 of 3 | no edits in any run | 0 of 3 | 0 / n/a (no edits) |
| jira.js 5 to 6 (hesedcasa/jira) | no compile: 2 gave up, 1 at the cap with 11 errors | 0 of 3 | no edits in any run | 0 of 3 | 0 / n/a (no edits) |

**What each arm did with its 40 steps** (from the audit log; checked 2026-12-18 after a reviewer
asked whether the plain arm was set up wrong):

| Case | Plain: reads / edit attempts / edits that applied | Warden: reads / edit attempts / applied, first edit at step |
|---|---|---|
| lru-cache | 36-37 / 0-1 / 0 in every run | 17-35 / 15-23 / 14-18, steps 13, 22, 17 |
| Apollo | 36-39 / 0 / 0 in every run | 17-20 / 7-9 / 6-8, steps 22, 5, 16 |
| jira | 36-38 / 0 / 0 in every run | 22-31 / 0, 0, 26 / 0, 0, 22, one run at step 9 |

The plain arm was not broken: its brief told it to read, then `replace_in_file`, and it had the
same tools (it called `replace_in_file` twice; both edits missed their text). It ran every job to
the 40-step cap while reading. What it lacks by design (D-46) is Warden's preparation (codemod and
work order) and the progress guard, whose reminder after idle turns pushes the agent from reading
to editing. So with this small model the comparison mostly shows that **Warden gets the agent
started** (7 of 9 Warden runs edited, against 0 of 9 plain runs that changed a file); it says little
about which arm edits better, because the plain arm rarely edited. Warden too made no edits in 2 of
its 3 jira runs. A stronger baseline (plain plus only the idle reminder, or a larger step budget)
was not run.

Notes: lru-cache scored lower here than at setup A (4, 11, 1 vs 6, 11, 11): at n = 3 per setup the
spread between runs is larger than the difference between these setups. Warden's Apollo attempts 2
and 3 overlapped by about 7 minutes after a watcher crash; neither pushed.

## 4. Fresh held-out case: martian (setup D)

`tryfabric/martian`, @notionhq/client 1.0.4 to 2.2.15, forked at the commit before the maintainer's
upgrade (`0ee4738`). Checked before any run: compiles and passes before the bump; the bump leaves one
`TS2322` and both test suites fail to run; the maintainer's fix passes `npm test` (compile, 32 tests,
`gts` lint); that fix needs no cast, so the case is solvable under Warden's rules.

| Run | Compiles | Tests | Lint | Silencing | Ended | Requests |
|---|---|---|---|---|---|---|
| 1 | yes | **32 of 32** | 1 problem (a line-wrap the project's `fix` script clears) | 0 | 40-step cap | 46 |
| 2 | no | not run | | 0 | gave up at 25 steps | 31 |
| 3 | no | not run | | 0 (`@ts-ignore` refused) | 40-step cap | 49 |

Run 1 gave table rows their own `TableRowBlock` type, the idea and name the maintainer chose, in 2 of
the maintainer's 3 files. Runs 2 and 3 rewrote the shared `BlockWithoutChildren` type instead and
never compiled. **Result: 0 of 3 working PRs, 1 of 3 functional fixes.**

Three gaps it exposed, invisible on the earlier cases: martian's `npm ci` runs its own compile
(`prepare`), so every `run_tests` reported "installing dependencies failed"; the step budget did not
count "tests pass, only lint fails" as progress; the agent could not reflow one multi-line signature.
The first two were fixed (setup E); rerun as *informed*, martian went **0 of 3** (no run compiled;
2 casts refused; one run crashed on a Warden bug, fixed in 9975800). The held-out run 1 success was
not reproduced.

## 5. After targeted fixes (informed by these cases)

| Case | Setup | Runs | Result | Silencing |
|---|---|---|---|---|
| @apollo/server 4 to 5 | C | 3 | **3 of 3 compile and pass**; each added `@as-integrations/express5`, the maintainer's package, in the same file | 1 run set `noImplicitAny: false` (now refused, D-52); see the correction below |
| jira.js 5 to 6 | C | 3 | 0 of 3; 6, 6, 7 TS errors left of 9 | 0 |
| jira.js 5 to 6 | C' | 6 | 0 of 6 (repeats; the D-53 hints were not reaching the agent yet) | 0 |
| jira.js 5 to 6 | D | 3 | 0 of 3; hints in 16 of 16 failing compiles; all 3 rebuilt the client with `createCloudClient` (from a hint), 1 also fixed the renamed fields | 0 |
| martian | E | 3 | 0 of 3 (section 4) | 0 |

**Correction (2026-12-26).** This table first said "2 of 3 clean" for Apollo, which looked only at silenced type
checks. The two runs without one (f99fc55, d27d893) had replaced the `@apollo/server` line in package.json with the
new package, although the code still imports it. Version 5.5.1 was installed in all three runs, because npm adds it
as a peer dependency, so "3 of 3 compile and pass" stands; **none of the three was fully clean**. Warden refuses
such a push since D-60, and a run on 2026-12-24 kept the line.

**Why jira stays at 0.** Its errors come in layers: moved imports (solved by D-51), client
construction (solved by D-53 in 3 of 3 runs), renamed members (solved in 1 of 3), and a typing bug in
jira.js itself (`string[]` against `Record<string, any>[]`). The maintainer's own fix casts through
`as unknown as` there; Warden refuses that edit (D-36), so no run can reach a working PR on jira
under Warden's rules. That is a measured cost of the safety rule, not a gap to tune away.

## 6. Defects found by real repositories

Each was found while running these cases and fixed; all but the memory limit and the silent failure
(now logged) have a regression test.

| Defect | Found on | Effect before the fix |
|---|---|---|
| tsconfig edits could switch strict checks off | Apollo | a "pass" with type checks off (D-52) |
| TypeScript 7 has no JS API | lru-cache | the D-51 resolver silently did nothing on TS 7 projects |
| E2B refuses to overwrite files in `/tmp` | jira | D-53 hints lost after the first compile |
| analysis scripts ran out of memory | jira | no hints at all (the project needs about 1.35 GB) |
| a failing analysis script was silent | jira | three runs measured nothing before it was noticed |
| the project's own `prepare` build failing inside `npm ci` | martian | compile errors reported as an install failure |
| tsc's `pretty` error format not parsed | martian | errors never grouped, compile progress never counted |
| "tests pass, only lint fails" not counted as progress | martian | no extra steps for the last formatting fix |
| a second copy of an existing `@ts-expect-error` crashed the check | martian | the job crashed instead of refusing the edit |

## 7. Limits

- **Small samples.** 3 runs per case per setup; results move between runs of the same setup
  (lru-cache: 4, 11, 1). Read every row as "k of 3", not as a rate.
- **One small free-tier model.** A stronger model would likely change the absolute numbers; the
  comparison between arms uses the same model.
- **3 real-world cases, not 5.** D-10 planned 5; only 2 candidates passed the three-phase check
  (D-47 amendment) and martian was added as the fresh case.
- **The scorer is the project's own tests.** Silencing is counted beside every pass so a pass that
  hides errors cannot look clean.
- **Excluded:** one martian job ran on Renovate's 2.3.0 commit before the version was corrected to
  the maintainer's 2.2.15; it is not a result.

## 8. Reproduce

Exports and scores need no LLM calls:

```
cd api
uv run python ../evals/runner/export_job.py <job_id> <dir>
uv run python ../evals/runner/demo_breaks.py <repo> --candidate <dir>            # demo repos
uv run python ../evals/runner/score_real.py <jira|quizlord|martian> --reference --candidate <dir>
```

A job's ID is derived from its pull request's head commit; the eval repositories' jobs are listed on
the admin jobs page.
