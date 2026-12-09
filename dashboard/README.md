# Warden dashboard

Next.js (App Router, TypeScript, Tailwind) for `warden.adra.pw` (Checkpoint 3.7). It talks to
Warden's API with the session cookie only (D-35): server components forward the cookie, browser
calls use `credentials: "include"`. No tokens, keys or secrets live here.

```bash
npm ci
API_URL=http://localhost:8000 NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev   # API on :8000
npm run lint && npm run typecheck && npm run build
npm run test:e2e        # Playwright against e2e/fake-api.mjs (no real API needed)
```

Environment (Vercel): `API_URL` and `NEXT_PUBLIC_API_URL` = `https://api.warden.adra.pw`;
optional `NEXT_PUBLIC_GITHUB_APP_SLUG` (default `warden-adra`). None of them is a secret.
