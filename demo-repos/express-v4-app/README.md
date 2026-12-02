# warden-demo-express

A small Express API (items, search, users, reports, orders, files, tickets, feedback) used as a
demo target for [Warden](https://github.com/adityaxxz/warden)'s upgrade agent.

```bash
npm ci
npm test      # typecheck + tests
```

Dependency updates arrive through Renovate pull requests; CI runs `npm test` on every PR.
