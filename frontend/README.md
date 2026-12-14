# GSTPilot frontend

Next.js (App Router) + TypeScript + Tailwind UI for the GSTPilot API (`../docs/API.md`).

## Run

```bash
npm install
npm run dev     # http://localhost:3000, talks to http://localhost:8001 by default
npm run lint
npm test        # money/date formatting checks (Node's built-in test runner)
NEXT_PUBLIC_API_URL=https://<api-host> npm run build && npm start
```

## Environment

| Variable | Required | Notes |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | for `next build` | Backend origin, inlined at build time. The build fails if it is missing; `next dev` falls back to `http://localhost:8001`. The API must allow this site's origin via CORS (and expose `Retry-After` for the 429 countdown). |

## Structure

```
src/app/                 routes: / (queue + upload), /invoices/[id], /reviews, /evals, /ops, /policy
src/components/          ServerGate (cold-start wake-up), UploadCard, InvoiceDetail and its
                         parts (ExtractedFields, ReviewPanel, AuditTimeline, ClauseDialog), ui.tsx
src/lib/api.ts           typed client: types mirror API.md, one fetch helper with timeout + ApiError
src/lib/useApi.ts        tiny load/reload hook; waits until ServerGate has seen /healthz
src/lib/format.ts        INR/USD/date formatting (decimal strings in, no float math)
```

All data is fetched in the browser: the API lives on another origin and sleeps on Render's free
tier, so the layout shows a "waking the server" state and retries `/healthz` with exponential
backoff (about 90 s) before pages load.

## Dependencies

- `next`, `react`, `react-dom`: the framework.
- `tailwindcss`, `@tailwindcss/turbopack`: styling, as scaffolded by `create-next-app`.
- `typescript`, `@types/*`, `eslint`, `eslint-config-next`: type checking and linting (dev only).

Nothing else: plain `fetch` + React state instead of a data library (a handful of GETs and
one POST), native `<dialog>` instead of a component library (focus trap and Esc built in), and
system fonts so no font request leaves the browser.
