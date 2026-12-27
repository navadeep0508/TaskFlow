"""Versioned REST API: /api/v1. Session cookies (with CSRF header) or Bearer API tokens."""

from datetime import timedelta

from flask import Blueprint, g, jsonify, request, url_for
from flask_login import current_user, login_required

from database import db
from models.agile import Sprint, TimeEntry
from models.base import utcnow
from models.governance import Notification
from models.project import Goal, Milestone, Project
from models.task import Label, Task, TaskComment
from models.user import User
from models.workspace import Workspace, WorkspaceMembership
from services.permissions import (
    api_permission_required,
    can_access_project,
    can_delete_task,
    can_edit_comment,
    can_edit_task,
    can_manage_project,
    can_transition_task,
    has_permission,
)
from services.planning_service import (
    PlanningError,
    complete_sprint,
    create_milestone,
    create_sprint,
    delete_milestone,
    start_sprint,
    update_milestone,
    update_sprint,
)
from services.project_service import (
    ProjectError,
    accessible_project_ids,
    create_project,
    delete_project,
    update_project,
)
from services.reporting_service import reports_overview, workload_report
from services.search_service import search_workspace
from services.serializers import (
    goal_to_dict,
    milestone_to_dict,
    notification_to_dict,
    project_to_dict,
    sprint_to_dict,
    task_to_dict,
    time_entry_to_dict,
    workspace_to_dict,
)
from services.task_service import (
    TaskError,
    add_comment,
    add_dependency,
    create_task,
    delete_task,
    remove_dependency,
    transition_task,
    update_task,
)
from services.time_service import TimeError, add_manual_entry, delete_entry, start_timer, stop_timer, time_entries_query, update_entry
from utils.parsing import parse_date_range, to_int

api_bp = Blueprint("api", __name__, url_prefix="/api/v1")


