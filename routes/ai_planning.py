from datetime import timedelta

from flask import Blueprint, abort, current_app, g, jsonify, render_template, request
from flask_login import current_user, login_required

from database import db
from models.base import utcnow
from models.project import Project
from models.task import Task
from services.ai_service import (
    AIResponseError,
    AIUnavailable,
    get_ai_service,
    project_context_text,
    save_approved_plan,
    task_context_text,
    validate_plan,
    workspace_context_text,
)
from services.permissions import (
    can_access_project,
    can_manage_project,
    has_permission,
    permission_required,
    require_workspace,
)
from services.project_service import ProjectError, accessible_project_ids, create_project
from services.rate_limit import limiter
from services.reporting_service import (
    project_dashboard,
    reports_overview,
    workload_report,
    workspace_dashboard,
)
from services.task_service import workspace_member_ids
from utils.parsing import clean_text, parse_date, to_int

ai_planning_bp = Blueprint("ai_planning", __name__, url_prefix="/ai")


def _json_error(code, message, status):
    return jsonify({"error": {"code": code, "message": message}}), status


def _rate_limit():
    if not current_app.config.get("RATELIMIT_ENABLED"):
        return None
    key = f"ai:{g.workspace.id}:{current_user.id}"
    limit = current_app.config.get("AI_RATE_LIMIT_PER_HOUR", 30)
    if not limiter.allow(key, limit, 3600):
        return _json_error("rate_limited", "AI request limit reached. Try again later.", 429)
    return None


def _ai_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs), None
    except AIUnavailable as exc:
        return None, _json_error("ai_unavailable", str(exc), 503)
    except AIResponseError as exc:
        return None, _json_error("ai_invalid_response", str(exc), 502)


@ai_planning_bp.route("")
@login_required
@permission_required("ai.use")
def index():
    workspace, membership = require_workspace()
    scope = accessible_project_ids(workspace, current_user, membership)
    projects_query = Project.query.filter(Project.workspace_id == workspace.id, Project.status != "archived")
    if scope is not None:
        projects_query = projects_query.filter(Project.id.in_(scope)) if scope else projects_query.filter(db.false())
    projects = [p for p in projects_query.order_by(Project.title).all() if can_manage_project(p)]
    members = [m for m in workspace.memberships if m.user is not None and m.user.is_active and m.role != "guest"]
    ai = get_ai_service()
    return render_template(
        "ai/index.html",
        projects=projects,
        members=members,
        ai_configured=ai.configured,
        ai_model=ai.model if ai.configured else None,
        ai_provider=ai.provider if ai.configured else None,
    )


@ai_planning_bp.route("/plan/generate", methods=["POST"])
@login_required
@permission_required("ai.use")
def generate_plan():
    workspace, _ = require_workspace()
    limited = _rate_limit()
    if limited:
        return limited
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _json_error("invalid_json", "Send a JSON object.", 400)

    project = None
    project_id = to_int(data.get("project_id"))
    if project_id:
        project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first()
        if project is None:
            return _json_error("not_found", "Project not found.", 404)
        if not can_manage_project(project):
            return _json_error("forbidden", "You cannot plan for this project.", 403)

    title = clean_text(data.get("title") or (project.title if project else ""), 200)
    description = clean_text(data.get("description") or (project.description if project else ""), 5000)
    if not title and not description:
        return _json_error("validation_error", "Enter a project title or description.", 400)
    deadline = None
    deadline_raw = data.get("deadline") or (project.deadline.isoformat() if project and project.deadline else None)
    if deadline_raw:
        try:
            deadline = parse_date(deadline_raw)
        except ValueError as exc:
            return _json_error("validation_error", str(exc), 400)

    requested_team = {to_int(x) for x in (data.get("team_ids") or []) if to_int(x)}
    members = [m for m in workspace.memberships if m.user is not None and m.user.is_active and m.role != "guest"]
    if requested_team:
        members = [m for m in members if m.user_id in requested_team]
    team_payload = [
        {"id": m.user_id, "name": m.user.name, "skills": m.user.skills or ""} for m in members
    ]

    ai = get_ai_service()
    context = clean_text(data.get("context"), 3000) or None
    plan, error = _ai_call(
        ai.generate_plan,
        title or "Untitled project",
        description,
        team_payload,
        deadline,
        extra_context=context,
    )
    if error:
        return error
    return jsonify({
        "data": plan,
        "meta": {
            "project_id": project.id if project else None,
            "project_title": title,
            "deadline": deadline.isoformat() if deadline else None,
            "team": [{"id": m["id"], "name": m["name"]} for m in team_payload],
        },
    })


