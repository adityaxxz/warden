# Demo repos

Source templates for the public repos Warden's upgrade agent works on. Each is a small TypeScript
project pinned to an old major version of one library, with code that uses APIs the next major
removed or changed (from the official migration guides).

| Folder | Public repo | Upgrade |
|---|---|---|
| `express-v4-app/` | `warden-demo-express` | Express 4 to 5 |
| `zod-v3-app/` | `warden-demo-zod` | Zod 3 to 4 |
| `lru-cache-v6-app/` | `warden-demo-lru-cache` | lru-cache 6 to 11 (D-09) |

The planted breaks, the hidden tests (less obvious call sites the visible tests do not touch) and a
reference fix live in `evals/hidden-tests/<folder>/`, never in the demo repo, so the agent cannot
read them. Verify a repo (no LLM, only npm downloads):

```bash
python evals/runner/demo_breaks.py express-v4-app --codemod --reference
```

It checks: old version green (typecheck, visible and hidden tests); after the Renovate-style bump
visible and hidden tests red with every planted break failing; the reference fix all green; and it
scores the codemod per break.

## Publishing a demo repo (developer)

1. Create a **public** GitHub repo with the name above, empty (no README, no license).
2. Copy the folder's contents (including `.github/`, `.gitignore`, `package-lock.json`) into a fresh
   clone, commit and push to `main`. Check the CI run is green.
3. Branch protection on `main` (Settings > Branches > Add rule, or a ruleset): require a pull request
   before merging, require status check `test` to pass, block force pushes. Warden's policy denies
   pushes to `main` too; this is the GitHub-side layer.
4. Install the **Renovate** GitHub App on this repo only. Merge Renovate's onboarding PR if it opens
   one (`renovate.json` is already there). Renovate then opens the single major-version PR, and CI on
   it goes red.
5. Install **warden-adra** on this repo only: GitHub > Settings > Developer settings > GitHub Apps >
   warden-adra > Install App > Only select repositories.
