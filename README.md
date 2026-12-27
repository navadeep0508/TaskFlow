# TaskFlow

A calm, structured project tracking and workspace platform built with **Flask**, **SQLAlchemy** (35 relational tables, 169 routes), a custom **paper-and-moss design system**, and optional **Firebase Cloud Firestore (free Spark plan)** mirroring.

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

## Features

- **Multi-workspace architecture** with workspace switching, invitations, teams, and role-based access control (`owner`, `admin`, `project_manager`, `team_lead`, `member`, `guest`).
- **Five project views** over the same tasks: Kanban board (drag-and-drop), list, table, calendar, and timeline.
- **Planning & execution**: sprints, backlog, milestones, quarterly roadmap, goals, subtasks, dependencies, comments, and attachments.
- **Time tracking & capacity**: manual time entries, live timer, workload utilization, and project completion reports.
- **Governance & API**: custom workflows, permission matrix, audit logs, personal API tokens, and REST endpoints under `/api/`.
- **Optional planning assistant**: draft structured project plans when `OPENROUTER_API_KEY` is configured.
- **Firebase Cloud Firestore (Spark free tier)**: batch-safe mirror adapter (`services/firebase_db.py`), security rules (`firestore.rules`), composite indexes (`firestore.indexes.json`), and `flask sync-firestore` CLI command.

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

Create `.env` (already git-ignored):

```env
SECRET_KEY=replace-with-a-random-32-char-secret
FLASK_ENV=development
AUTO_CREATE_DB=1
PORT=5055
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

TaskFlow uses **SQLAlchemy** (`SQLite` or `PostgreSQL`) as its primary relational store and mirrors workspace records to **Cloud Firestore (Standard edition)** when configured:

```env
FIREBASE_ENABLED=1
FIREBASE_PROJECT_ID=your-firebase-project-id
FIREBASE_DATABASE_ID=(default)
GOOGLE_APPLICATION_CREDENTIALS=instance/firebase-service-account.json
```

Deploy rules and indexes:

```bash
npx firebase-tools deploy --only firestore
```

Sync workspaces from Python:

```bash
pip install firebase-admin
flask sync-firestore
```

## Architecture

- `app.py` — Flask app factory, security headers (strict CSP), error handlers, CLI commands.
- `models/` — 35 SQLAlchemy tables across `user`, `workspace`, `project`, `task`, `agile`, and `governance`.
- `routes/` — 14 blueprints covering 169 web and REST API routes.
- `services/` — business logic for permissions, workflows, planning, reporting, time tracking, search, AI, and Firebase Firestore sync.
- `templates/` — 42 Jinja2 templates with shared layouts, macros, and a 16px SVG line icon sprite.
- `static/css/app.css` — custom paper/ink/moss design system on a 4px spacing grid, sentence-case typography, tabular figures, and zero external font/asset dependencies.
- `static/js/app.js` — CSP-safe vanilla JS for the task drawer, drag-and-drop board, dialogs, notifications, and AI planner preview.

## Verification

- All **42** templates parse with zero missing files.
- **37** screens (6 public + 31 authenticated) verified end to end in a live browser with **0 console errors** and **0 failed network requests**.
- Interactive flows tested: sign-in, workspace navigation, project views, slide-over task drawer, and creating tasks via the modal (`CORE-7`).
- Firestore rules (`firestore.rules`) and indexes (`firestore.indexes.json`) compiled and deployed to project `taskflow-nav-202612`.
