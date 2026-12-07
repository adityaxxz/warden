# Spike: behaviour snapshots on zod and express (2026-12-07)

Question: do behaviour snapshots expose the breaks that compile and pass the visible tests, the
ones no live run has fixed (D-39)?

Method (`evals/spikes/behaviour_snapshot.py`):

1. Copy `demo-repos/<repo>` (no hidden tests), `npm ci` on the old version.
2. One Gemini 3.5 Flash-Lite request: from `package.json` and `src/` only, write a vitest file
   that calls every exported function, schema and route with varied inputs through a fixed
   `record()` helper Warden supplies. The model never sees the hidden tests or `breaks.json`.
3. Run the probes twice on the old version (no output differed between the two runs), bump the
   package, run the official codemod, run the probes again, list every probe whose output changed.

Requests: 3 (zod 1, express 2: the first express probe built every app at the top of the test).
About 15K tokens in total. Saved probes: `evals/spikes/probe-*.test.ts`.

## Result

Breaks still failing after the codemod, and whether a snapshot difference exposes them:

| Break | Exposed | Evidence (old -> new) |
|---|---|---|
| Z1 `.errors` removed | yes | `validateSignup` returned field errors -> throws `err.errors is not iterable` |
| Z2 custom message dropped (silent) | yes | `age: "x"`: "Age must be a number" -> "Invalid input: expected number, received string" |
| Z5 issue codes renamed | after Z1 | its probe reads `.errors` first, so it throws on Z1; a rerun after Z1 is fixed shows it |
| Z6 `.deepPartial()` removed | yes | module fails to load; every draft probe throws |
| Z8 Infinity rejected (silent) | yes | `parsePriceFilter({})` returned `{min: 0, max: Infinity}` -> throws |
| Z9 stricter UUID (silent) | yes | `loadSeedOrders()` returned 2 orders -> throws `invalid_format` uuid |
| E2 `req.param` removed | yes | `/search?q=shirt` returned 2 results -> `q: ""` and all 4 (the codemod's rewrite reads the wrong object) |
| E3 singular `accepts*` (silent at compile) | yes | `/greeting`, `/export` 200 -> 500 `req.acceptsLanguage is not a function` |
| E4 optional `/:x?` | yes | archive, reports routes throw `Unexpected ? at index 15` |
| E5 regex `/:id(\d+)` | yes | orders, invoices throw; old `/orders/abc` was a 404, recorded as the expected behaviour |
| E6 unnamed `*` | yes | files routes throw `Missing parameter name` |
| E8 query parser (silent) | yes | `/tickets?filter[status]=closed` returned 1 ticket -> all 3 |

11 of 12 exposed directly, the 12th on a rerun. That includes all the silent breaks no live run
has fixed (Z2, Z8, Z9, E3, E8).

Noise: express none. Zod: about half of its 28 changed probes are Zod 4's new default messages
or a different error shape. Rule to separate them, to be built: a change counts when the outcome
changed (success/failure, returned/threw, data) or the old message text appears in the app's
`src/`; library default messages appear nowhere in `src/`.

Side finding: the full express app (and run 17's output) fails to start on Express 5
(`/orders/:id([0-9]+)`). Hidden tests build one app per route file, which is how runs earned
partial credit; nothing in Warden checked that the app starts.

## Harness lessons (needed in a real design)

- One app module that throws at load hides everything: load each module separately and record
  the load failure.
- An app assembled from parts: build one app per part (a prompt rule), build setup values lazily,
  and attach errors thrown inside server callbacks to the probe that caused them, with a per-probe
  timeout.
- Probe quality varies by run: the first express probe built only the full app (1 finding).
