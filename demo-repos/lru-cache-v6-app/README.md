# warden-demo-lru-cache

A small caching layer built on lru-cache (sessions, an HTTP response cache with a byte budget,
DNS records, feature flags, webhook dedupe, metrics and admin actions) used as a demo target for
[Warden](https://github.com/adityaxxz/warden)'s upgrade agent.

```bash
npm ci
npm test      # typecheck + tests
```

Dependency updates arrive through Renovate pull requests; CI runs `npm test` on every PR.
