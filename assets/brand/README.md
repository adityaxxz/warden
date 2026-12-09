# Warden brand assets

Logo option B, "The gate", chosen on 2026-12-09. The gate is the policy gate every agent action passes through; the amber dot is the agent waiting at the gate, the "ask" state that also marks "needs approval" across the dashboard.

## Files

| File | Use |
|---|---|
| `warden-logo.svg` | Full logo (mark + WARDEN) on light backgrounds |
| `warden-logo-dark.svg` | Full logo on dark backgrounds (`#111827` sidebar) |
| `warden-mark.svg` | Mark alone, light backgrounds, 24 px and up |
| `warden-mark-dark.svg` | Mark alone, dark backgrounds |
| `warden-mark-small.svg` | Mark with thicker strokes, for 16 px |
| `warden-icon-full-bleed.svg` | Square, no rounded corners, gate inside the safe zone: app icons that apply their own mask |
| `favicon.ico` | 16, 32 and 48 px |
| `png/` | PNG exports: marks at 16 to 512 px, `apple-icon.png` (180), maskable 512, logos at 4x |

The wordmark in the SVG logos is outlined (Space Grotesk SemiBold, tracked 0.14em), so it renders the same without the font installed.

## Colors

| Role | Hex |
|---|---|
| Tile, light backgrounds | `#0E7490` |
| Tile, dark backgrounds | `#0891B2` |
| Gate | `#FFFFFF` |
| Dot (the "ask" state) | `#FCD34D` |
| Wordmark on light | `#111827` |
| Wordmark on dark | `#FFFFFF` |

## Rules

- Keep clear space around the logo of at least half the mark's width.
- Don't recolor the dot, stretch the logo, or set the wordmark in another font.
- Smallest sizes: full logo 20 px tall; mark 16 px (use `warden-mark-small.svg` there).

## In the dashboard

`dashboard/components/Logo.tsx` draws the same mark inline (`<Logo />` on light, `<Logo light />` on the dark sidebar, `<LogoMark />` for the mark alone). Next.js picks up `dashboard/app/icon.svg`, `dashboard/app/apple-icon.png` and `dashboard/app/favicon.ico` automatically.
