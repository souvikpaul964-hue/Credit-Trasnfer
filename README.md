# AI-Driven Academic Recovery & Credit Transfer

Research prototype decision-support system for academic recovery and credit
transfer. **Not an official credit approval system** — every output is advisory
and requires authorised academic review.

Production upgrade plan: `Credit_Production_Upgrade_Plan_EN.md`.

## Requirements

- Python 3.12 with `backend/.venv` (or `pip install -r backend/requirements.txt`)
- Node.js 18+ (frontend)

## Run

Two terminals — the API is served on **port 8001**, the UI on **port 5176**
(Vite proxies `/api` to `127.0.0.1:8001`).

### Fresh clone (no database, no accounts)

```powershell
git clone <repo-url> Credit; cd Credit
# backend (pinned, reproducible):
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
# frontend:
cd ..\frontend
npm ci
# start backend with a NEW empty database file, then the UI:
cd ..\backend
$env:ACADEMIC_DB_PATH = "$PWD\fresh.db"   # any fresh path; created automatically
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
# second terminal:
cd ..\frontend
$env:VITE_PROXY_TARGET = "http://127.0.0.1:8001"
npm run dev
```

Then open `http://localhost:5176` — a fresh install shows **First-Time
Setup** (institution + first administrator, entirely in the browser; no
BAT/Python/database steps and no default credentials). After setup the
normal login page appears on every later start. `Start-App.bat` is only an
optional Windows shortcut that starts the same two servers against the
staging DB; it is never required for account operations.

```powershell
# Terminal 1 — backend (API on http://127.0.0.1:8001)
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001

# Terminal 2 — frontend (UI on http://127.0.0.1:5176)
cd frontend
npm install
npm run dev
```

To point the frontend at a different API host, set
`VITE_PROXY_TARGET=http://127.0.0.1:<port>` before `npm run dev`.

## First-Time Setup & accounts (Phase 6)

On a fresh database the browser opens **First-Time Setup** (no default
credentials exist): create the first administrator + institution name there.
Setup is authorized by `ACADEMIC_SETUP_TOKEN` when configured, otherwise by
a loopback connection only, and closes permanently after provisioning.
Afterwards: students self-register in the browser; admins manage all
accounts (create faculty/admins, approver permission, activate/deactivate,
password reset, session revocation, audit history) at **User Accounts**, and
every user changes their own password at **My Account**. The CLI
(`python -m app.provision_admin`, `--force` to reset) remains as emergency
recovery only. See `docs/PRODUCTION_RUNBOOK.md` §2b.

## Sign in (Phase 2)

There is **no fixed default admin password**. A fresh installation
provisions its administrator explicitly (hidden password prompt, or via
`ACADEMIC_ADMIN_PASSWORD` for scripted setups):

```powershell
cd backend
# interactive (password typed hidden, confirmed twice)
.\.venv\Scripts\python.exe -m app.provision_admin --username admin

# non-interactive
$env:ACADEMIC_ADMIN_PASSWORD = '<strong-password>'
.\.venv\Scripts\python.exe -m app.provision_admin --username admin --full-name "Administrator"
# reset an existing account's password with --force
```

Create student/faculty accounts as admin, e.g.:

```powershell
# login (cookie session) — see CSRF note below for raw API writes
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8001/api/auth/login `
  -ContentType application/json -Headers @{ "X-Requested-With" = "XMLHttpRequest" } `
  -Body '{"username":"admin","password":"<your-password>"}'
# then POST /api/auth/users {"username":"student1","password":"...","role":"student"}
```

Environment variables:

| Variable | Effect |
| -------- | ------ |
| `ACADEMIC_ADMIN_PASSWORD` | password used by `python -m app.provision_admin` (never read as a login default) |
| `ACADEMIC_COOKIE_SECURE` | set to `1` to send the session cookie only over HTTPS |
| `ACADEMIC_ALLOW_CASE_PURGE` | gates permanent case deletion (default on) |

Session security (Phase 2):

- Login sets an **HttpOnly cookie**; the browser session is cleared on
  logout and invalid server-side.
- Every cookie-authenticated **write** (POST/PATCH/DELETE) must send the
  header `X-Requested-With: XMLHttpRequest` — cross-site form posts cannot
  set it, so CSRF attempts are rejected with `403`. The frontend `api`
  client adds it automatically; Bearer-token API callers are unaffected.