class ApiError(Exception):
    def __init__(self, message, status=400, code="bad_request", fields=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.fields = fields


@api_bp.errorhandler(ApiError)
def handle_api_error(error):
    payload = {"error": {"code": error.code, "message": error.message}}
    if error.fields:
        payload["error"]["fields"] = error.fields
    return jsonify(payload), error.status


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("Send a JSON object body.", 400, "invalid_json")
    return data


def _meta(query, page, per_page):
    total = query.order_by(None).count()
    return {
        "page": page,
        "per_page": per_page,
        "total": total,
        "pages": (total + per_page - 1) // per_page if per_page else 0,
    }


def _get_project(project_id, write=False, manage=False):
    project = Project.query.filter_by(id=project_id, workspace_id=g.workspace.id).first()
    if project is None:
        raise ApiError("Project not found.", 404, "not_found")
    if not can_access_project(project, write=write):
        raise ApiError("You do not have access to this project.", 403, "forbidden")
    if manage and not can_manage_project(project):
        raise ApiError("You cannot manage this project.", 403, "forbidden")
    return project


def _get_task(task_id):
    task = Task.query.filter_by(id=task_id, workspace_id=g.workspace.id).first()
    if task is None:
        raise ApiError("Task not found.", 404, "not_found")
    if not can_access_project(task.project):
        raise ApiError("You do not have access to this task.", 403, "forbidden")
    return task


@api_bp.route("/me")
@login_required
def me():
    memberships = [
        {"workspace_id": m.workspace_id, "workspace_name": m.workspace.name, "role": m.role}
        for m in g.workspaces
    ]
    return jsonify({"data": {
        "id": current_user.id,
        "name": current_user.name,
        "email": current_user.email,
        "workspaces": memberships,
        "current_workspace_id": g.workspace.id if g.workspace else None,
        "current_role": g.membership.role if g.membership else None,
    }})


@api_bp.route("/workspaces")
@login_required
def workspaces():
    return jsonify({"data": [
        workspace_to_dict(m.workspace, m) for m in g.workspaces
    ]})


@api_bp.route("/workspaces/<int:workspace_id>")
@login_required
def workspace_detail(workspace_id):
    membership = next((m for m in g.workspaces if m.workspace_id == workspace_id), None)
    if membership is None:
        raise ApiError("Workspace not found.", 404, "not_found")
    return jsonify({"data": workspace_to_dict(membership.workspace, membership)})


# -------------------------------------------------------------------- projects

@api_bp.route("/projects", methods=["GET"])
@login_required
@api_permission_required("api.access")
def list_projects():
    scope = accessible_project_ids(g.workspace, current_user, g.membership)
    query = Project.query.filter(Project.workspace_id == g.workspace.id)
    if scope is not None:
        query = query.filter(Project.id.in_(scope)) if scope else query.filter(db.false())
    q = request.args.get("q", "").strip()
    if q:
        pattern = f"%{q}%"
        query = query.filter(db.or_(Project.title.ilike(pattern), Project.key.ilike(pattern)))
    status = request.args.get("status", "").strip()
    if status:
        query = query.filter(Project.status == status)
    else:
        query = query.filter(Project.status != "archived")
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", 25, type=int)))
    pagination = query.order_by(Project.updated_at.desc()).paginate(page=page, per_page=per_page, error_out=False)
    return jsonify({
        "data": [project_to_dict(p) for p in pagination.items],
        "meta": {"page": pagination.page, "per_page": pagination.per_page, "total": pagination.total, "pages": pagination.pages},
    })


@api_bp.route("/projects", methods=["POST"])
@login_required
@api_permission_required("project.create")
def create_project_api():
    data = _body()
    try:
        project = create_project(g.workspace, data, current_user)
    except (ProjectError, ValueError) as exc:
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": project_to_dict(project)}), 201


@api_bp.route("/projects/<int:project_id>", methods=["GET"])
@login_required
@api_permission_required("api.access")
def get_project_api(project_id):
    project = _get_project(project_id)
    data = project_to_dict(project)
    data["milestones"] = [milestone_to_dict(m) for m in project.milestones]
    data["sprints"] = [sprint_to_dict(s) for s in project.sprints]
    data["goals"] = [goal_to_dict(goal) for goal in project.goals]
    return jsonify({"data": data})


@api_bp.route("/projects/<int:project_id>", methods=["PATCH"])
@login_required
@api_permission_required("project.edit")
def update_project_api(project_id):
    project = _get_project(project_id, write=True, manage=True)
    data = _body()
    try:
        update_project(project, data, current_user)
    except (ProjectError, ValueError) as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": project_to_dict(project)})


@api_bp.route("/projects/<int:project_id>", methods=["DELETE"])
@login_required
@api_permission_required("project.delete")
def delete_project_api(project_id):
    project = _get_project(project_id, manage=True)
    delete_project(project, current_user)
    return jsonify({"data": {"deleted": True}})


# ----------------------------------------------------------------------- tasks

@api_bp.route("/tasks", methods=["GET"])
@login_required
@api_permission_required("api.access")
def list_tasks():
    from services.task_service import query_tasks

    scope = accessible_project_ids(g.workspace, current_user, g.membership)
    filters = {
        "q": request.args.get("q", "").strip(),
        "status": request.args.get("status", "").strip(),
        "category": request.args.get("category", "").strip(),
        "priority": request.args.get("priority", "").strip(),
        "project_id": request.args.get("project_id", "").strip(),
        "assignee_id": request.args.get("assignee_id", "").strip(),
        "label_id": request.args.get("label_id", "").strip(),
        "milestone_id": request.args.get("milestone_id", "").strip(),
        "sprint_id": request.args.get("sprint_id", "").strip(),
        "archived": request.args.get("archived", ""),
        "overdue": request.args.get("overdue", ""),
        "sort_by": request.args.get("sort_by", "updated_at"),
        "order": request.args.get("order", "desc"),
    }
    project_id = to_int(filters["project_id"])
    if project_id:
        _get_project(project_id)
    query = query_tasks(g.workspace.id, filters, accessible_project_ids=scope)
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", 25, type=int)))
    meta = _meta(query, page, per_page)
    items = query.limit(per_page).offset((page - 1) * per_page).all()
    return jsonify({"data": [task_to_dict(t) for t in items], "meta": meta})


@api_bp.route("/tasks", methods=["POST"])
@login_required
@api_permission_required("task.create")
def create_task_api():
    data = _body()
    project_id = to_int(data.get("project_id"))
    if not project_id:
        raise ApiError("project_id is required.", 400, "validation_error", {"project_id": "required"})
    project = _get_project(project_id, write=True)
    try:
        task = create_task(g.workspace, project, data, current_user)
    except (TaskError, ValueError) as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": task_to_dict(task, detail=True)}), 201


@api_bp.route("/tasks/<int:task_id>", methods=["GET"])
@login_required
@api_permission_required("api.access")
def get_task_api(task_id):
    task = _get_task(task_id)
    return jsonify({"data": task_to_dict(task, detail=True)})


@api_bp.route("/tasks/<int:task_id>", methods=["PATCH"])
@login_required
@api_permission_required("api.access")
def update_task_api(task_id):
    task = _get_task(task_id)
    if not can_edit_task(task):
        raise ApiError("You cannot edit this task.", 403, "forbidden")
    data = _body()
    if "assignees" in data and not has_permission("task.assign"):
        raise ApiError("You cannot assign tasks.", 403, "forbidden")
    if "status" in data and not can_transition_task(task):
        raise ApiError("You cannot change this task status.", 403, "forbidden")
    try:
        update_task(task, data, current_user)
    except (TaskError, ValueError) as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": task_to_dict(task, detail=True)})


@api_bp.route("/tasks/<int:task_id>", methods=["DELETE"])
@login_required
@api_permission_required("api.access")
def delete_task_api(task_id):
    task = _get_task(task_id)
    if not can_delete_task(task):
        raise ApiError("You cannot delete this task.", 403, "forbidden")
    delete_task(task, current_user)
    return jsonify({"data": {"deleted": True}})


@api_bp.route("/tasks/<int:task_id>/transition", methods=["POST"])
@login_required
@api_permission_required("task.transition")
def transition_task_api(task_id):
    task = _get_task(task_id)
    if not can_transition_task(task):
        raise ApiError("You cannot change this task status.", 403, "forbidden")
    data = _body()
    status_key = (data.get("status") or "").strip()
    if not status_key:
        raise ApiError("status is required.", 400, "validation_error")
    try:
        spawned = transition_task(task, current_user, status_key)
    except TaskError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "transition_not_allowed")
    payload = {"data": task_to_dict(task, detail=True)}
    if spawned is not None:
        payload["meta"] = {"recurring_task": task_to_dict(spawned)}
    return jsonify(payload)


