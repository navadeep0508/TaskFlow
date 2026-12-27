"""Legacy /api/tasks endpoints kept for backward compatibility. Prefer /api/v1."""

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from database import db
from models.governance import Notification
from models.task import Task
from services.permissions import api_permission_required, can_transition_task
from services.project_service import accessible_project_ids
from services.task_service import TaskError, query_tasks, transition_task
from utils.parsing import to_int

api_task_bp = Blueprint("api_task", __name__, url_prefix="/api/tasks")


def _serialize_task(task):
    return {
        "id": task.id,
        "identifier": task.identifier,
        "title": task.title,
        "description": task.description,
        "status": task.status,
        "status_category": task.status_category,
        "priority": task.priority,
        "project_id": task.project_id,
        "assigned_to": task.assigned_to,
        "assignees": [a.id for a in task.assignees],
        "due_date": task.due_date.isoformat() if task.due_date else None,
        "story_points": task.story_points,
        "estimate_hours": task.estimate_hours,
        "watchers": [u.id for u in task.watchers],
        "dependencies": [dep.id for dep in task.dependencies],
    }


@api_task_bp.route("", methods=["GET"])
@login_required
@api_permission_required("api.access")
def list_tasks():
    from flask import g

    scope = accessible_project_ids(g.workspace, current_user, g.membership)
    filters = {
        "q": request.args.get("q", "").strip(),
        "status": request.args.get("status", "").strip(),
        "project_id": request.args.get("project_id", "").strip(),
        "assignee_id": request.args.get("assignee_id", "").strip(),
        "priority": request.args.get("priority", "").strip(),
        "archived": request.args.get("archived", ""),
        "sort_by": request.args.get("sort_by", "updated_at"),
        "order": request.args.get("order", "desc"),
    }
    page = max(1, request.args.get("page", default=1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", default=20, type=int)))
    query = query_tasks(g.workspace.id, filters, accessible_project_ids=scope)
    pagination = query.paginate(page=page, per_page=per_page, error_out=False)
    return jsonify({
        "items": [_serialize_task(task) for task in pagination.items],
        "page": pagination.page,
        "per_page": pagination.per_page,
        "total": pagination.total,
        "pages": pagination.pages,
    })


@api_task_bp.route("/<int:task_id>/transition", methods=["POST"])
@login_required
@api_permission_required("task.transition")
def transition(task_id):
    from flask import g

    task = Task.query.filter_by(id=task_id, workspace_id=g.workspace.id).first()
    if task is None:
        return jsonify({"error": {"code": "not_found", "message": "Task not found."}}), 404
    if not can_transition_task(task):
        return jsonify({"error": {"code": "forbidden", "message": "You cannot change this task status."}}), 403
    payload = request.get_json(silent=True) or {}
    new_status = payload.get("status")
    if not new_status:
        return jsonify({"error": {"code": "validation_error", "message": "status is required"}}), 400
    try:
        transition_task(task, current_user, new_status)
    except TaskError as exc:
        db.session.rollback()
        return jsonify({"error": {"code": "transition_not_allowed", "message": str(exc)}}), 400
    return jsonify(_serialize_task(task))


@api_task_bp.route("/notifications", methods=["GET"])
@login_required
@api_permission_required("api.access")
def list_notifications():
    items = (
        Notification.query.filter_by(user_id=current_user.id)
        .order_by(Notification.created_at.desc())
        .limit(100)
        .all()
    )
    return jsonify([
        {
            "id": item.id,
            "title": item.title,
            "message": item.message,
            "is_read": item.is_read,
            "created_at": item.created_at.isoformat(),
        }
        for item in items
    ])


@api_task_bp.route("/notifications/<int:notification_id>/ack", methods=["POST"])
@login_required
@api_permission_required("api.access")
def ack_notification(notification_id):
    from models.base import utcnow

    notification = Notification.query.filter_by(id=notification_id, user_id=current_user.id).first()
    if notification is None:
        return jsonify({"error": {"code": "not_found", "message": "Notification not found."}}), 404
    notification.is_read = True
    notification.read_at = utcnow()
    db.session.commit()
    return jsonify({"ok": True})
