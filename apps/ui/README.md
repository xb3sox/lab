# Lab UI

Dashboard shell for the lab: service health at a glance and monitor status.
Uses mock data only (`src/data`) and is **not** wired to the running stack.
Built with Vite + React 19 + TypeScript + Tailwind 4 and shadcn/ui (preset `base-nova`, Base UI primitives, lucide icons).

## Run

```bash
npm install
npm run dev
```

Dev server listens on the default Vite port, `http://localhost:5173`.

## Scripts

| Script | Command | Purpose |
| --- | --- | --- |
| `dev` | `vite` | Start the dev server on port 5173 |
| `build` | `tsc -b && vite build` | Typecheck and produce a production build |
| `lint` | `eslint .` | Lint all TS/TSX files |
| `typecheck` | `tsc -b` | Typecheck app, node config, and tests |
| `format` | `prettier --write "**/*.{ts,tsx}"` | Format source files |
| `test` | `playwright test` | Run the smoke test (spawns its own dev server on port 5174; set `CI=1` to force a fresh one) |

First test run needs a browser: `npx playwright install chromium`.

## Structure

| Path | Purpose |
| --- | --- |
| `src/components/ui` | Generated shadcn/ui primitives — do not hand-edit |
| `src/components` | App-level shared components |
| `src/features` | Feature folders (`metrics`, `monitors`) |
| `src/data` | Mock data and types |
| `src/lib/utils` | Re-export of `cn` for the `@/lib/utils` alias |
| `tests` | Playwright smoke tests |

## Theming

Colors, radius, and fonts are defined only as CSS variables under `:root` and `.dark` in `src/index.css`.
Never hardcode colors in components — reference the theme variables via Tailwind classes instead.
Dark mode is the `dark` class on `<html>`: toggle it with the header button or the `d` key.

## Adding components

```bash
npx shadcn@latest add <name>
```

Generated components are written into `src/components/ui`; import them from there.
