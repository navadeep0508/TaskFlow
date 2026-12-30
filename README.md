# TaskFlow

A calm, structured project tracking and workspace platform built with **Flask**, **SQLAlchemy** (35 relational tables, 174 routes), a custom **Crisp Slate & Cobalt** design system, **NVIDIA NIM / OpenRouter AI planning**, and server-side **Firebase Cloud Firestore (free Spark plan)** integration.

**Live Production URL:** [https://taskflow-rouge-omega.vercel.app/](https://taskflow-rouge-omega.vercel.app/)

## Screenshots

| Landing | Dashboard |
| --- | --- |
| ![TaskFlow landing page](docs/screenshots/landing.png) | ![TaskFlow dashboard](docs/screenshots/dashboard.png) |

| Project Overview | Kanban Board |
| --- | --- |
| ![Core Platform overview](docs/screenshots/project-overview.png) | ![Core Platform board](docs/screenshots/board.png) |

| Task Drawer | Reports |
| --- | --- |
| ![Task details drawer](docs/screenshots/board-drawer.png) | ![Workspace reports](docs/screenshots/reports.png) |

| Workflows | AI Planning Assistant |
| --- | --- |
| ![Custom workflows](docs/screenshots/workflows.png) | ![AI planning assistant](docs/screenshots/ai-planner.png) |

## Features

- **Multi-workspace architecture** with workspace switching, invitations, teams, and role-based access control (`owner`, `admin`, `project_manager`, `team_lead`, `member`, `guest`).
- **Five project views** over the same tasks: Kanban board (drag-and-drop), list, table, calendar, and timeline.
- **Planning & execution**: sprints, backlog, milestones, quarterly roadmap, goals, subtasks, dependencies, comments, and attachments.
- **Time tracking & capacity**: manual time entries, live timer, workload utilization, and project completion reports.
- **Governance & API**: custom workflows, permission matrix, audit logs, personal API tokens, and REST endpoints under `/api/`.
- **Convenience routes**: auth-guarded shortcuts for `/board`, `/time-tracking`, `/settings`, `/admin`, and `/tasks`.
- **AI Planning Assistant (`/ai`)**: generates structured multi-task project plans, milestones, sprints, risk summaries, and workspace Q&A using **NVIDIA NIM** (`nvidia/nemotron-3.5-super-vl-120b-a12b`) or **OpenRouter**.
- **Firebase Cloud Firestore (Spark free tier)**: server-side Firebase Admin SDK integration (`services/firebase_db.py`), locked-down security rules (`firestore.rules`), composite indexes (`firestore.indexes.json`), `/healthz` status reporting, and `flask sync-firestore` CLI command.

## Quick Start

### 1. Install dependencies

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure environment

Create `.env` (already git-ignored; see `.env.example`):

```env
SECRET_KEY=replace-with-a-random-32-char-secret
FLASK_ENV=development
AUTO_CREATE_DB=1
PORT=5055

# Optional: AI Planning Assistant (NVIDIA NIM or OpenRouter)
AI_PROVIDER=nvidia
NVIDIA_API_KEY=your-nvidia-api-key
AI_MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b
AI_BASE_URL=https://integrate.api.nvidia.com/v1
AI_TIMEOUT_SECONDS=60
```

### 3. Initialize database and admin user

```bash
flask init-db
flask create-admin --email admin@example.com --password "YourStrongPassword123!" --name "Alex Rivera"
```

### 4. Run locally

```bash
python app.py
```

Open `http://127.0.0.1:5055` (or the `PORT` you configured).

## Firebase Cloud Firestore (Free Spark Tier)

TaskFlow connects to **Cloud Firestore (Standard edition)** strictly server-side via the **Firebase Admin SDK** (`firebase-admin`). Browsers never access Firestore directly, and `firestore.rules` enforce strict access control.

Configure either a raw service-account JSON string (recommended for Vercel) or a local key file path:

```env
FIREBASE_ENABLED=1
FIREBASE_PROJECT_ID=taskflow-nav-202612
FIREBASE_DATABASE_ID=(default)
# Preferred on Vercel:
# FIREBASE_SERVICE_ACCOUNT_JSON={"type":"service_account",...}
# Or local file path:
GOOGLE_APPLICATION_CREDENTIALS=instance/firebase-service-account.json
```

Deploy rules and indexes:

```bash
npx firebase-tools deploy --only firestore
```

Sync workspaces from Python:

```bash
flask sync-firestore
```

Check runtime connectivity at `/healthz`:

```json
{"database":"ok","firebase":"ok","status":"ok"}
```

## Vercel Deployment

TaskFlow deploys to Vercel via `vercel.json` (which bundles `templates/**`) and `api/index.py`.

Set these environment variables in Vercel (**Production** & **Preview**):
- `SECRET_KEY` (32+ char random string)
- `FLASK_ENV=production`
- `AUTO_CREATE_DB=1`
- `AI_PROVIDER`, `NVIDIA_API_KEY` (or `OPENROUTER_API_KEY`), `AI_MODEL`, `AI_BASE_URL`, `AI_TIMEOUT_SECONDS`
- `FIREBASE_ENABLED=1`, `FIREBASE_PROJECT_ID`, `FIREBASE_DATABASE_ID`, `FIREBASE_SERVICE_ACCOUNT_JSON`

> **Note:** Without a shared `DATABASE_URL` (e.g. PostgreSQL), SQLAlchemy uses per-container `/tmp/taskflow.db` on Vercel serverless functions while Firebase Admin runs server-side. Configure `DATABASE_URL` for persistent cross-instance relational storage.

## Architecture

- `app.py` — Flask app factory, Firebase Admin startup initialization, security headers (strict CSP), error handlers, `/healthz`, and CLI commands.
- `models/` — 35 SQLAlchemy tables across `user`, `workspace`, `project`, `task`, `agile`, and `governance`.
- `routes/` — 14 blueprints covering 174 web and REST API routes.
- `services/` — business logic for permissions, workflows, planning, reporting, time tracking, search, AI (`services/ai_service.py`), and Firebase Firestore (`services/firebase_db.py`).
- `templates/` — 42 Jinja2 templates with shared layouts, macros, and a 16px SVG line icon sprite.
- `static/css/app.css` — custom **Crisp Slate & Cobalt** design system (`#f8fafc` stone-white, `#0f172a` slate ink, `#2563eb` cobalt accent) on a 4px spacing grid, sentence-case typography, tabular figures, and zero external font/asset dependencies.
- `static/js/app.js` — CSP-safe vanilla JS for the task drawer, drag-and-drop board, dialogs, notifications, and AI planner preview.

## Verification

- **Live deployment (`https://taskflow-rouge-omega.vercel.app/`):**
  - `GET /healthz` returns `200 OK` with `{"database":"ok","firebase":"ok","status":"ok"}`.
  - Public routes (`/`, `/login`, `/register`, `/forgot-password`) and custom `404` error handling verified with `0` console errors and `0` client-side Firebase requests.
  - Convenience routes (`/board`, `/time-tracking`, `/settings`, `/admin`, `/tasks`) verified to redirect cleanly when unauthenticated and authenticated.
  - Authenticated walkthrough verified `/dashboard`, `/projects`, `/board`, `/time-tracking`, `/settings`, `/admin`, `/tasks`, `/reports`, `/workload`, `/notifications`, `/search`, `/profile`, and `/ai` (including `POST /ai/plan/generate`, `POST /ai/plan/save`, and `POST /ai/ask`).
- **Firestore:** `firestore.rules` and `firestore.indexes.json` compiled and deployed to project `taskflow-nav-202612`.
