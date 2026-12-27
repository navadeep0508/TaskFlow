"""Optional Cloud Firestore (Standard edition, free Spark tier) sync adapter.

TaskFlow's primary relational store remains SQLAlchemy (35 tables, SQLite/PostgreSQL).
When Firebase credentials are configured, this module lets the backend mirror workspace
documents into Cloud Firestore (free Spark plan: 1 GiB storage, 50K reads/day, 20K writes/day).
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime
from typing import Any

logger = logging.getLogger(__name__)

_BATCH_LIMIT = 450  # Stay safely under Firestore's 500-write batch limit


def is_firestore_configured(config: dict[str, Any] | None = None) -> bool:
    """Return True when Firebase Firestore is enabled and credentials are present.

    Credentials can be provided either as a file path (GOOGLE_APPLICATION_CREDENTIALS)
    or as a raw service-account JSON string (FIREBASE_SERVICE_ACCOUNT_JSON).
    """
    enabled = (
        bool(config.get("FIREBASE_ENABLED"))
        if config is not None
        else os.getenv("FIREBASE_ENABLED", "0") == "1"
    )
    if not enabled:
        return False
    project_id = (
        (config.get("FIREBASE_PROJECT_ID") or "")
        if config is not None
        else os.getenv("FIREBASE_PROJECT_ID", "")
    ).strip()
    if not project_id:
        return False
    creds_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    service_account_json = (
        (config.get("FIREBASE_SERVICE_ACCOUNT_JSON") or "")
        if config is not None
        else os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "")
    ).strip()
    if service_account_json:
        return True
    if creds_path:
        return os.path.isfile(creds_path)
    return False


def get_firestore_client(config: dict[str, Any] | None = None):
    """Initialize and return a Firestore client using firebase-admin.

    Supports two credential sources:
    - FIREBASE_SERVICE_ACCOUNT_JSON: raw service-account JSON string (preferred on Vercel)
    - GOOGLE_APPLICATION_CREDENTIALS: file path to a service-account key JSON
    """
    if not is_firestore_configured(config):
        raise RuntimeError(
            "Firebase Firestore is not configured. Set FIREBASE_ENABLED=1, "
            "FIREBASE_PROJECT_ID, and FIREBASE_SERVICE_ACCOUNT_JSON "
            "(or GOOGLE_APPLICATION_CREDENTIALS)."
        )
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore
    except ImportError as exc:
        raise RuntimeError(
            "firebase-admin is not installed. Run: pip install firebase-admin"
        ) from exc

    project_id = (
        (config.get("FIREBASE_PROJECT_ID") or "")
        if config is not None
        else os.getenv("FIREBASE_PROJECT_ID", "")
    ).strip()
    service_account_json = (
        (config.get("FIREBASE_SERVICE_ACCOUNT_JSON") or "")
        if config is not None
        else os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "")
    ).strip()
    creds_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()

    if not firebase_admin._apps:
        if service_account_json:
            import json

            service_account_info = json.loads(service_account_json)
            cred = credentials.Certificate(service_account_info)
            firebase_admin.initialize_app(cred, {"projectId": project_id})
        elif creds_path:
            cred = credentials.Certificate(creds_path)
            firebase_admin.initialize_app(cred, {"projectId": project_id})
        else:
            firebase_admin.initialize_app(options={"projectId": project_id})

    database_id = (
        (config.get("FIREBASE_DATABASE_ID") or "(default)")
        if config is not None
        else os.getenv("FIREBASE_DATABASE_ID", "(default)")
    )
    if database_id and database_id != "(default)":
        return firestore.client(database_id=database_id)
    return firestore.client()


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def sync_workspace_to_firestore(workspace_id: int, config: dict[str, Any] | None = None) -> dict[str, int]:
    """Mirror a workspace's core records into Firestore Standard edition."""
    from models.agile import TimeEntry
    from models.project import Project
    from models.task import Task
    from models.workspace import Workspace

    workspace = Workspace.query.get(workspace_id)
    if workspace is None:
        raise ValueError(f"Workspace {workspace_id} not found.")

    client = get_firestore_client(config)
    ws_ref = client.collection("workspaces").document(str(workspace.id))
    member_ids = [str(m.user_id) for m in workspace.memberships]

    writes: list[tuple[Any, dict[str, Any]]] = [
        (
            ws_ref,
            {
                "name": workspace.name,
                "slug": workspace.slug,
                "owner_id": str(workspace.owner_id),
                "member_ids": member_ids,
                "updated_at": _iso(workspace.updated_at),
            },
        )
    ]

    projects = Project.query.filter_by(workspace_id=workspace.id).all()
    for p in projects:
        writes.append(
            (
                ws_ref.collection("projects").document(str(p.id)),
                {
                    "title": p.title,
                    "key": p.key,
                    "status": p.status,
                    "priority": p.priority,
                    "visibility": p.visibility,
                    "owner_id": str(p.created_by) if getattr(p, "created_by", None) else str(workspace.owner_id),
                    "start_date": _iso(p.start_date),
                    "due_date": _iso(p.due_date),
                },
            )
        )

    tasks = Task.query.filter_by(workspace_id=workspace.id, archived_at=None).all()
    for t in tasks:
        assignee_ids = [str(a.id) for a in t.assignees] if getattr(t, "assignees", None) else []
        if not assignee_ids and getattr(t, "assigned_to", None):
            assignee_ids = [str(t.assigned_to)]
        writes.append(
            (
                ws_ref.collection("tasks").document(str(t.id)),
                {
                    "project_id": str(t.project_id),
                    "title": t.title,
                    "status": t.status,
                    "priority": t.priority,
                    "assignee_ids": assignee_ids,
                    "due_date": _iso(t.due_date),
                    "estimate_hours": float(t.estimate_hours or 0),
                },
            )
        )

    entries = TimeEntry.query.filter_by(workspace_id=workspace.id).limit(500).all()
    for e in entries:
        writes.append(
            (
                ws_ref.collection("time_entries").document(str(e.id)),
                {
                    "user_id": str(e.user_id),
                    "project_id": str(e.project_id) if e.project_id else "",
                    "task_id": str(e.task_id) if e.task_id else "",
                    "duration_minutes": float(e.duration_minutes or 0),
                    "started_at": _iso(e.started_at),
                },
            )
        )

    for i in range(0, len(writes), _BATCH_LIMIT):
        batch = client.batch()
        for ref, data in writes[i : i + _BATCH_LIMIT]:
            batch.set(ref, data, merge=True)
        batch.commit()

    return {
        "workspaces": 1,
        "projects": len(projects),
        "tasks": len(tasks),
        "time_entries": len(entries),
        "total_writes": len(writes),
    }
