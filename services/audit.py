from flask import has_request_context, request

from database import db
from models.governance import AuditLog, ActivityEvent


def _client_ip():
    if not has_request_context():
        return None
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.remote_addr or "")[:64] or None


def log_audit(workspace_id, actor_id, entity_type, entity_id, action, details=None):
    entry = AuditLog(
        workspace_id=workspace_id,
        actor_id=actor_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        details=(details or "")[:1000] or None,
        ip_address=_client_ip(),
    )
    db.session.add(entry)
    return entry


def log_activity(workspace_id, project_id, task_id, actor_id, action, summary):
    event = ActivityEvent(
        workspace_id=workspace_id,
        project_id=project_id,
        task_id=task_id,
        actor_id=actor_id,
        action=action,
        summary=summary[:400],
    )
    db.session.add(event)
    return event