Roles are enforced server-side on every case-data route:

| Role     | Access                                                        |
| -------- | ------------------------------------------------------------- |
| student  | cases they own (`user_id`), submit/resubmit their application |
| faculty  | cases assigned to them; request corrections; Faculty Workspace |
| admin    | everything, plus settings/policies/evaluation, user & data admin |

Phase 3 adds an **explicit approver permission** (`users.can_approve`) on top
of the role: only a granted user can publish a final decision
(`POST /api/decisions/case/{id}`) — an admin/faculty role alone never grants
publication authority. Approval freezes a snapshot (decision + recognized
credits + report payload) that later analysis/evidence changes can never
alter; `GET /api/reports/case/{id}/final/pdf` renders the final report from
that snapshot.

Application lifecycle: `draft → submitted → action_required (correction) →
submitted (resubmit)`. Every transition appends to the **append-only**
`case_events` history; every submit stores an immutable snapshot in
`case_submissions`.

## Tests

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest --tb=no -q
```

Tests always run against an isolated temp database — the working database
`backend/academic_recovery.db` (and its backups) is never touched.

Expected result (Phase 4/5 verified baseline): **921 passed, 1 skipped**
(~280s). The single skip is a pre-existing conditional guard (curriculum
versions not imported in that run). Browser rehearsal:
`node frontend/e2e/phase5_rehearsal.mjs` (isolated rehearsal DB; see
`docs/PRODUCTION_RUNBOOK.md` §8).

Frontend type-check/build:

```powershell
cd frontend
npm run build
```

## Layout

```
backend/   FastAPI app (app/routers, app/engines, app/services), tests/
frontend/  React + Vite + Tailwind UI (src/pages, src/lib/api.ts)
```

## Final architecture & status (Phases 1–5 complete)

- **Stack:** React/TypeScript/Vite UI (5176) → FastAPI/SQLite API (8001).
  Canonical academic computation lives in backend services/engines only —
  the frontend contains no decision logic (guest preview is backend-served).
- **Convergence:** one classifier (`classify_transfer_subject`), one
  grade-tier source (`case_grade_state`), one ephemeral matcher
  (registered + guest), curriculum-aware plan for full Analysis.
- **Equations:** Eq.1 workload, Eq.2 semantic (method-labelled, never
  loads SBERT on dashboard reads), Eq.3 weighted coverage (reviewer-resolved
  only), Eq.4 gap, Eq.5 strict multi-factor equivalence, Eq.6 competency
  gaps, Eq.7 recovery priority — consumers traced in
  `docs/PROJECT_NOVELTY_AND_MISTAKE_AUDIT.md` §13–14.
- **Governance:** DB-id curriculum pinning per case, versioned settings +
  policy fingerprints on every analysis (stale results become unavailable,
  never silently reused), SGPA unavailable until an authorized admin
  establishes the grading scale, `min_grade` semantics explicitly
  unsupported until institutionally defined.
- **Provenance:** 2023 detailed syllabus is university-provided; 2026
  detailed syllabus is AI-reconstructed **provisional** — never presented
  as official. Imported structure (2023–2026) comes from official PDFs.
- **Readiness:** local research demo **GO**; anonymized staging
  **CONDITIONAL GO**; Brainware pilot **CONDITIONAL** (institutional
  approvals in `docs/PRODUCTION_RUNBOOK.md` §9 outstanding); public
  production **NO-GO**. Operations (startup, backup/restore, rollback,
  config) are documented in `docs/PRODUCTION_RUNBOOK.md` — read it before
  deploying. Reproducible installs: `backend/requirements.lock` (pip) and
  `frontend/package-lock.json` (npm; audit-clean at closure).

## Data & safety notes

- Working DB: `staging/staging_academic.db` is the permanent local default
  in `backend/app/database.py` (admin + real case data live there; UI port
  5176, API port 8001). Set `ACADEMIC_DB_PATH` to override — e.g. to
  `backend/academic_recovery.db`, the preserved pre-staging working DB
  (SQLite; additive migrations run automatically at startup).
- Destructive case purge is separately gated by `ACADEMIC_ALLOW_CASE_PURGE`
  (default on) and requires typing the exact case code.
- Brainware University curriculum fixtures imported from official PDFs are
  illustrative; policy rules marked `is_illustrative_demo` are pending
  institutional confirmation.