@api_bp.route("/tasks/<int:task_id>/comments", methods=["GET"])
@login_required
@api_permission_required("api.access")
def list_comments(task_id):
    task = _get_task(task_id)
    return jsonify({"data": [
        {"id": c.id, "body": c.body, "author": c.author.name if c.author else None,
         "author_id": c.author_id, "created_at": c.created_at.isoformat(),
         "edited_at": c.edited_at.isoformat() if c.edited_at else None}
        for c in task.comments
    ]})


@api_bp.route("/tasks/<int:task_id>/comments", methods=["POST"])
@login_required
@api_permission_required("task.comment")
def create_comment(task_id):
    task = _get_task(task_id)
    if not can_access_project(task.project, write=True):
        raise ApiError("You do not have access to comment on this task.", 403, "forbidden")
    data = _body()
    try:
        add_comment(task, current_user, data.get("body", ""))
    except TaskError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": task_to_dict(task, detail=True)}), 201


@api_bp.route("/comments/<int:comment_id>", methods=["PATCH"])
@login_required
@api_permission_required("api.access")
def update_comment(comment_id):
    comment = db.session.get(TaskComment, comment_id)
    if comment is None or comment.task.workspace_id != g.workspace.id:
        raise ApiError("Comment not found.", 404, "not_found")
    _get_task(comment.task_id)
    if not can_edit_comment(comment):
        raise ApiError("You cannot edit this comment.", 403, "forbidden")
    data = _body()
    comment.body = (data.get("body") or "").strip()
    if not comment.body:
        raise ApiError("body is required.", 400, "validation_error")
    comment.body = comment.body[:10000]
    comment.edited_at = utcnow()
    db.session.commit()
    return jsonify({"data": {"id": comment.id, "body": comment.body, "edited_at": comment.edited_at.isoformat()}})


@api_bp.route("/comments/<int:comment_id>", methods=["DELETE"])
@login_required
@api_permission_required("api.access")
def delete_comment(comment_id):
    comment = db.session.get(TaskComment, comment_id)
    if comment is None or comment.task.workspace_id != g.workspace.id:
        raise ApiError("Comment not found.", 404, "not_found")
    _get_task(comment.task_id)
    if not can_edit_comment(comment):
        raise ApiError("You cannot delete this comment.", 403, "forbidden")
    from services.task_service import delete_comment as delete_comment_service

    delete_comment_service(comment, current_user)
    db.session.commit()
    return jsonify({"data": {"deleted": True}})


