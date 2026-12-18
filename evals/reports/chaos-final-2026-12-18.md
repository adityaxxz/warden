# Final chaos run: real jobs, production VM (Checkpoint 4.2), 2026-12-18

Earlier chaos runs (`chaos-2026-12-02.md`, `chaos-vm-2026-12-02.md`) used scripted jobs. This one
injects faults into **real upgrade jobs** on the demo repositories: the real agent, real E2B
sandboxes, real GitHub pushes, CI waits, an approval and a pull request, on the production VM
(agent code at e214e8a). The question is durability, not fix quality: does every side effect happen
exactly once when the process or the whole machine goes away mid-job?

## What was done (times UTC)

| Time | Event |
|---|---|
| 16:24:39 | express 4 to 5 job starts (`up-01d69d-warden-demo-express-3-d5c94c25ec2e`) |
| 16:27:17 | **Fault 1:** `docker compose restart api` while the agent is at step 8 of its loop |
| 16:27:50 | API healthy; the job resumes at step 9 |
| 16:31:57 | express job ends: step cap of 40 reached, nothing pushed (the upgrade fails, as express does) |
| 16:32:43 | zod 3 to 4 job starts (`up-5ccd01-warden-demo-zod-2-b74bcfa8ba55`) |
| 16:39:57 | the agent pushes its fix to `warden/zod-v4` (commit 32cc3a0) |
| 16:40:05 | **Fault 2:** `sudo systemctl reboot` of the production VM, during the wait for CI on that push |
| 16:40:31 | VM back (boot record 16:40); the CI wait resumes |
| 16:43:34 | the agent asks to open the PR; the gate turns it into an approval (rule `approve-major-pr`) |
| 16:43:35 | Warden posts its approval notice on the Renovate PR |
| 16:43:42 | **Fault 3:** VM reboot while the job waits for approval |
| 16:44:18 | VM back (boot record 16:43); the approval card is still pending |
| 16:44:37 | approved through the admin API, on the developer's request |
| 16:44:47 | PR #7 opened; 16:44:52 result comment on Renovate PR #2; 16:45 job succeeded |

## Result

**3 faults, 2 jobs, every job finished, 0 duplicate side effects.**

| Check | express | zod |
|---|---|---|
| Workflow reached a final state after recovery | yes (DBOS recovery attempts: 2) | yes (recovery attempts: 3) |
| Audit rows sharing a call key | 0 | 0 |
| Pushes: audit vs commits on the `warden/` branch | 0 / 0 | 1 / 1 (32cc3a0) |
| Pull requests opened | 0 | 1 (#7) |
| Comments on the Renovate PR | 0 | 2: the approval notice once (before the reboot, not repeated after it) and the result once |
| Approval rows | none | 1, approved once, resolved after a reboot |
| Agent steps across the restart | 8 then 9, no step repeated | not applicable (reboots fell outside the loop's edits) |

Checked from the production audit log and DBOS tables, and on GitHub (commits, pull requests and
comments by `warden-adra[bot]`). Both reboots appear in the VM's boot records (`last -x reboot`).

## Notes

- The approval notice went out 7 seconds before the second reboot. After the VM came back, the
  waiting job did not post it again: the notice is a recorded step, so recovery replays its result
  instead of re-running it.
- The CI wait after the first reboot is a durable wait (D-25 pattern): the job resumed waiting for
  the same commit's check suite instead of pushing again.
- About 30 seconds of API downtime per reboot and 33 seconds for the container restart (time until
  `/health` answered again).
- Cost: 43 + 37 model requests and two sandboxes; no test data, real repositories.
