# warden-demo-zod

A small validation layer built on Zod (signups, profiles, drafts, servers, firewall rules,
coupons, config, pricing, orders) used as a demo target for
[Warden](https://github.com/adityaxxz/warden)'s upgrade agent.

```bash
npm ci
npm test      # typecheck + tests
```

Dependency updates arrive through Renovate pull requests; CI runs `npm test` on every PR.