@api_bp.route("/tasks/<int:task_id>/dependencies", methods=["POST"])
@login_required
@api_permission_required("task.dependency.manage")
def add_dependency_api(task_id):
    task = _get_task(task_id)
    if not can_edit_task(task):
        raise ApiError("You cannot edit this task.", 403, "forbidden")
    data = _body()
    depends_on_id = to_int(data.get("depends_on_id"))
    dependency = Task.query.filter_by(id=depends_on_id, workspace_id=g.workspace.id).first() if depends_on_id else None
    if dependency is None:
        raise ApiError("depends_on_id must reference a task in this workspace.", 400, "validation_error")
    try:
        add_dependency(task, dependency, current_user)
        db.session.commit()
    except TaskError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": task_to_dict(task, detail=True)}), 201


@api_bp.route("/tasks/<int:task_id>/dependencies/<int:dep_id>", methods=["DELETE"])
@login_required
@api_permission_required("task.dependency.manage")
def remove_dependency_api(task_id, dep_id):
    task = _get_task(task_id)
    if not can_edit_task(task):
        raise ApiError("You cannot edit this task.", 403, "forbidden")
    remove_dependency(task, dep_id, current_user)
    db.session.commit()
    return jsonify({"data": {"deleted": True}})


# ----------------------------------------------------------- milestones/sprints

@api_bp.route("/projects/<int:project_id>/milestones", methods=["GET"])
@login_required
@api_permission_required("api.access")
def list_milestones(project_id):
    project = _get_project(project_id)
    return jsonify({"data": [milestone_to_dict(m) for m in project.milestones]})


@api_bp.route("/projects/<int:project_id>/milestones", methods=["POST"])
@login_required
@api_permission_required("milestone.manage")
def create_milestone_api(project_id):
    project = _get_project(project_id, write=True, manage=True)
    try:
        milestone = create_milestone(project, _body(), current_user)
    except PlanningError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": milestone_to_dict(milestone)}), 201


@api_bp.route("/milestones/<int:milestone_id>", methods=["PATCH"])
@login_required
@api_permission_required("milestone.manage")
def update_milestone_api(milestone_id):
    milestone = Milestone.query.filter_by(id=milestone_id).join(Milestone.project).filter(Project.workspace_id == g.workspace.id).first()
    if milestone is None:
        raise ApiError("Milestone not found.", 404, "not_found")
    if not can_manage_project(milestone.project):
        raise ApiError("You cannot manage this project.", 403, "forbidden")
    try:
        update_milestone(milestone, _body(), current_user)
    except PlanningError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": milestone_to_dict(milestone)})


@api_bp.route("/milestones/<int:milestone_id>", methods=["DELETE"])
@login_required
@api_permission_required("milestone.manage")
def delete_milestone_api(milestone_id):
    milestone = Milestone.query.filter_by(id=milestone_id).join(Milestone.project).filter(Project.workspace_id == g.workspace.id).first()
    if milestone is None:
        raise ApiError("Milestone not found.", 404, "not_found")
    if not can_manage_project(milestone.project):
        raise ApiError("You cannot manage this project.", 403, "forbidden")
    delete_milestone(milestone, current_user)
    return jsonify({"data": {"deleted": True}})


@api_bp.route("/projects/<int:project_id>/sprints", methods=["GET"])
@login_required
@api_permission_required("api.access")
def list_sprints(project_id):
    project = _get_project(project_id)
    return jsonify({"data": [sprint_to_dict(s) for s in project.sprints]})


@api_bp.route("/projects/<int:project_id>/sprints", methods=["POST"])
@login_required
@api_permission_required("sprint.manage")
def create_sprint_api(project_id):
    project = _get_project(project_id, write=True, manage=True)
    try:
        sprint = create_sprint(project, _body(), current_user)
    except PlanningError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": sprint_to_dict(sprint)}), 201


@api_bp.route("/sprints/<int:sprint_id>", methods=["PATCH"])
@login_required
@api_permission_required("sprint.manage")
def update_sprint_api(sprint_id):
    sprint = Sprint.query.filter_by(id=sprint_id, workspace_id=g.workspace.id).first()
    if sprint is None:
        raise ApiError("Sprint not found.", 404, "not_found")
    if not can_manage_project(sprint.project):
        raise ApiError("You cannot manage this project.", 403, "forbidden")
    if sprint.status == "completed":
        raise ApiError("Completed sprints cannot be edited.", 400, "validation_error")
    try:
        update_sprint(sprint, _body(), current_user)
    except PlanningError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": sprint_to_dict(sprint)})