@ai_planning_bp.route("/plan/save", methods=["POST"])
@login_required
@permission_required("ai.use")
def save_plan():
    workspace, _ = require_workspace()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _json_error("invalid_json", "Send a JSON object.", 400)
    if data.get("confirmed") is not True:
        return _json_error("confirmation_required", "Review the plan and confirm it before saving.", 400)
    plan = data.get("plan")
    if not isinstance(plan, dict):
        return _json_error("validation_error", "The plan payload is required.", 400)

    project = None
    project_id = to_int(data.get("project_id"))
    member_ids = workspace_member_ids(workspace.id)
    try:
        validate_plan(plan, team_ids=member_ids)
    except AIResponseError as exc:
        return _json_error("validation_error", str(exc), 400)

    if project_id:
        project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first()
        if project is None:
            return _json_error("not_found", "Project not found.", 404)
        if not can_manage_project(project) or not has_permission("task.create"):
            return _json_error("forbidden", "You cannot add tasks to this project.", 403)
    else:
        title = clean_text(data.get("title") or plan.get("summary"), 200)
        if len(title) < 2:
            return _json_error("validation_error", "Enter a project title before saving the plan.", 400)
        description = clean_text(data.get("description"), 5000) or None
        try:
            deadline = parse_date(data.get("deadline")) if data.get("deadline") else None
            project = create_project(workspace, {
                "title": title,
                "description": description,
                "deadline": deadline,
                "status": "planning",
                "owner_id": current_user.id,
            }, current_user)
        except (ProjectError, ValueError) as exc:
            return _json_error("validation_error", str(exc), 400)

    try:
        summary = save_approved_plan(workspace, project, plan, current_user)
    except AIResponseError as exc:
        db.session.rollback()
        return _json_error("validation_error", str(exc), 400)
    return jsonify({"data": {"project_id": project.id, "project_title": project.title, **summary}}), 201


@ai_planning_bp.route("/tasks/<int:task_id>/summary", methods=["POST"])
@login_required
@permission_required("ai.use")
def summarize_task(task_id):
    workspace, _ = require_workspace()
    limited = _rate_limit()
    if limited:
        return limited
    task = Task.query.filter_by(id=task_id, workspace_id=workspace.id).first()
    if task is None:
        return _json_error("not_found", "Task not found.", 404)
    if not can_access_project(task.project):
        return _json_error("forbidden", "You cannot access this task.", 403)
    data, error = _ai_call(get_ai_service().summarize_discussion, task_context_text(task))
    if error:
        return error
    return jsonify({"data": data})


@ai_planning_bp.route("/projects/<int:project_id>/summary", methods=["POST"])
@login_required
@permission_required("ai.use")
def summarize_project(project_id):
    workspace, _ = require_workspace()
    limited = _rate_limit()
    if limited:
        return limited
    project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first()
    if project is None:
        return _json_error("not_found", "Project not found.", 404)
    if not can_access_project(project):
        return _json_error("forbidden", "You cannot access this project.", 403)
    dashboard = project_dashboard(project)
    data, error = _ai_call(get_ai_service().project_progress_summary, project_context_text(project, dashboard))
    if error:
        return error
    return jsonify({"data": data})


@ai_planning_bp.route("/projects/<int:project_id>/risks", methods=["POST"])
@login_required
@permission_required("ai.use")
def project_risks(project_id):
    workspace, _ = require_workspace()
    limited = _rate_limit()
    if limited:
        return limited
    project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first()
    if project is None:
        return _json_error("not_found", "Project not found.", 404)
    if not can_access_project(project):
        return _json_error("forbidden", "You cannot access this project.", 403)
    dashboard = project_dashboard(project)
    data, error = _ai_call(get_ai_service().risk_analysis, project_context_text(project, dashboard))
    if error:
        return error
    return jsonify({"data": data})


@ai_planning_bp.route("/workload", methods=["POST"])
@login_required
@permission_required("ai.use")
def workload_advice():
    workspace, membership = require_workspace()
    limited = _rate_limit()
    if limited:
        return limited
    scope_ids = accessible_project_ids(workspace, current_user, membership)
    report = workload_report(workspace, {"workspace_id": workspace.id, "ids": scope_ids})
    lines = ["Team workload for the current week (real data):"]
    for m in report["members"]:
        lines.append(
            f"- {m['name']}: open_tasks={m['open_tasks']}, overdue={m['overdue_tasks']}, "
            f"estimated_open_hours={m['estimate_hours']}, logged_hours={m['logged_hours']}, "
            f"capacity_hours={m['capacity_hours']}, utilization={m['utilization_percent']}% ({m['load']})"
        )
    if not report["members"]:
        lines.append("- No members with workload data.")
    data, error = _ai_call(get_ai_service().workload_suggestions, "\n".join(lines))
    if error:
        return error
    return jsonify({"data": data})


@ai_planning_bp.route("/weekly-report", methods=["POST"])
@login_required
@permission_required("ai.use")
def weekly_report():
    workspace, membership = require_workspace()
    limited = _rate_limit()
    if limited:
        return limited
    dashboard = workspace_dashboard(workspace, current_user, membership)
    end = utcnow().date()
    start = end - timedelta(days=6)
    reports = reports_overview(workspace, current_user, membership, start, end)
    context = workspace_context_text(workspace, dashboard, reports)
    data, error = _ai_call(get_ai_service().weekly_report, context)
    if error:
        return error
    return jsonify({"data": data, "meta": {"start": start.isoformat(), "end": end.isoformat()}})


@ai_planning_bp.route("/ask", methods=["POST"])
@login_required
@permission_required("ai.use")
def ask():
    workspace, membership = require_workspace()
    limited = _rate_limit()
    if limited:
        return limited
    payload = request.get_json(silent=True) or {}
    question = clean_text(payload.get("question"), 1000)
    if not question:
        return _json_error("validation_error", "Enter a question.", 400)
    dashboard = workspace_dashboard(workspace, current_user, membership)
    end = utcnow().date()
    reports = reports_overview(workspace, current_user, membership, end - timedelta(days=30), end)
    context = workspace_context_text(workspace, dashboard, reports)
    data, error = _ai_call(get_ai_service().answer_question, question, context)
    if error:
        return error
    return jsonify({"data": data})