@api_bp.route("/sprints/<int:sprint_id>/start", methods=["POST"])
@login_required
@api_permission_required("sprint.manage")
def start_sprint_api(sprint_id):
    sprint = Sprint.query.filter_by(id=sprint_id, workspace_id=g.workspace.id).first()
    if sprint is None:
        raise ApiError("Sprint not found.", 404, "not_found")
    if not can_manage_project(sprint.project):
        raise ApiError("You cannot manage this project.", 403, "forbidden")
    try:
        start_sprint(sprint, current_user)
    except PlanningError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": sprint_to_dict(sprint)})


@api_bp.route("/sprints/<int:sprint_id>/complete", methods=["POST"])
@login_required
@api_permission_required("sprint.manage")
def complete_sprint_api(sprint_id):
    sprint = Sprint.query.filter_by(id=sprint_id, workspace_id=g.workspace.id).first()
    if sprint is None:
        raise ApiError("Sprint not found.", 404, "not_found")
    if not can_manage_project(sprint.project):
        raise ApiError("You cannot manage this project.", 403, "forbidden")
    try:
        complete_sprint(sprint, current_user, move_incomplete=True)
    except PlanningError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": sprint_to_dict(sprint)})


# ------------------------------------------------------------------------ time

@api_bp.route("/time/start", methods=["POST"])
@login_required
@api_permission_required("time.log")
def time_start_api():
    data = request.get_json(silent=True) or {}
    task = None
    task_id = to_int(data.get("task_id"))
    if task_id:
        task = Task.query.filter_by(id=task_id, workspace_id=g.workspace.id).first()
        if task is None:
            raise ApiError("Task not found.", 404, "not_found")
        if not can_access_project(task.project, write=True):
            raise ApiError("You cannot log time on this task.", 403, "forbidden")
    try:
        entry = start_timer(current_user, g.workspace, task=task, note=data.get("note"))
    except TimeError as exc:
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": time_entry_to_dict(entry)}), 201


@api_bp.route("/time/stop", methods=["POST"])
@login_required
@api_permission_required("time.log")
def time_stop_api():
    try:
        entry = stop_timer(current_user, g.workspace)
    except TimeError as exc:
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": time_entry_to_dict(entry)})


@api_bp.route("/time-entries", methods=["GET"])
@login_required
@api_permission_required("api.access")
def list_time_entries():
    user_id = to_int(request.args.get("user_id"), current_user.id)
    if user_id != current_user.id and not has_permission("time.edit_others"):
        raise ApiError("You cannot view another user's time entries.", 403, "forbidden")
    start, end = parse_date_range(request.args, default_days=30)
    entries = (
        time_entries_query(
            g.workspace.id, start, end, user_id=user_id,
            project_id=to_int(request.args.get("project_id")),
            task_id=to_int(request.args.get("task_id")),
        )
        .order_by(TimeEntry.started_at.desc())
        .limit(300)
        .all()
    )
    return jsonify({"data": [time_entry_to_dict(e) for e in entries]})


@api_bp.route("/time-entries", methods=["POST"])
@login_required
@api_permission_required("time.log")
def create_time_entry():
    data = _body()
    user_id = to_int(data.get("user_id"), current_user.id)
    if user_id != current_user.id:
        if not has_permission("time.edit_others"):
            raise ApiError("You cannot log time for another user.", 403, "forbidden")
        target = User.query.filter_by(id=user_id).first()
        if target is None or g.workspace.membership_for(user_id) is None:
            raise ApiError("User is not a workspace member.", 400, "validation_error")
    else:
        target = current_user
    if data.get("task_id"):
        task = Task.query.filter_by(id=to_int(data.get("task_id")), workspace_id=g.workspace.id).first()
        if task is None:
            raise ApiError("Task not found.", 404, "not_found")
        if not can_access_project(task.project, write=True):
            raise ApiError("You cannot log time on this task.", 403, "forbidden")
    try:
        entry = add_manual_entry(target, g.workspace, data, actor=current_user)
    except TimeError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": time_entry_to_dict(entry)}), 201


def _time_entry(entry_id, write=False):
    entry = TimeEntry.query.filter_by(id=entry_id, workspace_id=g.workspace.id).first()
    if entry is None:
        raise ApiError("Time entry not found.", 404, "not_found")
    if write and entry.is_running:
        raise ApiError("Stop the timer before editing this entry.", 400, "validation_error")
    if entry.user_id != current_user.id and not has_permission("time.edit_others"):
        raise ApiError("You cannot change this time entry.", 403, "forbidden")
    return entry


@api_bp.route("/time-entries/<int:entry_id>", methods=["PATCH"])
@login_required
@api_permission_required("time.log")
def update_time_entry(entry_id):
    entry = _time_entry(entry_id, write=True)
    try:
        update_entry(entry, _body(), current_user)
    except TimeError as exc:
        db.session.rollback()
        raise ApiError(str(exc), 400, "validation_error")
    return jsonify({"data": time_entry_to_dict(entry)})


@api_bp.route("/time-entries/<int:entry_id>", methods=["DELETE"])
@login_required
@api_permission_required("time.log")
def delete_time_entry(entry_id):
    entry = _time_entry(entry_id, write=True)
    delete_entry(entry, current_user)
    return jsonify({"data": {"deleted": True}})


# --------------------------------------------------------------- notifications

@api_bp.route("/notifications", methods=["GET"])
@login_required
@api_permission_required("api.access")
def api_notifications():
    query = Notification.query.filter_by(user_id=current_user.id)
    if request.args.get("unread") in ("1", "true"):
        query = query.filter_by(is_read=False)
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", 25, type=int)))
    meta = _meta(query, page, per_page)
    items = query.order_by(Notification.created_at.desc()).limit(per_page).offset((page - 1) * per_page).all()
    return jsonify({"data": [notification_to_dict(n) for n in items], "meta": meta})


@api_bp.route("/notifications/<int:notification_id>/read", methods=["POST"])
@login_required
@api_permission_required("api.access")
def api_notification_read(notification_id):
    item = Notification.query.filter_by(id=notification_id, user_id=current_user.id).first()
    if item is None:
        raise ApiError("Notification not found.", 404, "not_found")
    item.is_read = True
    item.read_at = utcnow()
    db.session.commit()
    return jsonify({"data": notification_to_dict(item)})


@api_bp.route("/notifications/read-all", methods=["POST"])
@login_required
@api_permission_required("api.access")
def api_notifications_read_all():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update(
        {"is_read": True, "read_at": utcnow()}
    )
    db.session.commit()
    return jsonify({"data": {"read": True}})


# ------------------------------------------------------------ search / reports

@api_bp.route("/search", methods=["GET"])
@login_required
@api_permission_required("api.access")
def api_search():
    filters = {
        "q": request.args.get("q", "").strip(),
        "status": request.args.get("status", "").strip(),
        "priority": request.args.get("priority", "").strip(),
        "assignee_id": request.args.get("assignee_id", "").strip(),
        "label_id": request.args.get("label_id", "").strip(),
    }
    result = search_workspace(g.workspace, current_user, g.membership, filters)
    return jsonify({
        "data": {
            "projects": [project_to_dict(p, include_stats=False) for p in result["projects"]],
            "tasks": [task_to_dict(t) for t in result["tasks"]],
            "members": [{"id": u.id, "name": u.name, "email": u.email} for u in result["members"]],
        },
        "meta": {"task_total": result["task_total"]},
    })


@api_bp.route("/workload", methods=["GET"])
@login_required
@api_permission_required("report.view")
def api_workload():
    start, end = parse_date_range(request.args, default_days=6)
    scope = {"workspace_id": g.workspace.id, "ids": accessible_project_ids(g.workspace, current_user, g.membership)}
    report = workload_report(g.workspace, scope, start, end, team_id=to_int(request.args.get("team_id")))
    for member in report["members"]:
        member.pop("projects", None)
    return jsonify({"data": report})


@api_bp.route("/reports/overview", methods=["GET"])
@login_required
@api_permission_required("report.view")
def api_reports_overview():
    start, end = parse_date_range(request.args, default_days=30)
    report = reports_overview(g.workspace, current_user, g.membership, start, end)
    return jsonify({"data": {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "projects": [
            {
                "project": project_to_dict(row["project"], include_stats=False),
                "total": row["total"], "done": row["done"], "open": row["open"],
                "overdue": row["overdue"], "progress": row["progress"],
                "health": row["health"],
            }
            for row in report["project_completion"]
        ],
        "trend": report["trend"],
        "velocity": [
            {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in row.items()}
            for row in report["velocity"]
        ],
        "overdue_tasks": [task_to_dict(t) for t in report["overdue_tasks"]],
        "workload": [
            {k: v for k, v in member.items() if k != "projects"} for member in report["workload"]["members"]
        ],
        "time": {
            "total_hours": report["time_report"]["total_hours"],
            "by_user": report["time_report"]["by_user"],
            "by_project": report["time_report"]["by_project"],
            "by_day": report["time_report"]["by_day"],
        },
    }})
